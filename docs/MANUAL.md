# MemDock 操作手册（V1.6 开源通用版）

本手册说明 `MemDock` V1.6（包版本 `0.3.1`）的统一 CLI（`memdock`）、双存储模式（`external` / `in_repo`）、写入前密钥扫描护栏（`SECRET_DETECTED`）、私密判断与段落级隐私块防外泄护栏（`visibility` / `<private>`）、章节行号溯源与 `ToolAnnotations`、内置空间预设包（Space Presets）、多客户端接入适配器（`antigravity`、`codex`、`claude-desktop`、`claude-code`、`cursor`、`generic`）、Markdown / Obsidian 笔记导入，以及离线运维恢复命令（`doctor` / `trash` / `backups` / `unlock` / `unfreeze`）。

> **核心安全边界**：
> 1. 所有运行期状态（`private/locks/`、`private/backups/`、`private/trash/`）与跨项目顶层画像（`user/profile.md`）始终存放在外部 `<MEMORY_HOME>`（默认 `~/.memdock`），绝不写入项目 Git 仓。
> 2. 离线运维命令（`doctor` / `trash` / `backups` / `unlock` / `unfreeze`）绝不作为 MCP 工具暴露给 Agent。
> 3. 默认卡片可见性为 `visibility: private`，未经用户明确批准，严禁将个人私有记忆与独有判断写入团队共享文档、代码注释、Git Commit 或对外交付物。

---

## 1. 环境安装与统一 CLI 入口

仓库依赖 Python 3.11+ 与 `uv` 管理（依赖定义见 `pyproject.toml`）。在仓库根目录执行：

```bash
# 1) 同步虚拟环境与可编辑安装（注册 memdock 及全部兼容旧入口 memdock-*）
uv sync --dev

# 2) 运行全量单元与端到端测试（Windows 如有旧服务占用可执行 --no-sync）
uv run --no-sync pytest -v

# 3) 运行合成沙箱性能微测（154 张合成卡、10 个中文查询词、40 轮重复）
uv run memdock bench --card-count 154 --repeats 40 --json
```

### 1.1 数据根目录（`MEMORY_HOME`）解析优先级

```text
--memory-home  >  MEMDOCK_HOME  >  MEMORY_HOME  >  ~/.memdock
```

### 1.2 统一 `memdock` 子命令总览

所有 V1.3 独立脚本（`memdock-server`、`memdock-bind`、`memdock-admin`、`memdock-migrate`、`memdock-bench`）保持 100% 向后兼容；V1.5 起提供统一入口 `memdock`：

| 子命令 | 用途 |
| --- | --- |
| `memdock --version` / `-V` | 输出当前 `memdock` 版本号（读取包元数据 `memdock.__version__`） |
| `memdock init` | 60 秒零配置初始化工作区绑定（自动解析 Git 根目录、`space_id` 与工作区客户端标记；未检测到客户端时返回退出码 `3` 与 `needs_client`；默认 `--storage external --preset general --read-only false --write-policy ask_delete_only --lang en`；支持 `--dry-run`、`--link-rules`、`--allow-ephemeral`、`--lang zh`） |
| `memdock bind` | 兼容 V1.3 保守默认的工作区绑定（默认 `--client antigravity --read-only true --lang en`，支持 `--lang zh`） |
| `memdock curate` | 生成专用 `profile_curation` 画像整理工作区配置（不改 `config.toml`；默认 `--lang en`，支持 `--lang zh`） |
| `memdock verify` | 校验所有已绑定工作区的配置与客户端对齐状态 |
| `memdock doctor` | 离线健康诊断（`config.toml`、读写闸、`FROZEN`、锁文件、回收站/备份计数与客户端对齐） |
| `memdock trash list\|restore` | 查看与恢复 `private/trash/` 中软删除的卡片 |
| `memdock backups list\|restore` | 查看与恢复 `private/backups/` 中的写前快照 |
| `memdock unlock` / `memdock unfreeze` | 清理死亡 PID 残留锁 / 人工核验后解除 `FROZEN` 冻结哨兵 |
| `memdock import` | 从 `markdown`、`obsidian` 或 `legacy` 目录导入卡片（源目录严格只读；默认跳过疑似凭据文件，支持 `--allow-secrets` 逃生阀） |
| `memdock serve` | 启动 MCP stdio 服务（自动兼容 `PYTHONUTF8=1`） |
| `memdock bench` | 运行合成沙箱扫盘与检索性能基准 |

---

## 2. 双存储模式与配置契约

`config.toml` 完全向后兼容 V1.3（缺失 `storage_mode` 默认 `"external"`，缺失 `preset` 默认 `"general"`，缺失 `client` 默认 `"antigravity"`）：

```toml
read_only = false

[profile]
read_only = true

# 模式 1：external（默认）— 团队协作 Git 仓，零污染
[[bindings]]
workspace = "/path/to/team-repo"
space_id = "team-work"
read_only = false
storage_mode = "external"
preset = "work-projects"
client = "antigravity"
allowed_extra_fields = ["project", "scope_type", "scope_id", "project_id", "owner", "review_due", "fact_status", "evidence_status", "authority", "closed_at", "closure_evidence", "support_trigger", "superseded_by"]

# 模式 2：in_repo（可选）— 个人私有项目，卡片随项目同步
[[bindings]]
workspace = "/path/to/my-private-project"
space_id = "my-project"
read_only = false
storage_mode = "in_repo"
memory_subdir = ".memdock"
preset = "general"
client = "codex"
```

### 2.1 双模式目录布局与安全不变量

- **`external`（默认）**：卡片位于 `<MEMORY_HOME>/spaces/<space_id>/{L0,L1,L2}/`。在 Git 仓库中自动以幂等区块 `# >>> memdock managed >>>` 在 `<gitdir>/info/exclude` 中**增量合并**忽略条目（兼容标准 `.git/`、Git worktree 的 `.git` 指针文件以及多客户端绑定），**绝不修改**团队共享 `.gitignore`。
- **`in_repo`（可选）**：卡片位于 `<workspace>/<memory_subdir>/`（默认 `.memdock`），随个人私有项目一起同步；强校验禁止指向工作区根目录自身（`.`）、禁止路径逃逸（`..` 或符号链接逃逸）、禁止位于 `.git/` 内、禁止与其它空间的 `space_root` 重叠或互为父子目录、禁止与 `memory_home/private` 或 `memory_home/user` 重叠。`.git/info/exclude` 仅忽略本机客户端配置文件，**绝不**忽略 `memory_subdir`。
- **共享空间与多客户端规则**：多个工作区绑定同一 `external` `space_id` 时，要求 `storage_mode`、`space_root`、`preset`、`read_only`、`allowed_extra_fields`、`guard_command` 全部一致；`client` / `clients` 允许不同（例如同一空间分别用 `antigravity` 与 `codex` 接入）。同一工作区绑定多个客户端时，`config.toml` 会额外持久化可选 `clients = [...]` 列表（单客户端仍兼容仅写 `client`），`memdock verify` 与 `memdock doctor` 会校验全部已绑定客户端。`in_repo` 空间禁止被不同工作区共享。

### 2.2 双闸只读保护与外部守卫契约

- 顶层 `read_only` 与目标 `[[bindings]].read_only`（或 `[profile].read_only`）同时为 `false`，且服务启动时满足写审批策略（`--write-policy` 或 `--host-approval-verified`）时，写入才会放行。
- 若配置可选外部守卫 `guard_command`（默认超时 10 秒），服务端调用 `--space-id <id> --space-root <path> --card <path> --action <create|update|delete>`。`delete` 动作会先将卡片移至 `private/trash/` 再调用守卫，因此自定义守卫应在开头显式放行 `if action == "delete": return 0`。

---

## 3. 安全护栏、溯源与 MCP 协议契约（V1.6）

- **私密判断防外泄护栏（`visibility`）**：卡片支持受管字段 `visibility`，有效值为 `"private"`（默认）或 `"shareable"`（非法值拒绝返回 `INVALID_ARGUMENT`）。`mem_read` 返回体包含 `"visibility"` 字段并在 `DATA_BOUNDARY_NOTICE` 中明确声明私密边界；`mem_index` 维持既有 8 键 `IndexEntry` 契约不变，`profile_hint` 策展不受 `visibility` 阻断。
- **段落级 `<private>...</private>` 隐私块**：支持嵌套、未闭合 Fail-Closed、围栏代码块忽略；`mem_read` 返回顶层与分章节 `has_private_blocks` 及 `private_line_ranges`；`mem_index` snippet 对 `<private>` 内容与存量凭据自动执行 `[redacted]` 脱敏。
- **纯标准库写入前密钥扫描（`SECRET_DETECTED`）**：覆盖 AWS / GitHub / GitLab / Anthropic / OpenAI / Google / Slack / Stripe Live / PEM / Bearer & Basic / DB URI 11 类高置信度规则（带占位符防误报）。`mem_write` 与画像写入在落盘前 Fail-Closed 拒绝且零原文回显（代码块与 `<private>` 块内照常扫描，`delete` 放行）。`memdock import` 默认跳过命中文件并输出 `[WARN]`，显式传入 `--allow-secrets` 可放行。
- **标准 MCP `ToolAnnotations` 与握手 `instructions`**：`mem_index` / `mem_read` 标注只读幂等，`mem_write` 标注非只读且破坏性；服务端在握手阶段下发路径无关的 `instructions`，`mem_write.changes` 提供结构化自描述 schema 与可纠错报错。
- **正文相对章节行号与 1-hop 关联**：`mem_read` 在 `outline` / `section` / `full` 模式返回 1-based 正文相对 `start_line` / `end_line` 与 `line_count`（空正文为 `0/0`），并复用既有 `same_space_refs`。

---

## 4. 内置空间预设包（Space Presets）

预设在 `memdock init` / `memdock bind` 写 `config.toml` 时展开为显式 `allowed_extra_fields`（如命令行显式传入 `--allowed-extra-fields` 则覆盖预设），`load_config` 保持零隐式魔法：

| 预设名 | 展开的 `allowed_extra_fields` | 适用场景与守卫说明 |
| --- | --- | --- |
| `general`（默认） | 无 | 通用轻量化个人知识库 |
| `work-projects` | `project`, `scope_type`, `scope_id`, `project_id`, `owner`, `review_due`, `fact_status`, `evidence_status`, `authority`, `closed_at`, `closure_evidence`, `support_trigger`, `superseded_by` | 结构化工作项目记忆；默认不启用中文 L0 守卫，如需启用请显式加 `--with-l0-guard` |
| `personal-life` | `category`, `person`, `event_date` | 高隐私个人计划、重要联系人与生活节点 |
| `investing` | `ticker`, `thesis_status`, `horizon`, `risk_level` | 投研与投资逻辑跟踪，强调严格 `business_fact_as_of` 与防外泄 |

---

## 5. 多客户端接入适配器（`--client`）

所有客户端统一以跨平台方式调用 `<python> -m memdock.server` 并注入 `PYTHONUTF8=1`：

| `--client` | 生成文件 / 输出 | `.git/info/exclude` | `verify` / `doctor` 校验范围 |
| --- | --- | --- | --- |
| `antigravity` | `<ws>/.agents/plugins/memory-hub-<slug>/`（含自包含复制的 `hooks/mem_write_gate.py`、`plugin.json`、`mcp_config.json`、`hooks.json`、`rules/AGENTS.md`） | 排除插件目录 | 校验全部插件文件、唯一服务名与钩子对齐参数 |
| `codex` | 幂等合并 `<ws>/.codex/config.toml` 的 `[mcp_servers.<server_name>]`（保留其它既有服务），并生成 `<ws>/.codex/memdock-rules.md` | 排除 `.codex/config.toml` 与 `.codex/memdock-rules.md` | `tomllib` 解析校验 `[mcp_servers.<server_name>]` 与参数一致性 |
| `claude-code` | 幂等合并 `<ws>/.mcp.json`，生成 `<ws>/.memdock-rules.md` | 排除 `.mcp.json` 与 `.memdock-rules.md` | 校验 `.mcp.json` 服务名与参数一致性 |
| `cursor` | 幂等合并 `<ws>/.cursor/mcp.json`，生成 `<ws>/.cursor/rules/memdock.mdc` | 排除 `.cursor/mcp.json` 与 `.cursor/rules/memdock.mdc` | 校验 `.cursor/mcp.json` 服务名与参数一致性 |
| `claude-desktop` | 输出标准 `mcpServers` JSON 片段（可加 `--output` 写文件，绝不覆盖全局配置） | 无需工作区落盘 | 校验 `config.toml`、`space_root` 与全局唯一服务名 |
| `generic` | 输出标准 MCP `stdio` JSON 片段与通用规则（零项目目录落盘） | 无需工作区落盘 | 校验 `config.toml`、`space_root` 与全局唯一服务名 |

> **自动客户端检测与退出码**：运行 `memdock init`（未传 `--client` 或传 `--client auto`）时，依次读取 `MEMDOCK_CLIENT` 环境变量、检测工作区标记（`.agents/`、`.codex/`、`.cursor/`、`.mcp.json`、`CLAUDE.md`）；若仍未检测到客户端，返回退出码 **`3`** 与 `"status": "needs_client"` JSON（仅当显式同时传入 `--workspace` 与 `--space-id` 时保留旧兼容默认 `generic`）。重复运行相同参数的 `memdock init` 会幂等返回 `"status": "already_bound"`（退出码 `0`）；从临时 `uvx`/缓存 Python 环境运行默认被拒绝，可传 `--allow-ephemeral` 覆盖。

### 5.1 常用初始化命令示例

```bash
# 零配置自动检测绑定（推荐；自动识别 Git 根目录、space_id 与客户端标记）
memdock init --dry-run --json
memdock init --json

# Antigravity（团队仓 external 模式 + work-projects 预设）
uv run memdock init \
  --workspace /path/to/team-repo \
  --space-id team-work \
  --client antigravity \
  --preset work-projects

# ChatGPT Codex CLI（个人私有仓 in-repo 模式）
uv run memdock init \
  --workspace /path/to/my-project \
  --space-id my-project \
  --storage in-repo \
  --memory-subdir .memdock \
  --client codex \
  --preset general

# 专用画像整理工作区（独立空目录，始终强制审批弹窗）
uv run memdock curate \
  --workspace /path/to/curation-workspace \
  --allowed-spaces "team-work,my-project" \
  --read-only true \
  --write-policy ask_all \
  --json
```

> **规则文件语言**：`memdock init` / `memdock bind` / `memdock curate` 生成的工作区规则文件默认使用英文（`--lang en`）；传 `--lang zh` 可输出中文规则。
>
> **非 Antigravity 宿主审批说明**：Codex CLI、Claude Code、Cursor、Claude Desktop 由宿主原生 MCP 工具确认机制 + MemDock 服务端的 `private/backups/` 写前快照、`private/trash/` 可恢复回收站与 `base_version` 乐观锁共同兜底。

---

## 6. Markdown / Obsidian 笔记导入与 `mem_index` 检索

### 6.1 导入已有笔记（`memdock import`）

支持导入到已执行 `memdock init` 的现有空间（加 `FileLock`，严格只读源目录，跳过 `.obsidian/` 与 `.git/`，自动对同名跨子目录文件去重，冲突 frontmatter 无损备份到 `imported_id` / `imported_layer` / `imported_validity`，写入后校验零重复 ID，异常自动原子回滚）：

```bash
# 预览导入（不写任何文件）
uv run memdock import --from obsidian \
  --source /path/to/obsidian-vault \
  --space-id my-project \
  --target-layer L1 \
  --dry-run \
  --json

# 正式导入（也支持 --from markdown 与 --from legacy）
uv run memdock import --from obsidian \
  --source /path/to/obsidian-vault \
  --space-id my-project \
  --target-layer L1 \
  --json
```

### 6.2 `mem_index` 前缀过滤语法

| 前缀 | 匹配字段 | 示例 |
| --- | --- | --- |
| `project:<值>` | frontmatter 中的 `project` 或 `scope_id` | `project:Alpha` |
| `scope:<值>` | frontmatter 中的 `scope_id` 或 `scope_type` | `scope:team_core` |
| `tag:<值>` | frontmatter 中的 `tags` 列表 | `tag:预算` |

---

## 7. 离线运维与应急恢复

所有命令支持 `--memory-home <dir>`（缺省按优先级解析）与 `--json`：

```bash
# 1) 全量健康诊断（0 = healthy，2 = unhealthy）
uv run memdock doctor --json

# 2) 全量工作区与客户端配置对齐巡检
uv run memdock verify --json

# 3) 查看与恢复回收站（自动按 config.toml 还原到 external 或 in_repo 原始路径）
uv run memdock trash list --json
uv run memdock trash restore --file "<TRASH_MD_NAME>" --json

# 4) 查看与恢复写前备份（list 同时列出卡片 *.md 与 config/ 下 *.md、*.toml；restore 仅支持单段卡片 *.md 且覆盖须加 --force）
uv run memdock backups list --json
uv run memdock backups restore \
  --file "<BACKUP_MD_NAME>" \
  --space-id "<SPACE_ID>" \
  --rel-path "L1/<CARD_ID>.md" \
  --force \
  --json

# 5) 清理死亡 PID 残留锁 / 人工核验磁盘一致性后解除 FROZEN 哨兵
uv run memdock unlock --json
uv run memdock unfreeze --json
```

### 应急止写与回退

1. **一键止写**：将 `<MEMORY_HOME>/config.toml` 顶层 `read_only` 改回 `true`。
2. **单条误改/误删恢复**：使用 `memdock trash restore` 或 `memdock backups restore` 离线恢复。
3. **冻结核查**：若回滚失败触发 `FROZEN`，先执行 `memdock doctor` 检查 `frozen_reason` 与锁状态，核对磁盘文件无误后再执行 `memdock unfreeze`。
