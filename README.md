<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/logo-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/logo-light.svg">
  <img alt="MemDock logo" src="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/logo-light.svg" width="76" height="76">
</picture>

<h1>MemDock</h1>

<p><b>Local-first Markdown memory for Claude Code, Cursor &amp; Codex — zero Docker, zero vector DB, zero Git pollution.</b></p>

<p><b>English</b> · <a href="https://github.com/littleshell112/MemDock/blob/main/README.zh-CN.md">简体中文</a></p>

<p>
  <a href="https://github.com/littleshell112/MemDock/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/littleshell112/MemDock/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://pypi.org/project/memdock/"><img alt="PyPI" src="https://img.shields.io/pypi/v/memdock"></a>
  <a href="https://github.com/littleshell112/MemDock/blob/main/pyproject.toml"><img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-blue.svg"></a>
  <a href="https://github.com/littleshell112/MemDock/blob/main/LICENSE"><img alt="License" src="https://img.shields.io/badge/License-Apache_2.0-blue.svg"></a>
  <a href="https://glama.ai/mcp/servers/littleshell112/MemDock"><img alt="MemDock MCP server – quality and maintenance score on Glama" src="https://glama.ai/mcp/servers/littleshell112/MemDock/badges/score.svg"></a>
</p>

<p>
  <a href="#quickstart">Quickstart</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#compare">Compare</a> ·
  <a href="#clients">Clients</a> ·
  <a href="#import-existing-notes-multi-source-exports--contacts">Import</a> ·
  <a href="#personal-hub-mode-people-store--global-digest">Hub &amp; People</a>
</p>

<p>
  <img alt="MemDock demo: zero-config bind, mem_index lookup, secret-scan block, and clean git status" src="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/demo.gif" width="820">
</p>

</div>

---

## Quickstart

### Option A: Let your AI agent install and bind it (Recommended)

Paste this prompt into Claude Code, Cursor, Codex CLI, or Antigravity inside any project directory:

```text
Follow docs/INSTALL_FOR_AGENTS.md in https://github.com/littleshell112/MemDock
to install MemDock (`uv tool install memdock`, or fallback to
`uv tool install git+https://github.com/littleshell112/MemDock`),
bind this workspace with `memdock init --json`,
run `memdock doctor --json` to verify health,
and tell me when to reload MCP.
```

### Option B: Manual install (Python 3.11+ & [`uv`](https://docs.astral.sh/uv/))

```bash
# Recommended: install the published CLI and MCP server from PyPI
uv tool install memdock

# Alternative: install directly from GitHub
# uv tool install git+https://github.com/littleshell112/MemDock

# Preview, then bind the current Git repository (auto-detects client markers)
memdock init --dry-run --json
memdock init --json

# Verify health
memdock doctor --json
```

---

## Architecture

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/architecture-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/architecture-light.png">
    <img alt="MemDock V1.7 architecture: AI clients and global chat (mode=hub) connect via stdio MCP (3 tools) to MemDock Server with SessionCapabilities, passing through an 11-rule fail-closed pre-write secret scanner and FileLock atomic commit gate into external or in_repo Markdown storage, with people/, user/{profile,digest,catalog}, and private/{locks,backups,trash} always externalized and repo-local ignores isolated in .git/info/exclude." src="https://raw.githubusercontent.com/littleshell112/MemDock/main/docs/assets/architecture-light.png" width="900">
  </picture>
</p>

- **Exactly 3 MCP tools** (`mem_index`, `mem_read`, `mem_write`) with standard MCP `ToolAnnotations` and handshake `instructions`.
- **Single runtime dependency**: `mcp>=2.4.0,<3` (everything else is pure Python standard library).
- **Operational commands stay offline**: `overview`, `dream-audit`, `doctor`, `verify`, `trash`, `backups`, `unlock`, and `unfreeze` are human CLI commands, never exposed as MCP tools.

---

## Compare

### Why MemDock?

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
| **Runtime state** | `private/{locks,backups,trash}`, `people/`, & `user/{profile.md,digest/,catalog.md}` in `~/.memdock/` | **Still external** in `~/.memdock/` — never pollutes repo Git history |
| **Privacy guardrail** | `visibility: private` default + `<private>...</private>` notices & redaction | Same boundaries enforced |

---

## Clients

> Generated rule files default to English (`--lang en`). Pass `--lang zh` to `memdock init`, `memdock bind`, `memdock hub`, or `memdock curate` to generate Chinese rule files.
>
> **Memory Home precedence**: `--memory-home` > `MEMDOCK_HOME` > `MEMORY_HOME` > `~/.memdock`.
>
> **Safety defaults**: `memdock init` defaults to `--read-only false --write-policy ask_delete_only`. Pass `--read-only true` to start strictly read-only.

### Claude Code & Cursor

```bash
# Claude Code — merges .mcp.json + writes .memdock-rules.md (auto-excluded in .git/info/exclude)
memdock init --workspace /path/to/repo --space-id dev --client claude-code

# Cursor — merges .cursor/mcp.json + writes .cursor/rules/memdock.mdc (auto-excluded in .git/info/exclude)
memdock init --workspace /path/to/repo --space-id dev --client cursor
```

<details>
<summary><b>Codex CLI</b> (in-repo or external Markdown cards)</summary>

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

</details>

<details>
<summary><b>Antigravity</b> (self-contained workspace plugin + write-gate hook)</summary>

```bash
# Team Git repo (external mode, zero Git pollution)
memdock init \
  --workspace /path/to/team-repo \
  --space-id team-work \
  --client antigravity \
  --preset work-projects
```

Generates a self-contained plugin under `<workspace>/.agents/plugins/memory-hub-<slug>/` (including bundled `hooks/mem_write_gate.py`) and excludes it via `.git/info/exclude`.

</details>

<details>
<summary><b>Claude Desktop &amp; Generic MCP</b> (zero workspace files)</summary>

```bash
# Prints a ready-to-paste stdio JSON snippet; writes zero files to your workspace
memdock init --workspace /path/to/repo --space-id dev --client claude-desktop
memdock init --workspace /path/to/repo --space-id dev --client generic
```

</details>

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

## Import Existing Notes, Multi-Source Exports & Contacts

Imports are strictly read-only on source files, skip hidden dirs (`.obsidian/`, `.git/`) and symlinks, avoid secret leaks (`SECRET_DETECTED` skips matching entries by default; `--allow-secrets` overrides with warnings), and roll back cleanly on error:

```bash
# Business spaces: markdown | obsidian | notion | json | memory-file (plus one-shot legacy)
memdock import --from notion \
  --source /path/to/notion-export \
  --space-id my-project \
  --target-layer L1 \
  --link-people \
  --dry-run --json

# Single MEMORY.md / CLAUDE.md split by headings (--split-level 1|2)
memdock import --from memory-file \
  --source /path/to/MEMORY.md \
  --space-id my-project \
  --split-level 2 \
  --update-existing

# People contacts directly into ~/.memdock/people/ (people-markdown | people-csv; no --space-id)
memdock import --from people-csv \
  --source /path/to/contacts.csv \
  --dry-run --json
```

- **Formats**: `markdown`, `obsidian`, `notion` (strips 32-hex ID suffixes from filenames, titles, and internal `.md` links), `json` (`.json`/`.jsonl` files or directories), `memory-file`, `people-markdown`, `people-csv` (auto-detects `UTF-8-SIG` / `UTF-8` / `GB18030` and preserves unknown columns losslessly), and `legacy` (one-shot empty-target staging).
- **`--link-people`**: Auto-attaches unambiguous `[[Name]]`/`[[Alias]]` mentions to `people` frontmatter IDs; homonyms are logged to `ambiguous_people_links` without guessing.
- **Incremental sync**: Tracks relative `imported_from` + `imported_source_hash` (protected from agent tampering). Re-runs skip unchanged items (`skipped_unchanged`), report modified sources in `changed_sources`, and update in place with `--update-existing` (preserving original `id` + pre-update backup in `private/backups/`).
- **Unstructured exports** (chat logs, raw transcripts): see the Agent-assisted distillation workflow in the [Operator Manual](https://github.com/littleshell112/MemDock/blob/main/docs/MANUAL.md) and [Agent Install Runbook](https://github.com/littleshell112/MemDock/blob/main/docs/INSTALL_FOR_AGENTS.md).

---

## Personal Hub Mode, People Store & Global Digest

MemDock supports cross-space personal memory (`mode="hub"`), an external relationship store (`people/`), and a global digest layer (`user/digest/`) while preserving strict 1:1 isolation in normal project workspaces:

- **Personal Hub Mode (`memdock hub`)**:
  - **Standalone Hub workspace**: `memdock hub --workspace /path/to/personal-hub --client antigravity --allowed-spaces "*"` creates a dedicated cross-space workspace (bootstraps a minimal `config.toml` if missing) with composite IDs (`<space_id>/<card_id>`), `space:<id>` filters, `profile_entry` + `digest_entry` on empty `mem_index`, and the 4-step Dream workflow. Business spaces stay strictly read-only in `hub` mode.
  - **Attached read-only Hub**: `memdock hub --attach --workspace /path/to/project` adds a strictly read-only Hub server (`--hub-read-only`) alongside an existing bound project client.
  - **Global chat snippet**: `memdock hub --global-snippet --client claude-desktop` prints a copy-paste config snippet for non-project chat without touching global client files (defaults to `--hub-read-only`; opt in with `--allow-hub-write`). For confidential team repos, prefer a standalone Hub workspace or exclude sensitive spaces with `--exclude-spaces`.
- **External People Store (`people/p_*.md`)**:
  - Stores people cards (`name`, `aliases`, `disambiguation`, `org`, `role`, `status`, `identity_verified_as_of`) with alias-weighted search and isolation-aware `related_cards` backlinks (never leaks unauthorized spaces in `normal` mode).
  - Opt in per workspace via `memdock init --people-access read_only|read_write` (default `none`).
- **Global Digest (`user/digest/d_*.md`) & Dream Audits**:
  - Maintain `active` and `periodic` summaries in `user/digest/`, assisted by offline `memdock overview --write-catalog` and `memdock dream-audit`.

---

## Health Checks & Offline Recovery

```bash
memdock --version         # Print CLI version
memdock doctor            # Check config, read-only gates, locks, FROZEN sentinel, people/digest health, and client alignment
memdock verify            # Verify all bound workspaces and client configs (including attached hubs)
memdock overview --write-catalog   # Summarize spaces, people, and digests; write sanitized user/catalog.md
memdock dream-audit --since 2026-12-01  # Offline read-only audit for recent changes, stale L0s, and broken links
```

<details>
<summary><b>Trash, backups, unlock, unfreeze &amp; legacy entrypoints</b></summary>

```bash
memdock trash list        # Inspect soft-deleted cards in private/trash/
memdock trash restore --file <TRASH_FILENAME>.md   # Auto-dispatches space / people / digest via .meta.json

memdock backups list      # Inspect pre-write snapshots in private/backups/
memdock backups restore --file <BACKUP_FILENAME>.md --target-kind space --space-id <SPACE_ID> --rel-path L1/note.md --force
memdock backups restore --file <PEOPLE_BACKUP>.md --target-kind people --rel-path <PERSON_ID>.md --force

memdock unlock            # Clear stale dead-PID lockfiles
memdock unfreeze          # Lift FROZEN sentinel after manual inspection
```

Legacy entrypoints (`memdock-server`, `memdock-bind`, `memdock-admin`, `memdock-migrate`, `memdock-bench`) remain supported.

</details>

---

## Development & Testing

```bash
git clone https://github.com/littleshell112/MemDock.git
cd MemDock
uv sync --dev
uv run pytest -v
```

See the [Operator Manual](https://github.com/littleshell112/MemDock/blob/main/docs/MANUAL.md), [Agent Install Runbook](https://github.com/littleshell112/MemDock/blob/main/docs/INSTALL_FOR_AGENTS.md), [Contributing Guide](https://github.com/littleshell112/MemDock/blob/main/CONTRIBUTING.md), [Code of Conduct](https://github.com/littleshell112/MemDock/blob/main/CODE_OF_CONDUCT.md), [Security Policy](https://github.com/littleshell112/MemDock/blob/main/SECURITY.md), [Changelog](https://github.com/littleshell112/MemDock/blob/main/CHANGELOG.md), and [Acceptance Report](https://github.com/littleshell112/MemDock/blob/main/docs/ACCEPTANCE_REPORT.md).

## License

Licensed under the [Apache License, Version 2.0](https://github.com/littleshell112/MemDock/blob/main/LICENSE).
