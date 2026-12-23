# MemDock

**English** | [简体中文](README.zh-CN.md)

**Local-first Markdown memory for Claude Code, Cursor & Codex — zero Docker, zero vector DB, zero Git pollution.**

[![CI](https://github.com/Blaze1991124/MemDock/actions/workflows/ci.yml/badge.svg)](https://github.com/Blaze1991124/MemDock/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/memdock.svg)](https://pypi.org/project/memdock/)
[![Python](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](pyproject.toml)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

<!-- Demo GIF placeholder: uncomment once recorded
![MemDock demo: zero-config bind, mem_index lookup, secret-scan block, and clean git status](docs/assets/demo.gif)
-->

---

## 60-Second Zero-Config Setup

### Option A: Let your AI agent install and bind it (Recommended)

Paste this prompt into Claude Code, Cursor, Codex CLI, or Antigravity inside any project directory:

```text
Follow docs/INSTALL_FOR_AGENTS.md in https://github.com/Blaze1991124/MemDock to install MemDock (`uv tool install memdock`, or fallback to `uv tool install git+https://github.com/Blaze1991124/MemDock`), bind this workspace with `memdock init --json`, run `memdock doctor --json` to verify health, and tell me when to reload MCP.
```

### Option B: Manual install (Python 3.11+ & [`uv`](https://docs.astral.sh/uv/))

```bash
# Recommended: install the published CLI and MCP server from PyPI
uv tool install memdock

# Alternative: install directly from GitHub
# uv tool install git+https://github.com/Blaze1991124/MemDock

# Preview, then bind the current Git repository (auto-detects client markers)
memdock init --dry-run --json
memdock init --json

# Verify health
memdock doctor --json
```

---

## Architecture: Dual Storage Modes & Fail-Closed Guardrails

```mermaid
flowchart LR
    Client["AI Client (Claude Code, Cursor, Codex, Antigravity)"] -->|"stdio MCP (3 tools)"| Server["MemDock Server (mem_index / mem_read / mem_write)"]
    Server --> Scan["Pre-Write Secret Scanner (11 stdlib rules, zero echo)"]
    Scan -->|"pass"| Lock["FileLock + base_version + Snapshot"]
    Scan -->|"SECRET_DETECTED"| Reject["Reject Write (no disk change)"]
    Lock -->|"external (default)"| ExtSpace["~/.memdock/spaces/<space_id>/ (L0 / L1 / L2)"]
    Lock -->|"in_repo (optional)"| InRepoSpace["<workspace>/.memdock/ (L0 / L1 / L2)"]
    Lock --> Runtime["Always External: ~/.memdock/private/{locks,backups,trash}"]
    Server --> Privacy["visibility: private + <private> block redaction"]
    Server --> Exclude[".git/info/exclude managed block (never edits .gitignore)"]
```

- **Exactly 3 MCP tools** (`mem_index`, `mem_read`, `mem_write`) with standard MCP `ToolAnnotations` and handshake `instructions`.
- **Single runtime dependency**: `mcp>=2.4.0,<3` (everything else is pure Python standard library).
- **Operational commands stay offline**: `doctor`, `verify`, `trash`, `backups`, `unlock`, and `unfreeze` are human CLI commands, never exposed as MCP tools.

---

## Why MemDock?

- **Zero-Infra**: Plain UTF-8 Markdown cards (`L0` active status, `L1` durable facts, `L2` details) indexed by an in-memory `mtime` cache (~5 ms P95 warm query on a 154-card synthetic benchmark). No Docker, no external database, no login, no separate LLM API key.
- **Zero Git Pollution**: Client configs and rule files are ignored only inside a managed `# >>> memdock managed >>>` block in `.git/info/exclude` — your repo's `.gitignore` is never modified. Cards default to `visibility: private`, and `<private>...</private>` blocks trigger anti-leak notices and `mem_index` snippet redaction.
- **Fail-Closed Safety**: 11 pure-stdlib pre-write credential rules (`SECRET_DETECTED` with zero secret echo, even inside code blocks and `<private>` tags), optimistic `base_version` locking, pre-write snapshots (`private/backups/`), and recoverable soft-delete trash (`private/trash/`).

### How MemDock Compares

| Dimension | MemDock | Vector / Cloud-Hosted Agent Memory | Minimal Markdown MCP Servers |
| --- | --- | --- | --- |
| **Infrastructure dependencies** | Single Python package (`mcp>=2.4.0,<3`); plain Markdown + in-memory `mtime` cache | Typically requires a vector DB, embedding service, Docker container, or hosted cloud account | Lightweight local process over plain Markdown files |
| **Zero Git pollution in team repos** | `external` mode keeps cards outside the repo; local client files isolated via `.git/info/exclude` | Cloud/external DB keeps data out of Git, though local client config management varies | Varies; often writes memory or config directly inside the repository |
| **Pre-write secret scanning** | Built-in fail-closed scanner (11 high-confidence stdlib rules, zero echo, blocks before disk write) | Not generally provided as a local pre-write Markdown gate | Usually omitted |
| **Pre-write snapshots & recoverable trash** | Automatic `private/backups/` snapshots, `private/trash/` soft-delete, and `base_version` optimistic locks | Depends on external DB backup tooling or vendor retention policies | Typically relies on manual edits or Git history only |
| **Zero-config multi-client setup** | `memdock init` auto-detects workspace markers and configures Claude Code, Cursor, Codex, Antigravity, or generic stdio | Usually requires API keys, daemon setup, and manual per-client config edits | Typically requires manually editing each client's MCP JSON/TOML |

---

## Two Storage Modes

| Dimension | `external` (Default) | `in_repo` (Optional) |
| --- | --- | --- |
| **Best for** | Team Git repos and shared workspaces | Personal private repos and solo projects |
| **Card location** | `~/.memdock/spaces/<space_id>/` | `<workspace>/.memdock/` (or custom `--memory-subdir`) |
| **Git impact** | Zero pollution: client config auto-excluded via `.git/info/exclude` | Cards sync with your repo; client config auto-excluded via `.git/info/exclude` |
| **Runtime state** | `private/{locks,backups,trash}` & `user/profile.md` in `~/.memdock/` | **Still external** in `~/.memdock/` — never pollutes repo Git history |
| **Privacy guardrail** | `visibility: private` default + `<private>...</private>` notices & redaction | Same boundaries enforced |

---

## Client Quickstart

> Generated rule files default to English (`--lang en`). Pass `--lang zh` to `memdock init`, `memdock bind`, or `memdock curate` to generate Chinese rule files.
>
> **Memory Home precedence**: `--memory-home` > `MEMDOCK_HOME` > `MEMORY_HOME` > `~/.memdock`.
>
> **Safety defaults**: `memdock init` defaults to `--read-only false --write-policy ask_delete_only`. Pass `--read-only true` to start strictly read-only.

### 1. Claude Code & Cursor

```bash
# Claude Code — merges .mcp.json + writes .memdock-rules.md (auto-excluded in .git/info/exclude)
memdock init --workspace /path/to/repo --space-id dev --client claude-code

# Cursor — merges .cursor/mcp.json + writes .cursor/rules/memdock.mdc (auto-excluded in .git/info/exclude)
memdock init --workspace /path/to/repo --space-id dev --client cursor
```

### 2. Codex CLI

```bash
# Personal private repo with in-repo Markdown cards (.memdock/)
memdock init \
  --workspace /path/to/my-project \
  --space-id my-project \
  --storage in-repo \
  --memory-subdir .memdock \
  --client codex \
  --preset general
```

Idempotently merges `[mcp_servers.<server_name>]` into `<workspace>/.codex/config.toml` (preserving existing MCP servers), writes `<workspace>/.codex/memdock-rules.md`, and excludes both in `.git/info/exclude` without ignoring `.memdock/`.

### 3. Antigravity

```bash
# Team Git repo (external mode, zero Git pollution)
memdock init \
  --workspace /path/to/team-repo \
  --space-id team-work \
  --client antigravity \
  --preset work-projects
```

Generates a self-contained plugin under `<workspace>/.agents/plugins/memory-hub-<slug>/` (including bundled `hooks/mem_write_gate.py`) and excludes it via `.git/info/exclude`.

### 4. Claude Desktop & Generic MCP

```bash
# Prints a ready-to-paste stdio JSON snippet; writes zero files to your workspace
memdock init --workspace /path/to/repo --space-id dev --client claude-desktop
memdock init --workspace /path/to/repo --space-id dev --client generic
```

---

## Space Presets

Presets expand into explicit `allowed_extra_fields` in `config.toml` at `init`/`bind` time:

| Preset | Allowed Extra Fields | Notes |
| --- | --- | --- |
| `general` *(default)* | *(none)* | Lightweight personal knowledge base for any topic |
| `work-projects` | `project`, `scope_type`, `scope_id`, `project_id`, `owner`, `review_due`, `fact_status`, `evidence_status`, `authority`, `closed_at`, `closure_evidence`, `support_trigger`, `superseded_by` | Structured project tracking; add `--with-l0-guard` for strict L0 section/todo checks |
| `personal-life` | `category`, `person`, `event_date` | High-privacy personal plans, contacts, and milestones |
| `investing` | `ticker`, `thesis_status`, `horizon`, `risk_level` | Investment research with strict `business_fact_as_of` dating |

---

## Import Existing Markdown or Obsidian Notes

Imports are strictly read-only on source files, skip `.obsidian/` and `.git/`, deduplicate colliding filenames, preserve conflicting frontmatter under `imported_*`, skip credential matches by default (`--allow-secrets` to override with warnings), and roll back cleanly on error:

```bash
# Preview first (writes nothing)
memdock import --from obsidian \
  --source /path/to/obsidian-vault \
  --space-id my-project \
  --target-layer L1 \
  --dry-run

# Apply import
memdock import --from obsidian \
  --source /path/to/obsidian-vault \
  --space-id my-project \
  --target-layer L1
```

`--from markdown` and `--from legacy` are also supported.

---

## Health Checks & Offline Recovery

```bash
memdock --version         # Print CLI version
memdock doctor            # Check config, read-only gates, locks, FROZEN sentinel, and client alignment
memdock verify            # Verify all bound workspaces and client configs

memdock trash list        # Inspect soft-deleted cards in private/trash/
memdock trash restore --file <TRASH_FILENAME>.md

memdock backups list      # Inspect pre-write snapshots in private/backups/
memdock backups restore --file <BACKUP_FILENAME>.md --space-id <SPACE_ID> --rel-path L1/note.md --force

memdock unlock            # Clear stale dead-PID lockfiles
memdock unfreeze          # Lift FROZEN sentinel after manual inspection
```

Legacy entrypoints (`memdock-server`, `memdock-bind`, `memdock-admin`, `memdock-migrate`, `memdock-bench`) remain supported.

---

## Development & Testing

```bash
git clone https://github.com/Blaze1991124/MemDock.git
cd MemDock
uv sync --dev
uv run pytest -v
```

See [docs/MANUAL.md](docs/MANUAL.md) for the full operator manual, [CONTRIBUTING.md](CONTRIBUTING.md) for contributor guidelines, [SECURITY.md](SECURITY.md) for vulnerability reporting, [CHANGELOG.md](CHANGELOG.md) for release notes, and [docs/ACCEPTANCE_REPORT.md](docs/ACCEPTANCE_REPORT.md) for verification records.

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
