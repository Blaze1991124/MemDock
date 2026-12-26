<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/logo-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/logo-light.svg">
  <img alt="MemDock Logo" src="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/logo-light.svg" width="76" height="76">
</picture>

<h1>MemDock</h1>

<p><b>面向 Claude Code、Cursor 与 Codex 的本地优先 Markdown 记忆层 —— 零 Docker、零向量库、团队仓 Git 零污染。</b></p>

<p><a href="https://github.com/littleshell112/MemDock/blob/main/README.md">English</a> · <b>简体中文</b></p>

<p>
  <a href="https://github.com/littleshell112/MemDock/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/littleshell112/MemDock/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://pypi.org/project/memdock/"><img alt="PyPI" src="https://img.shields.io/pypi/v/memdock"></a>
  <a href="https://github.com/littleshell112/MemDock/blob/main/pyproject.toml"><img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-blue.svg"></a>
  <a href="https://github.com/littleshell112/MemDock/blob/main/LICENSE"><img alt="License" src="https://img.shields.io/badge/License-Apache_2.0-blue.svg"></a>
  <a href="https://glama.ai/mcp/servers/littleshell112/MemDock"><img alt="MemDock MCP server – quality and maintenance score on Glama" src="https://glama.ai/mcp/servers/littleshell112/MemDock/badges/score.svg"></a>
</p>

<p>
  <a href="#快速开始">快速开始</a> ·
  <a href="#架构概览">架构概览</a> ·
  <a href="#对比">对比</a> ·
  <a href="#客户端接入">客户端接入</a> ·
  <a href="#导入已有笔记多源数据与联系人">多源导入</a> ·
  <a href="#个人总控模式人脉库与全局摘要">总控与人脉</a>
</p>

<p>
  <img alt="MemDock 演示：零配置绑定、mem_index 检索、密钥拦截与干净的 git status" src="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/demo.gif" width="820">
</p>

</div>

---

## 快速开始

### 方式一：让你的 AI Agent 自动安装与绑定（推荐）

在任意项目目录中，把下面这句话直接发给 Claude Code、Cursor、Codex CLI 或 Antigravity：

```text
请按 https://github.com/littleshell112/MemDock 中的 docs/INSTALL_FOR_AGENTS.md
执行安装（优先 uv tool install memdock，
备选 uv tool install git+https://github.com/littleshell112/MemDock），
在当前项目运行 memdock init --json 完成绑定，
再执行 memdock doctor --json 自检，并告诉我何时重载 MCP。
```

### 方式二：手动安装（需要 Python 3.11+ 与 [`uv`](https://docs.astral.sh/uv/)）

```bash
# 推荐：直接从 PyPI 安装 CLI 与 MCP 服务
uv tool install memdock

# 备选：直接从 GitHub 仓库安装
# uv tool install git+https://github.com/littleshell112/MemDock

# 预览并绑定当前 Git 仓库（自动识别客户端标记）
memdock init --dry-run --json
memdock init --json

# 健康自检
memdock doctor --json
```

---

## 架构概览

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/architecture-zh-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/architecture-zh-light.png">
    <img alt="MemDock V1.7 架构图：AI 客户端与非项目纯聊天（mode=hub）通过仅 3 个工具的 stdio MCP 连接带 SessionCapabilities 权限边界的 MemDock Server，经 11 类标准库写入前密钥扫描与 FileLock 原子提交护栏落盘至 external 或 in_repo 存储；people/、user/{profile,digest,catalog} 与 private/{locks,backups,trash} 始终外置，忽略规则仅写入 .git/info/exclude。" src="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/architecture-zh-light.png" width="900">
  </picture>
</p>

- **严格只暴露 3 个 MCP 工具**（`mem_index`、`mem_read`、`mem_write`），附带标准 MCP `ToolAnnotations` 与握手 `instructions`。
- **单运行期依赖**：仅 `mcp>=2.4.0,<3`（其余全部基于 Python 标准库）。
- **运维命令严格离线**：`overview`、`dream-audit`、`doctor`、`verify`、`trash`、`backups`、`unlock`、`unfreeze` 仅限人工 CLI 调用，绝不暴露为 MCP 工具。

---

## 对比

### 为什么选择 MemDock？

- **零基础设施（Zero-Infra）**：纯 UTF-8 Markdown 卡片（`L0` 当前状态、`L1` 长期事实、`L2` 详细资料）+ 内存 `mtime` 缓存索引（154 卡合成基准热查询 P95 约 5 ms）。无需 Docker、无需外部数据库、无需登录、无需额外配置 LLM API Key。
- **团队仓 Git 零污染**：客户端配置与规则文件仅写入 `.git/info/exclude` 内的 `# >>> memdock managed >>>` 托管块，绝不改动仓库 `.gitignore`。卡片默认 `visibility: private`，段落级 `<private>...</private>` 触发防外泄警示并在 `mem_index` snippet 中自动脱敏。
- **Fail-Closed 安全兜底**：11 类纯标准库写入前密钥拦截规则（`SECRET_DETECTED`，零匹配原文回显，含代码块与 `<private>` 块）、乐观锁（`base_version`）、写前快照（`private/backups/`）以及可恢复回收站（`private/trash/`）。

### 客观对比

| 维度 | MemDock | 常见向量库 / 云端型 Agent 记忆方案 | 极简纯 Markdown MCP 方案 |
| --- | --- | --- | --- |
| **基础设施依赖** | 单个 Python 包（`mcp>=2.4.0,<3`）；纯 Markdown + 内存 `mtime` 缓存 | 通常需要向量库、Embedding 服务、Docker 容器或云端托管账号 | 轻量本地进程 + 纯 Markdown 文件 |
| **团队仓 Git 零污染** | `external` 模式卡片完全外置；本地客户端配置仅写入 `.git/info/exclude` | 云端或外置库不污染仓库，但本地客户端配置隔离策略不一 | 视实现而定，常将记忆或配置直接落在仓库目录 |
| **写入前密钥拦截** | 内置 Fail-Closed 扫描器（11 类高置信度标准库规则，零回显，落盘前拦截） | 通常不内置本地 Markdown 写入前凭据拦截 | 通常无此护栏 |
| **写前快照 / 回收站** | 自动保存 `private/backups/` 快照、`private/trash/` 软删回收站及 `base_version` 乐观锁 | 依赖外部数据库备份或平台留存策略 | 通常仅依赖手动维护或 Git 历史 |
| **客户端零配置接入** | `memdock init` 自动识别工作区标记，开箱适配 Claude Code、Cursor、Codex、Antigravity 与通用 stdio | 通常需申请 API Key、启动后台服务并手动编辑客户端配置 | 通常需手动编辑各客户端 MCP JSON/TOML |

---

## 双存储模式

| 维度 | `external`（默认） | `in_repo`（可选） |
| --- | --- | --- |
| **适用场景** | 团队协作 Git 仓库与共享工作区 | 个人私有项目与独立仓库 |
| **卡片存放位置** | `~/.memdock/spaces/<space_id>/` | `<workspace>/.memdock/`（或自定义 `--memory-subdir`） |
| **对 Git 的影响** | 零污染：客户端配置自动写入 `.git/info/exclude` | 卡片随项目同步；客户端配置自动写入 `.git/info/exclude` |
| **运行期状态** | `private/{locks,backups,trash}`、`people/` 与 `user/{profile.md,digest/,catalog.md}` 位于 `~/.memdock/` | **仍然外置**在 `~/.memdock/` —— 绝不污染仓库 Git 历史 |
| **隐私护栏** | 默认 `visibility: private` + `<private>...</private>` 警示与脱敏 | 同样强制执行 |

---

## 客户端接入

> 生成的工作区规则文件默认使用英文（`--lang en`）；在 `memdock init`、`memdock bind`、`memdock hub` 或 `memdock curate` 中传入 `--lang zh` 即可生成中文规则文件。
>
> **数据目录解析优先级**：`--memory-home` > `MEMDOCK_HOME` > `MEMORY_HOME` > `~/.memdock`。
>
> **安全默认策略**：`memdock init` 默认 `--read-only false --write-policy ask_delete_only`；传入 `--read-only true` 可从严格只读模式启动。

### Claude Code 与 Cursor

```bash
# Claude Code — 合并 .mcp.json 并生成 .memdock-rules.md（自动写入 .git/info/exclude）
memdock init --workspace /path/to/repo --space-id dev --client claude-code

# Cursor — 合并 .cursor/mcp.json 并生成 .cursor/rules/memdock.mdc（自动写入 .git/info/exclude）
memdock init --workspace /path/to/repo --space-id dev --client cursor
```

<details>
<summary><b>Codex CLI</b>（支持 in-repo 或 external 模式）</summary>

```bash
# 个人私有仓库使用 in-repo 模式（卡片存于 .memdock/）
memdock init \
  --workspace /path/to/my-project \
  --space-id my-project \
  --storage in-repo \
  --memory-subdir .memdock \
  --client codex \
  --preset general
```

幂等合并 `[mcp_servers.<server_name>]` 到 `<workspace>/.codex/config.toml`（保留既有 MCP 服务），生成 `<workspace>/.codex/memdock-rules.md`，并将二者写入 `.git/info/exclude`（不会忽略 `.memdock/`）。

</details>

<details>
<summary><b>Antigravity</b>（自包含工作区插件与写入守卫钩子）</summary>

```bash
# 团队 Git 仓库（external 模式，零 Git 污染）
memdock init \
  --workspace /path/to/team-repo \
  --space-id team-work \
  --client antigravity \
  --preset work-projects
```

在 `<workspace>/.agents/plugins/memory-hub-<slug>/` 生成自包含插件（含内置 `hooks/mem_write_gate.py`），并自动写入 `.git/info/exclude`。

</details>

<details>
<summary><b>Claude Desktop 与通用 MCP 客户端</b>（零工作区文件写入）</summary>

```bash
# 仅输出可直接粘贴的标准 stdio JSON 片段，不在工作区创建任何文件
memdock init --workspace /path/to/repo --space-id dev --client claude-desktop
memdock init --workspace /path/to/repo --space-id dev --client generic
```

</details>

---

## 内置空间预设（Space Presets）

预设会在 `init`/`bind` 时显式展开为 `config.toml` 中的 `allowed_extra_fields`：

| 预设 | 允许的扩展字段 | 说明 |
| --- | --- | --- |
| `general` *（默认）* | *（无）* | 适合任意主题的轻量个人知识库 |
| `work-projects` | `project`, `scope_type`, `scope_id`, `project_id`, `owner`, `review_due`, `fact_status`, `evidence_status`, `authority`, `closed_at`, `closure_evidence`, `support_trigger`, `superseded_by` | 结构化项目推进记录；加传 `--with-l0-guard` 可启用严格 L0 章节与待办上限守卫 |
| `personal-life` | `category`, `person`, `event_date` | 高隐私个人计划、重要联系人与生活节点 |
| `investing` | `ticker`, `thesis_status`, `horizon`, `risk_level` | 投研与逻辑跟踪，强调 `business_fact_as_of` 日期标注 |

---

## 导入已有笔记、多源数据与联系人

导入过程对源路径严格只读，自动跳过 `.obsidian/`、`.git/` 等隐藏目录与符号链接，默认跳过命中密钥规则的条目（`SECRET_DETECTED`，可用 `--allow-secrets` 放行并告警），出错时自动原子回滚：

```bash
# 业务空间导入：markdown | obsidian | notion | json | memory-file（另支持一次性 legacy）
memdock import --from notion \
  --source /path/to/notion-export \
  --space-id my-project \
  --target-layer L1 \
  --link-people \
  --dry-run --json

# 按标题拆分单个 MEMORY.md / CLAUDE.md（--split-level 1|2）
memdock import --from memory-file \
  --source /path/to/MEMORY.md \
  --space-id my-project \
  --split-level 2 \
  --update-existing

# 联系人导入至 ~/.memdock/people/（people-markdown | people-csv；无需也不能传 --space-id）
memdock import --from people-csv \
  --source /path/to/contacts.csv \
  --dry-run --json
```

- **多源格式**：`markdown`、`obsidian`、`notion`（剥离文件名、标题与内部 `.md` 链接末尾 32 位十六进制 ID）、`json`（`.json`/`.jsonl` 文件或目录）、`memory-file`、`people-markdown`、`people-csv`（自动探测 `UTF-8-SIG` / `UTF-8` / `GB18030` 并无损保留未知列），以及一次性空目标暂存 `legacy`。
- **`--link-people` 自动关联**：唯一命中的 `[[姓名]]`/`[[别名]]` 自动写入 `people` frontmatter；同名歧义记录到 `ambiguous_people_links` 绝不乱猜。
- **源指纹幂等增量同步**：以相对路径 `imported_from` + `imported_source_hash`（受系统字段保护防 Agent 篡改）追踪来源；重复运行跳过未改条目（`skipped_unchanged`），变动条目列入 `changed_sources`，传入 `--update-existing` 可保留原 `id` 并先在 `private/backups/` 备份后原地更新。
- **无结构资料**（聊天记录等）：参阅[运维手册](https://github.com/littleshell112/MemDock/blob/main/docs/MANUAL.md)与[Agent 安装手册](https://github.com/littleshell112/MemDock/blob/main/docs/INSTALL_FOR_AGENTS.md)中的 Agent 辅助提炼流程。

---

## 个人总控模式、人脉库与全局摘要

在不破坏普通项目工作区 1:1 严格隔离的前提下，MemDock 支持跨空间个人记忆检索（`mode="hub"`）、外置人脉关系库（`people/`）与全局摘要层（`user/digest/`）：

- **个人总控模式（`memdock hub`）**：
  - **独立 Hub 工作区**：`memdock hub --workspace /path/to/personal-hub --client antigravity --allowed-spaces "*" --lang zh` 创建跨空间总控目录（`config.toml` 缺失时自动引导创建），使用复合 ID（`<space_id>/<card_id>`）、`space:<id>` 过滤、空 `mem_index` 返回 `profile_entry` + `digest_entry`，并内置四步“做梦”工作流（业务空间保持严格只读）。
  - **项目内只读双挂**：`memdock hub --attach --workspace /path/to/project` 为既有已绑定项目追加严格只读的 Hub 实例（`--hub-read-only`）。
  - **全局纯聊天片段**：`memdock hub --global-snippet --client claude-desktop --lang zh` 输出可粘贴的全局配置片段而不修改宿主全局文件（默认 `--hub-read-only`，显式传 `--allow-hub-write` 才放开写）。高保密团队仓建议优先使用独立 Hub 工作区或通过 `--exclude-spaces` 排除敏感空间。
- **外置人脉库（`people/p_*.md`）**：
  - 保存人物卡（`name`、`aliases`、`disambiguation`、`org`、`role`、`status`、`identity_verified_as_of`），支持别名加权检索与隔离感知的 `related_cards` 动态反链（`normal` 模式绝不泄露未授权空间）。
  - 通过 `memdock init --people-access read_only|read_write` 按工作区按需授权（默认 `none`）。
- **全局摘要（`user/digest/d_*.md`）与离线雷达**：
  - 在 `user/digest/` 维护 `active` 与 `periodic` 摘要卡，配合离线 `memdock overview --write-catalog` 与 `memdock dream-audit` 完成全局盘点。

---

## 健康巡检与离线恢复

```bash
memdock --version         # 查看 CLI 版本
memdock doctor            # 检查配置、只读开关、锁、FROZEN 标志、people/digest 健康度与客户端对齐
memdock verify            # 校验全部已绑定工作区与客户端配置（含附加 Hub）
memdock overview --write-catalog   # 汇总空间、人脉与摘要，并原子写入只读 user/catalog.md
memdock dream-audit --since 2026-12-01  # 严格只读离线审计（近期变更、陈旧 L0、失效引用）
```

<details>
<summary><b>回收站、写前快照、解锁、解冻与旧入口脚本</b></summary>

```bash
memdock trash list        # 查看 private/trash/ 中的软删卡片
memdock trash restore --file <TRASH_FILENAME>.md   # 自动识别 .meta.json 中的 entity_kind（space/people/digest）恢复

memdock backups list      # 查看 private/backups/ 中的写前快照
memdock backups restore --file <BACKUP_FILENAME>.md --target-kind space --space-id <SPACE_ID> --rel-path L1/note.md --force
memdock backups restore --file <PEOPLE_BACKUP>.md --target-kind people --rel-path <PERSON_ID>.md --force

memdock unlock            # 清理死进程遗留锁文件
memdock unfreeze          # 人工排查后解除 FROZEN 状态
```

旧入口脚本（`memdock-server`、`memdock-bind`、`memdock-admin`、`memdock-migrate`、`memdock-bench`）保持完整兼容。

</details>

---

## 开发与测试

```bash
git clone https://github.com/littleshell112/MemDock.git
cd MemDock
uv sync --dev
uv run pytest -v
```

参阅 [运维手册](https://github.com/littleshell112/MemDock/blob/main/docs/MANUAL.md)、[Agent 安装手册](https://github.com/littleshell112/MemDock/blob/main/docs/INSTALL_FOR_AGENTS.md)、[贡献规范](https://github.com/littleshell112/MemDock/blob/main/CONTRIBUTING.md)、[行为准则](https://github.com/littleshell112/MemDock/blob/main/CODE_OF_CONDUCT.md)、[安全策略](https://github.com/littleshell112/MemDock/blob/main/SECURITY.md)、[版本变更](https://github.com/littleshell112/MemDock/blob/main/CHANGELOG.md) 以及 [验收报告](https://github.com/littleshell112/MemDock/blob/main/docs/ACCEPTANCE_REPORT.md)。

## 开源协议

基于 [Apache License, Version 2.0](https://github.com/littleshell112/MemDock/blob/main/LICENSE) 发布。
