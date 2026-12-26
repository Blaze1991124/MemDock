# MemDock 操作手册（V1.7 开源通用版）

本手册说明 `MemDock` V1.7（包版本 `0.4.0`）的统一 CLI（`memdock`）、双存储模式（`external` / `in_repo`）、个人总控模式（`mode="hub"`）、外置人脉关系库（`people/`）、全局摘要层与“做梦”流程（`user/digest/`）、写入前密钥扫描护栏（`SECRET_DETECTED`）、私密判断与段落级隐私块防外泄护栏（`visibility` / `<private>`）、章节行号溯源与 `ToolAnnotations`、内置空间预设包（Space Presets）、多客户端接入适配器（`antigravity`、`codex`、`claude-desktop`、`claude-code`、`cursor`、`generic`）、多源/人脉增量导入（`legacy`、`markdown`、`obsidian`、`notion`、`json`、`memory-file`、`people-markdown`、`people-csv`），以及离线运维恢复命令（`overview` / `dream-audit` / `doctor` / `trash` / `backups` / `unlock` / `unfreeze`）。

> **核心安全边界**：
> 1. 所有运行期状态（`private/locks/`、`private/backups/`、`private/trash/`）、外置人脉库（`people/`）与跨项目顶层用户区（`user/profile.md`、`user/digest/`、`user/catalog.md`）始终存放在外部 `<MEMORY_HOME>`（默认 `~/.memdock`），绝不写入项目 Git 仓。
> 2. 离线运维命令（`overview` / `dream-audit` / `doctor` / `trash` / `backups` / `unlock` / `unfreeze`）绝不作为 MCP 工具暴露给 Agent。
> 3. 默认卡片可见性为 `visibility: private`，`normal` 模式下 `people/` 动态反链严格限定在当前授权空间内（零跨空间泄露）；未经用户明确批准，严禁将个人私有记忆与独有判断写入团队共享文档、代码注释、Git Commit 或对外交付物。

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
| `memdock init` | 60 秒零配置初始化工作区绑定（自动解析 Git 根目录、`space_id` 与工作区客户端标记；未检测到客户端时返回退出码 `3` 与 `needs_client`；默认 `--storage external --preset general --read-only false --write-policy ask_delete_only --people-access none --lang en`；支持 `--dry-run`、`--link-rules`、`--allow-ephemeral`、`--lang zh`） |
| `memdock bind` | 兼容 V1.3 保守默认的工作区绑定（默认 `--client antigravity --read-only true --people-access none --lang en`，支持 `--lang zh`） |
| `memdock hub` | 配置个人总控模式 `mode="hub"`（支持独立总控工作区 `--workspace`、既有项目只读双挂 `--attach`，以及无项目纯聊天全局配置片段 `--global-snippet`） |
| `memdock curate` | 生成专用 `profile_curation` 画像整理工作区配置（不改 `config.toml`；若传入 `--read-only false` 但顶层或 `[profile]` 仍为只读，会输出 `[WARN]` 与 `NEXT` 提示；默认 `--lang en`，支持 `--lang zh`） |
| `memdock verify` | 校验所有已绑定工作区的配置与客户端对齐状态（含附加 Hub 配置一致性） |
| `memdock doctor` | 离线健康诊断（`config.toml`、读写闸、`FROZEN`、锁文件、`people/` 与 `user/digest/` 计数与重复 ID、回收站/备份计数及客户端对齐） |
| `memdock overview` | 离线汇总各空间、人脉库与全局摘要状态（可选 `--spaces`、`--write-catalog` 写入只读派生总目录 `<MEMORY_HOME>/user/catalog.md`） |
| `memdock dream-audit` | 严格只读的离线“做梦雷达”审计（扫描近期变更、逾期复核、陈旧活跃 L0、待核验人脉、失效引用与重名卡片） |
| `memdock trash list\|restore` | 查看与恢复 `private/trash/` 中软删除的卡片（`restore` 自动读取 `.meta.json` `entity_kind` 分流恢复至空间、`people/` 或 `user/digest/`） |
| `memdock backups list\|restore` | 查看与恢复 `private/backups/` 中的写前快照（`restore` 支持 `--target-kind {space,people,digest}`，仅 `space` 需要 `--space-id`） |
| `memdock unlock` / `memdock unfreeze` | 清理死亡 PID 残留锁 / 人工核验后解除 `FROZEN` 冻结哨兵 |
| `memdock import` | 从 `legacy`、`markdown`、`obsidian`、`notion`、`json`、`memory-file`、`people-markdown`、`people-csv` 增量导入卡片（源路径严格只读；支持 `--link-people`、`--update-existing`、`--split-level {1,2}`；默认跳过疑似凭据条目，支持 `--allow-secrets` 逃生阀） |
| `memdock serve` | 启动 MCP stdio 服务（自动兼容 `PYTHONUTF8=1`） |
| `memdock bench` | 运行合成沙箱扫盘与检索性能基准 |

---

## 2. 双存储模式与配置契约

`config.toml` 完全向后兼容 V1.3–V1.6（缺失 `storage_mode` 默认 `"external"`，缺失 `preset` 默认 `"general"`，缺失 `client` 默认 `"antigravity"`，缺失 `[people]` / `[digest]` / `people_access` 取保守只读或 `"none"` 默认值）：

```toml
read_only = false

[profile]
read_only = true

# V1.7 可选：外置人脉关系库开关与扩展字段白名单（缺省 read_only = true, allowed_extra_fields = []）
[people]
read_only = true
# allowed_extra_fields = ["relation_tier", "our_owner"]

# V1.7 可选：外置全局摘要库开关（缺省 read_only = true）
[digest]
read_only = true

# 模式 1：external（默认）— 团队协作 Git 仓，零污染
[[bindings]]
workspace = "/path/to/team-repo"
space_id = "team-work"
read_only = false
storage_mode = "external"
preset = "work-projects"
client = "antigravity"
people_access = "none" # "none" | "read_only" | "read_write"
# hub_clients = ["antigravity"]       # 仅执行 `memdock hub --attach` 后自动持久化
# hub_allowed_spaces = ["*"]
# hub_exclude_spaces = []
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
- **`in_repo`（可选）**：卡片位于 `<workspace>/<memory_subdir>/`（默认 `.memdock`），随个人私有项目一起同步；强校验禁止指向工作区根目录自身（`.`）、禁止路径逃逸（`..` 或符号链接逃逸）、禁止位于 `.git/` 内、禁止与其它空间的 `space_root` 重叠或互为父子目录、禁止与 `memory_home/private`、`memory_home/user` 或 `memory_home/people` 重叠。`.git/info/exclude` 仅忽略本机客户端配置文件，**绝不**忽略 `memory_subdir`。
- **共享空间、保留空间名与多客户端规则**：多个工作区绑定同一 `external` `space_id` 时，要求 `storage_mode`、`space_root`、`preset`、`read_only`、`allowed_extra_fields`、`guard_command` 全部一致；`client` / `clients`、`people_access`、`hub_clients`、`hub_allowed_spaces`、`hub_exclude_spaces` 允许按工作区独立配置。同一工作区绑定多个客户端时，`config.toml` 会额外持久化可选 `clients = [...]` 列表（单客户端仍兼容仅写 `client`），`memdock verify` 与 `memdock doctor` 会校验全部已绑定客户端。`in_repo` 空间禁止被不同工作区共享。新建绑定禁止使用保留名 `private`、`people`、`digest`、`profile` 作为 `space_id`。

### 2.2 双闸只读保护与外部守卫契约

- 顶层 `read_only` 与目标 `[[bindings]].read_only`（或 `[profile].read_only`、`[people].read_only`、`[digest].read_only`；`normal` 模式写 `people/` 另须 `people_access == "read_write"`）同时放行，且服务启动时满足写审批策略（`--write-policy` 或 `--host-approval-verified`）时，写入才会放行。
- 若配置可选外部守卫 `guard_command`（默认超时 10 秒），服务端调用 `--space-id <id> --space-root <path> --card <path> --action <create|update|delete>`。`delete` 动作会先将卡片移至 `private/trash/` 再调用守卫，因此自定义守卫应在开头显式放行 `if action == "delete": return 0`。

---

## 3. 安全护栏、溯源与 MCP 协议契约（V1.6+）

- **私密判断防外泄护栏（`visibility`）**：卡片支持受管字段 `visibility`，有效值为 `"private"`（默认）或 `"shareable"`（非法值拒绝返回 `INVALID_ARGUMENT`）。`mem_read` 返回体包含 `"visibility"` 字段并在 `DATA_BOUNDARY_NOTICE` 中明确声明私密边界；`mem_index` 维持既有 8 键 `IndexEntry` 契约不变，`profile_hint` 策展不受 `visibility` 阻断。
- **段落级 `<private>...</private>` 隐私块**：支持嵌套、未闭合 Fail-Closed、围栏代码块忽略；`mem_read` 返回顶层与分章节 `has_private_blocks` 及 `private_line_ranges`；`mem_index` snippet 对 `<private>` 内容与存量凭据自动执行 `[redacted]` 脱敏。
- **纯标准库写入前密钥扫描（`SECRET_DETECTED`）**：覆盖 AWS / GitHub / GitLab / Anthropic / OpenAI / Google / Slack / Stripe Live / PEM / Bearer & Basic / DB URI 11 类高置信度规则（带占位符防误报）。`mem_write`（覆盖业务空间、`people/` 与 `user/digest/`）与画像写入在落盘前 Fail-Closed 拒绝且零原文回显（代码块与 `<private>` 块内照常扫描，`delete` 放行）。`memdock import` 默认跳过命中文件并输出 `[WARN]`，显式传入 `--allow-secrets` 可放行。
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

> **规则文件语言**：`memdock init` / `memdock bind` / `memdock hub` / `memdock curate` 生成的工作区规则文件默认使用英文（`--lang en`）；传 `--lang zh` 可输出中文规则。
>
> **非 Antigravity 宿主审批说明**：Codex CLI、Claude Code、Cursor、Claude Desktop 由宿主原生 MCP 工具确认机制 + MemDock 服务端的 `private/backups/` 写前快照、`private/trash/` 可恢复回收站与 `base_version` 乐观锁共同兜底。

---

## 6. 多源历史导入、人脉增量导入与 `mem_index` 检索

### 6.1 `memdock import` 多源与人脉导入

所有导入管道严格遵守**源路径只读、`--dry-run` 零落盘、写入前凭据扫描（默认跳过命中条目，可用 `--allow-secrets` 放行并告警）、`FileLock` 并发保护、写后校验与异常原子回滚**。

#### 支持的 `--from` 格式

| `--from` | 输入形态 | 目标位置 | 核心转换与校验规则 |
| --- | --- | --- | --- |
| `markdown` / `obsidian` | 目录 | 目标空间 `L1` 或 `L2` | 跳过 `.obsidian/` 等隐藏目录与符号链接；同名跨子目录文件自动去重；冲突 `id`/`layer`/`validity` 无损备份至 `imported_id` / `imported_layer` / `imported_validity` |
| `notion` | 目录 | 目标空间 `L1` 或 `L2` | 剥离文件名、frontmatter `title`、首个一级标题及内部相对 `.md` 链接末尾的 Notion 32 位十六进制 ID 后缀，其余复用 `markdown` 管道 |
| `json` | `.json` / `.jsonl` 文件或目录 | 目标空间 `L1` 或 `L2` | 支持 JSON 对象数组、`{items/memories/records/entries: [...]}`、单对象及 JSONL；识别 `content`/`text`/`memory`/`body`/`note`、`title`/`summary`/`name`、`tags` 与日期字段，缺省标题从正文首行截断生成 |
| `memory-file` | 单个 `.md` 文件 | 目标空间 `L1` 或 `L2` | 适合 `MEMORY.md` / `CLAUDE.md` 等单文件汇总记忆；按一级或二级标题拆分为独立卡片（`--split-level {1,2}`，默认自动探测：存在 ≥2 个 `#` 时按 H1，否则有 `##` 时按 H2，其余按 H1）；有实质正文的序言生成 `#sec-0` |
| `people-markdown` | `.md` 文件或目录 | `<MEMORY_HOME>/people/` | 自动跳过模板文件（文件名含 `template`/`模板` 或 `status` 为 `template`/`模板`）与路由索引表（含 `index`/`索引` 且带 Markdown 表格）；支持自由 Markdown 键值对与 frontmatter 映射至 `name`、`aliases`、`org`、`role`、`disambiguation`、`relationship`、`tags`、`status`、`identity_verified_as_of`、`last_contact_at`、`visibility`（默认 `private`）；`aliases`/`tags` 支持中英文逗号、顿号、分号、斜杠与竖线（`\|`/`｜`）拆分；未显式提供 `status` 且 `identity_verified_as_of` 为纯合法日期时默认设为 `verified`（自由文本抽取的日期保持 `unverified` 并告警，显式状态如 `待确认`/`待核验`/`inactive` 始终保留原义）；保留完整正文 |
| `people-csv` | 单个 `.csv` 文件 | `<MEMORY_HOME>/people/` | 按 `UTF-8-SIG` → `UTF-8` → `GB18030` 顺序自动探测编码；按中英文列名别名映射标准人脉字段（`aliases`/`tags` 同样支持 `\|`/`｜` 等分隔符）；未提供 `status` 列（或为空）且 `identity_verified_as_of` 为纯合法日期时默认设为 `verified`（显式非空状态如 `待确认`/`待核验`/`unverified`/`inactive` 始终保留）；未识别列以 `- **列名**: 值` 形式无损写入正文；空姓名行自动跳过并告警 |
| `legacy` | 空目标空间的旧版暂存目录 | 目标空间 `L0`/`L1`/`L2` | 保留 V1.3 一次性空目录暂存契约（拒绝非空目标；**不支持** `--link-people`、`--update-existing`、`--split-level`，传入返回 `INVALID_ARGUMENT` 并提示改用 `--from markdown`） |

> **格式参数护栏**：
> - `--from people-markdown` 与 `--from people-csv` 直接加 `private/locks/people.lock` 写入 `<MEMORY_HOME>/people/`，**禁止传入** `--space-id`、`--target`、`--link-people` 或 `--split-level`（误传返回 `INVALID_ARGUMENT`）。
> - `--split-level {1,2}` 仅允许用于 `--from memory-file`。
> - 业务导入（除 `legacy` 与 `people-*` 外）均须传入 `--space-id`（或同时配合 `--target`）。

#### 源指纹幂等增量导入与 `--update-existing`

除 `legacy` 外，所有导入卡片均在 frontmatter 写入两条相对溯源字段（**绝不写入本机绝对路径**，且受 `FORBIDDEN_SYSTEM_FIELDS` / `FORBIDDEN_PEOPLE_FIELDS` 保护，禁止 Agent 通过 `mem_write` 篡改）：

- `imported_from`：相对源根目录的 POSIX 路径（如 `notes/arch.md`），多条目文件附加逻辑条目键（如 `contacts.csv#row-12`、`MEMORY.md#sec-3`、`export.json#item-1`）。
- `imported_source_hash`：源条目规范化 LF 字节的 SHA-256 前 16 位十六进制指纹。

重复运行 `memdock import` 时按以下规则执行：

1. `imported_from` 匹配且 `imported_source_hash` 相同 → 自动跳过并计入 `skipped_unchanged`。
2. `imported_from` 匹配但 `imported_source_hash` 变化 → 默认**不覆盖**已有卡片（保护在 MemDock 内人工或 Agent 修订过的内容），计入 `changed_sources` 列表并输出提示。
3. 显式传入 `--update-existing` → 在目标空间全层（或 `people/` 全目录）定位原卡片路径**原地更新**（保留原有不可变 `id`，先将旧卡完整字节原子备份至 `private/backups/`，再写入新内容并刷新 `imported_source_hash`；不会在另一层产生重复 `id` 副本）。

#### 自动挂载人↔事引用（`--link-people`）与人脉防重

- **`--link-people`**（适用于 `markdown`、`obsidian`、`notion`、`json`、`memory-file`）：规划阶段扫描 `<MEMORY_HOME>/people/` 建立 `姓名/别名 -> [p_xxxx, ...]` 映射；对正文（围栏代码块外）的 `[[名称]]` / `[[别名]]`（跳过已是 `m_xxxx`/`p_xxxx` 的引用）：
  - **唯一命中 1 人**：自动将该 `p_xxxx` 写入业务卡 frontmatter 的 `people` 列表（保持正文可读文本不变）；
  - **命中 ≥2 名同名/同别名人物**：绝不猜测，记录至报告 `ambiguous_people_links` 供人工消歧；
  - **0 命中**：忽略（保留普通笔记双链）。
- **人脉导入防重**（`people-markdown` / `people-csv`）：
  - 同归一化 `(name, org)` 视为重复并跳过（计入 `skipped_duplicates`）；
  - 同归一化 `name` 但 `org` 不同时，自动补充 `disambiguation` 提示并将候选冲突记入报告 `potential_duplicates`。

```bash
# 1) 先导入联系人 CSV（自动探测 UTF-8-SIG / UTF-8 / GB18030）
uv run memdock import --from people-csv \
  --source /path/to/contacts.csv \
  --dry-run --json
uv run memdock import --from people-csv \
  --source /path/to/contacts.csv --json

# 2) 导入 Notion 导出并自动挂载唯一人脉关联（--link-people）
uv run memdock import --from notion \
  --source /path/to/notion-export \
  --space-id my-project \
  --target-layer L1 \
  --link-people \
  --json

# 3) 拆分单个 MEMORY.md 并对已变更源条目执行带备份的原地增量更新
uv run memdock import --from memory-file \
  --source /path/to/MEMORY.md \
  --space-id my-project \
  --split-level 2 \
  --update-existing \
  --json
```

### 6.2 Agent 辅助无结构历史资料迁移指南

`MemDock` 保持零外部 LLM API 依赖。对于无法直接映射为卡片的**无结构历史材料**（如长聊天记录导出、零散会议速记、口语化备忘录），推荐由宿主 Agent 按以下四步协作迁移：

1. **结构化部分先走确定性 CLI**：对文件夹、Notion、JSON、CSV、人物档案等结构化源，优先让用户或 Agent 执行 `memdock import --from <format> --dry-run --json` 预览，确认无凭据告警与歧义后再落盘。
2. **Agent 读取原始无结构片段**：在用户明确发起迁移请求后，由宿主 Agent 分段阅读原始聊天/文档，过滤寒暄与重复噪声，识别可沉淀的当前状态（`L0`）、长期事实/决策（`L1`）、背景细节（`L2`）与联系人线索（`people/`）。
3. **输出待确认提炼清单**：向用户展示结构化草案（拟写入的空间、层级、标题、`business_fact_as_of`、是否含 `<private>` 或需 `people` 关联），**严禁静默批量入库**。
4. **用户批准后经 `mem_write` 入库**：通过受写审批策略、密钥扫描护栏（`SECRET_DETECTED`）与写前备份（`private/backups/`）保护的 `mem_write` 分批写入。

### 6.3 `mem_index` 前缀过滤语法

| 前缀 | 匹配字段 | 示例 |
| --- | --- | --- |
| `project:<值>` | frontmatter 中的 `project` 或 `scope_id` | `project:Alpha` |
| `scope:<值>` | frontmatter 中的 `scope_id` 或 `scope_type` | `scope:team_core` |
| `tag:<值>` | frontmatter 中的 `tags` 列表 | `tag:预算` |
| `space:<值>` | 仅 `mode="hub"` 业务检索：限定一个或多个授权 `space_id`（取并集；不可与 `people`/`digest`/`profile` 混用） | `space:work` |
| `org:<值>` / `role:<值>` / `status:<值>` | 仅 `layer="people"`：按人脉组织、角色或核验状态过滤（`status:inactive` 可显式检索非活跃联系人） | `org:Acme`、`status:verified` |
| `kind:<值>` | 仅 `layer="digest"`：按摘要类型过滤（`active` 或 `periodic`） | `kind:periodic` |

---

## 7. 个人总控模式（`mode="hub"`）与全局摘要 / 做梦工作流

`mode="hub"` 在不破坏普通项目 1:1 严格隔离的前提下，提供跨授权空间的个人全局视图（业务空间本身在 `hub` 模式下严格只读，仅可写 `people` 与 `digest`）。所有模式继续共用严格 3 MCP 工具（`mem_index`、`mem_read`、`mem_write`）。

### 7.1 三种 Hub 接入方式（`memdock hub`）

```bash
# 1) 独立总控工作区（默认模式；若 config.toml 尚不存在会自动引导创建最小合法配置；
#    注意：若 config.toml 已存在，修改 --people-read-only 或 --digest-read-only 需额外传入 --allow-update）
#    --write-policy 默认 ask_all；拒绝直接复用已绑定在 [[bindings]] 中的业务工作区
memdock hub \
  --workspace /path/to/personal-hub \
  --client antigravity \
  --allowed-spaces "*" \
  --people-read-only false \
  --digest-read-only false \
  --lang zh

# 2) 项目内按需附加只读 Hub（--attach）
#    固定以 --hub-read-only 启动，people/digest 与全部业务空间均严格只读；
#    自动持久化 hub_clients / hub_allowed_spaces / hub_exclude_spaces 到 config.toml（支持 claude-code/cursor/codex/antigravity）
memdock hub --attach \
  --workspace /path/to/existing-project \
  --client claude-code \
  --allowed-spaces "*" \
  --exclude-spaces private-notes

# 3) 非项目纯聊天用户级全局片段（--global-snippet）
#    绝不修改用户全局客户端配置；默认开启 --hub-read-only，显式传 --allow-hub-write 才输出 --write-policy
memdock hub --global-snippet --client claude-desktop --lang zh
```

> **全局片段安全边界提示**：用户级全局 `memdock-hub` 在打开敏感或保密团队代码仓时仍对宿主可见，规则约束属于软防线。对高保密团队仓，建议优先采用**独立 Hub 工作区**（不配置全局 Hub），或在全局片段中使用 `--exclude-spaces` 排除高敏个人空间并保持宿主工具调用确认开启。

### 7.2 Hub 模式 MCP 行为与复合 ID 契约

- **复合逻辑 ID**：`hub` 模式下所有业务空间卡片均返回 `<space_id>/<card_id>`（例如 `work/m_1a2b3c4d`），全局实体保持无前缀（`user_profile`、`p_<hex>`、`d_<hex>`）。调用 `mem_read` 时必须原样传递 `<space_id>/<card_id>`，严禁剥离前缀；未授权或非法空间统一返回 `NOT_FOUND`。
- **空查询开局视图**：`mem_index()` 无参数且 `offset == 0` 时，返回各授权空间的活跃 `L0` 卡片列表（仍遵守 8 键 `IndexEntry` 契约），并在响应顶层附带 `profile_entry`（`user_profile`）、`digest_entry`（最新活跃全局摘要卡）、`mode: "hub"`、`allowed_spaces`、`people_read_only`、`digest_read_only`。
- **跨空间损坏卡片容错**：`hub` 模式扫描多空间时，若个别卡片损坏或存在单空间重复 ID，会跳过该坏卡并向 `stderr` 输出 `[WARN]`，不影响其余空间检索。

### 7.3 全局摘要层（`user/digest/`）与“做梦”四步法

- **存储与 Schema**：强制存放在 `<MEMORY_HOME>/user/digest/d_<8hex>.md`，受 `FileLock`、`secret_scan.py`、`base_version` 乐观锁、`private/backups/` 与 `private/trash/` 完整保护。
  - 系统受管：`id`（`d_<8hex>`）、`updated`（`YYYY-MM-DD`）。
  - 可写字段：`title`（create 必填）、`digest_kind`（`"active"` | `"periodic"`，默认 `"active"`）、`period`、`covered_spaces`、`business_fact_as_of`、`visibility`（默认 `"private"`）、`tags`、`body` / `replace`。
  - 建议对持续演进的全盘态势原地更新同一张 `digest_kind: "active"` 摘要卡，阶段性周/月复盘使用 `digest_kind: "periodic"` 归档。
- **标准“做梦”四步法**（内置于 `memdock hub` 生成的规则模板）：
  1. 先离线执行 `memdock dream-audit --since <YYYY-MM-DD> --json` 定位增量变更与异常；
  2. 在 `hub` 会话中通过 `mem_read("<space_id>/<card_id>")` 精读相关正文（长卡先 `outline` 再 `section`）；
  3. 输出带编号的**待确认做梦简报**（拟更新的全局摘要、人脉条目与建议归档的旧卡清单），严禁静默落盘；
  4. 用户批准后，通过 `mem_write` 更新 `user/digest/` 与 `people/`。

---

## 8. 外置人脉关系库（`<MEMORY_HOME>/people/`）

### 8.1 物理存储、Schema 与人/事解耦

- 物理路径强制外置在 `<MEMORY_HOME>/people/p_<8hex>.md`（`private/locks/people.lock` 串行保护），绝不进入任何 `in_repo` 项目仓。
- **Schema 字段**：
  - 系统受管：`id`（不可变 `^p_[a-f0-9]+$`）、`updated`。
  - 核心可写：`name`（create 必填；人物卡统一使用 `name`，误传 `title` 将被明确拒绝提示）、`aliases`（昵称/常用称呼/近音误拼列表）、`disambiguation`（同名消歧线索）、`org`、`role`、`relationship`、`status`（`unverified` [默认] | `verified` | `inactive`）、`identity_verified_as_of`、`last_contact_at`、`visibility`（默认 `private`）、`tags`、`body` / `replace`。确认身份时应同步传入 `status: "verified"` 与 `identity_verified_as_of: "YYYY-MM-DD"`；若 `mem_write` 仅传入 `identity_verified_as_of` 而未传 `status` 且当前仍为 `unverified`，不会静默篡改状态，而是在返回中附带 `hint` 提醒。
  - 可选扩展：通过 `[people].allowed_extra_fields` 配置白名单（如 `relation_tier`、`our_owner`）。
- **人/事职责边界**：人物卡只维护身份消歧、协作背景与带来源历史互动；具体项目待办与条款归属项目 `L0`/`L1`，严禁双写。

### 8.2 隔离感知动态反链与 `people_access` 四闸门

- **动态反链（`mem_read("p_xxxx")`）**：实时扫描当前会话 `SessionCapabilities.allowed_spaces` 内通过 `frontmatter.people` 或正文 `[[p_xxxx]]` 引用该人物的卡片，返回 `related_cards`（默认上限 20 条，活跃卡与最近更新优先）、`related_cards_total` 与 `related_people`。在 `normal` 模式下仅统计并展示当前绑定空间的命中，**零跨空间标题、ID 或计数泄露**；在 `hub` 模式下返回的 `related_cards` 带 `space_id` 与 `<space_id>/<card_id>`。
- **事卡引用人物（增量校验防卡死）**：业务卡支持 `people: ["p_xxxx"]` 与正文 `[[p_xxxx]]`；当工作区开启 `people_access`（`read_only` / `read_write`）时，`mem_read` 业务卡会附带 `referenced_people`。编辑业务卡且修改 `people` 列表时，仅对本次**新加入**的 `p_xxxx` 校验其存在性，允许保留或移除已被删除的旧 ID。
- **权限矩阵与四闸保护**：
  - `memdock init --people-access {none,read_only,read_write}` 与 `memdock bind --people-access ...` 可按工作区配置人脉访问权限（默认 `none`）。
  - `normal` 会话下当 `people_access == "none"` 时：`mem_read("p_xxxx")` 回退查询当前绑定空间普通卡片（不存在返 `NOT_FOUND`，零探测泄露）；`mem_index(layer="people")` 返回 `INVALID_ARGUMENT`、`mem_write(layer="people")` 返回 `INVALID_ARGUMENT`。
  - `normal` 会话下写入 `people/` 须同时满足**四闸** + 宿主审批：`not config.read_only` AND `not binding.read_only` AND `not config.people.read_only` AND `binding.people_access == "read_write"`。在 Antigravity `mem_write_gate.py` 中，跨空间全局实体（`layer` 为 `people`/`digest`/`profile`，或 `id` 为 `p_*`/`d_*`/`user_profile`）在 `ask_delete_only` 与 `ask_all` 下始终触发 `force_ask` 审批。

---

## 9. 离线运维与应急恢复

所有命令支持 `--memory-home <dir>`（缺省按优先级解析）与 `--json`（绝不暴露为 MCP 工具）：

```bash
# 1) 全量健康诊断（0 = healthy，2 = unhealthy；含 people/digest 计数与重复 ID 检查）
uv run memdock doctor --json

# 2) 全量工作区与客户端配置对齐巡检（含 attached hub 校验）
uv run memdock verify --json

# 3) 离线全盘总览（可选 --spaces a,b；加 --write-catalog 原子生成只读 user/catalog.md）
uv run memdock overview --write-catalog --json

# 4) 离线只读做梦审计（默认 --since 为 14 天前，--stale-days 默认 30）
uv run memdock dream-audit --since 2026-12-01 --stale-days 30 --json

# 5) 查看与恢复回收站（自动读取 .meta.json 的 entity_kind 还原到 space / people / digest）
uv run memdock trash list --json
uv run memdock trash restore --file "<TRASH_MD_NAME>" --json

# 6) 查看与恢复写前备份（--target-kind 支持 space/people/digest；people/digest 不传 --space-id）
uv run memdock backups list --json
uv run memdock backups restore \
  --file "<BACKUP_MD_NAME>" \
  --target-kind space \
  --space-id "<SPACE_ID>" \
  --rel-path "L1/<CARD_ID>.md" \
  --force \
  --json
uv run memdock backups restore \
  --file "<PEOPLE_BACKUP_MD_NAME>" \
  --target-kind people \
  --rel-path "<PERSON_ID>.md" \
  --force \
  --json

# 7) 清理死亡 PID 残留锁 / 人工核验磁盘一致性后解除 FROZEN 哨兵
uv run memdock unlock --json
uv run memdock unfreeze --json
```

### 应急止写与回退

1. **一键止写**：将 `<MEMORY_HOME>/config.toml` 顶层 `read_only` 改回 `true`（可同步冻结空间、`people/` 与 `user/digest/`）。
2. **单条误改/误删恢复**：使用 `memdock trash restore`（自动分流 `space`/`people`/`digest`）或 `memdock backups restore --target-kind {space,people,digest}` 离线恢复。
3. **冻结核查**：若回滚失败触发 `FROZEN`，先执行 `memdock doctor` 检查 `frozen_reason` 与锁状态，核对磁盘文件无误后再执行 `memdock unfreeze`。
