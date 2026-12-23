# MemDock

**Local-First Personal Context Overlay & Knowledge Base for AI Agents (MCP)**  
**面向 AI Agent 的本地优先个人知识库与上下文叠加层（MCP）**

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](pyproject.toml)

---

## Why MemDock? / 为什么选择 MemDock？

MemDock gives your AI coding and writing agents durable, workspace-isolated personal memory over the Model Context Protocol (**MCP**) — with **zero infrastructure**:

- **Zero login, zero cloud lock-in, zero mandatory API keys**: reuses your existing AI client's reasoning power.
- **Zero Docker, zero vector DB**: plain UTF-8 Markdown cards (`L0` / `L1` / `L2`) with an in-memory `mtime` index (~5 ms P95 query).
- **Strict workspace isolation & safety**: only 3 MCP tools (`mem_index`, `mem_read`, `mem_write`) with standard MCP `ToolAnnotations` and initialization `instructions`, optimistic version locking, pre-write snapshots (`private/backups/`), recoverable soft-delete trash (`private/trash/`), fail-closed pure-stdlib secret scanning (`SECRET_DETECTED`), body-relative section line numbers with 1-hop `same_space_refs`, and card-level `visibility: private` + paragraph-level `<private>...</private>` anti-leak guardrails.

MemDock 通过标准 **MCP** 协议为你的 AI Agent 提供持久化、按工作区严格隔离的个人记忆与上下文叠加层，主打**零基础设施启动**：

- **无需登录、无需云端绑定、无需强制配置 LLM API Key**：直接复用你已有 AI 客户端的推理算力。
- **无需 Docker、无需向量数据库**：纯 UTF-8 Markdown 卡片（`L0` / `L1` / `L2`）+ 内存 `mtime` 缓存索引（热查询 P95 约 5 ms）。
- **严格隔离与安全兜底**：仅暴露 3 个 MCP 工具（`mem_index` / `mem_read` / `mem_write`），附带标准 MCP `ToolAnnotations` 与握手 `instructions`；内置乐观锁、写前快照（`private/backups/`）、可恢复回收站（`private/trash/`）、纯标准库写入前密钥扫描护栏（`SECRET_DETECTED`）、正文相对章节行号与 1-hop 同空间关联（`same_space_refs`），以及卡片级 `visibility: private` + 段落级 `<private>...</private>` 防外泄护栏。

---

## Two Storage Modes / 双存储模式对比

MemDock cleanly separates **team Git repositories** from **personal private projects**:

| Dimension / 维度 | `external` (Default / 默认) | `in_repo` (Optional / 可选) |
| --- | --- | --- |
| **Best for / 适用场景** | Team Git repos & shared workspaces<br>团队协作 Git 仓库 | Personal private repos & solo projects<br>个人私有项目（随项目 Git / 网盘同步） |
| **Card location / 卡片存放位置** | `~/.memdock/spaces/<space_id>/` | `<workspace>/.memdock/` (or custom `--memory-subdir`) |
| **Git impact / 对 Git 影响** | **Zero pollution**: client config auto-excluded via `.git/info/exclude` (never touches `.gitignore`) | Cards sync with your repo; local IDE/client config is auto-excluded via `.git/info/exclude` |
| **Runtime state / 运行期状态** | `private/{locks,backups,trash}` & `user/profile.md` live in `~/.memdock/` | **Still external** in `~/.memdock/` — never pollutes your repo Git history |
| **Anti-leak guardrail / 防外泄护栏** | `visibility: private` default; `mem_read` forbids copying private judgments into shared docs/commits | Same `visibility: private` / `shareable` boundary enforced |

---

## 60-Second Quickstart / 60 秒快速上手

### Install with your AI agent / 让 Agent 帮你安装（零配置推荐）

Paste this into your AI coding agent inside any project workspace:

> Follow `docs/INSTALL_FOR_AGENTS.md` in MemDock to install MemDock (`uv tool install git+https://github.com/Blaze1991124/MemDock`) and bind this project with `memdock init --json`, then run `memdock doctor --json` and tell me when to reload MCP.

将下面这句话直接发给当前项目里的 AI Agent 即可完成零配置安装与自检：

> 请按 MemDock 仓库的 `docs/INSTALL_FOR_AGENTS.md` 执行安装（`uv tool install git+https://github.com/Blaze1991124/MemDock`），在当前项目运行 `memdock init --json` 完成自动绑定，再执行 `memdock doctor --json` 自检并告诉我何时重载 MCP。

### 1. Install / 手动安装

Requires **Python 3.11+** and [`uv`](https://docs.astral.sh/uv/):

```bash
# Recommended: persistent tool install (no git clone needed)
uv tool install git+https://github.com/Blaze1991124/MemDock

# Zero-config bind in your project root (auto-detects Git root, space_id, and MCP client)
memdock init --dry-run --json
memdock init --json
```

Or install from a local clone for development:

```bash
git clone https://github.com/Blaze1991124/MemDock.git
cd MemDock
uv sync
```

### 2. Initialize a Workspace / 绑定你的第一个工作区

#### Antigravity (First-Class / 一等支持)

```bash
# Team Git repo (external mode, zero Git pollution)
uv run memdock init \
  --workspace /path/to/team-repo \
  --space-id team-work \
  --client antigravity \
  --preset work-projects
```

Generates a self-contained plugin at `<workspace>/.agents/plugins/memory-hub-<slug>/` (including bundled `hooks/mem_write_gate.py`) and automatically excludes it in `.git/info/exclude`.

#### ChatGPT Codex CLI (First-Class / 一等支持)

```bash
# Personal private repo (in-repo mode, cards live in .memdock/)
uv run memdock init \
  --workspace /path/to/my-project \
  --space-id my-project \
  --storage in-repo \
  --memory-subdir .memdock \
  --client codex \
  --preset general
```

Idempotently merges `[mcp_servers.<server_name>]` into `<workspace>/.codex/config.toml` (preserving any existing MCP servers), writes `<workspace>/.codex/memdock-rules.md`, and excludes both in `.git/info/exclude` without ignoring `.memdock/`.

#### Claude Code / Cursor / Claude Desktop / Generic MCP

```bash
# Claude Code (merges .mcp.json + writes .memdock-rules.md)
uv run memdock init --workspace /path/to/repo --space-id dev --client claude-code

# Cursor (merges .cursor/mcp.json + writes .cursor/rules/memdock.mdc)
uv run memdock init --workspace /path/to/repo --space-id dev --client cursor

# Claude Desktop or any generic MCP client (prints stdio JSON snippet, zero workspace files)
uv run memdock init --workspace /path/to/repo --space-id dev --client claude-desktop
uv run memdock init --workspace /path/to/repo --space-id dev --client generic
```

> **Memory Home Resolution / 数据目录解析优先级**: `--memory-home` > `MEMDOCK_HOME` > `MEMORY_HOME` > `~/.memdock`.
>
> **Safety Note / 安全说明**: `memdock init` defaults to `--read-only false --write-policy ask_delete_only` for 60-second usability. Pass `--read-only true` to start in strict read-only mode. Every write creates a pre-write backup in `private/backups/` and deletes move to `private/trash/`.

---

## Space Presets / 内置空间预设包

Presets expand into explicit `allowed_extra_fields` in `config.toml` at `init`/`bind` time (zero hidden runtime magic):

| Preset | Allowed Extra Fields | Notes / 说明 |
| --- | --- | --- |
| `general` *(default)* | *(none)* | Lightweight personal knowledge base for any topic / 零门槛通用个人知识库 |
| `work-projects` | `project`, `scope_type`, `scope_id`, `project_id`, `owner`, `review_due`, `fact_status`, `evidence_status`, `authority`, `closed_at`, `closure_evidence`, `support_trigger`, `superseded_by` | Structured project tracking; pass `--with-l0-guard` to enable strict L0 section/todo guard |
| `personal-life` | `category`, `person`, `event_date` | High-privacy personal plans, contacts, and milestones / 高隐私个人生活记录 |
| `investing` | `ticker`, `thesis_status`, `horizon`, `risk_level` | Investment research with strict `business_fact_as_of` dating and anti-leak rules / 投研与投资逻辑 |

---

## Import Existing Markdown or Obsidian Notes / 导入已有 Markdown 或 Obsidian 笔记

Import any Markdown folder or Obsidian vault into an initialized space (strictly read-only on source, skips `.obsidian/` and `.git/`, deduplicates filenames, preserves conflicting frontmatter in `imported_id`/`imported_layer`/`imported_validity`, and rolls back atomically on error):

```bash
# Preview first (dry-run writes nothing)
uv run memdock import --from obsidian \
  --source /path/to/obsidian-vault \
  --space-id my-project \
  --target-layer L1 \
  --dry-run

# Run import
uv run memdock import --from obsidian \
  --source /path/to/obsidian-vault \
  --space-id my-project \
  --target-layer L1
```

`--from markdown` and `--from legacy` (for `L0_Active`/`L0_Closed`/`L1` migration) are also supported.

---

## Health Checks & Offline Recovery / 健康巡检与离线恢复

All operational commands are strictly offline human CLI tools (never exposed as MCP tools):

```bash
# Check config validity, read-only gates, locks, FROZEN sentinel, and client alignment
uv run memdock doctor

# Verify all bound workspaces and client configs
uv run memdock verify

# Inspect and restore soft-deleted cards from private/trash/
uv run memdock trash list
uv run memdock trash restore --file <TRASH_FILENAME>.md

# Inspect and restore pre-write snapshots from private/backups/
uv run memdock backups list
uv run memdock backups restore --file <BACKUP_FILENAME>.md --space-id <SPACE_ID> --rel-path L1/note.md --force

# Clear dead-PID lockfiles or lift FROZEN sentinel after manual inspection
uv run memdock unlock
uv run memdock unfreeze
```

All legacy entrypoints (`memdock-server`, `memdock-bind`, `memdock-admin`, `memdock-migrate`, `memdock-bench`) remain 100% compatible.

---

## Development & Testing / 开发与测试

```bash
uv sync --dev
uv run pytest -v
```

See [docs/MANUAL.md](docs/MANUAL.md) for the full operations manual and [docs/ACCEPTANCE_REPORT.md](docs/ACCEPTANCE_REPORT.md) for verification results.

---

## License / 开源协议

Licensed under the [Apache License, Version 2.0](LICENSE).
