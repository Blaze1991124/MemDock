# Installing MemDock with an AI Agent

This document is a deterministic runbook for AI agents (Antigravity, Codex CLI, Claude Code, Cursor, etc.) installing and binding MemDock for a user with zero manual config editing.

## Rules & Prohibitions

- **NEVER** modify global user client configs (e.g. Claude Desktop's global JSON), other workspaces, or existing memory hubs.
- **NEVER** read, copy, or migrate existing notes automatically (migration is a separate user-initiated `memdock import` step).
- **NEVER** download or execute unapproved installer scripts without asking the user first.
- **NEVER** claim MemDock is ready to use until `memdock doctor --json` reports `"healthy": true` AND the user has reloaded/restarted their MCP client.

## Migrating Existing Notes & Contacts (User-Initiated)

Only begin migration when the user explicitly asks to import or distill existing notes, contacts, or chat history.

### 1. Structured Sources (`memdock import`)

For Markdown/Obsidian vaults, Notion exports, JSON/JSONL dumps, single `MEMORY.md` / `CLAUDE.md` files, people Markdown directories, or CSV contact sheets, always preview first with the deterministic offline CLI:

```bash
# Preview business-space import (supports: markdown, obsidian, notion, json, memory-file)
memdock import --from notion \
  --source /path/to/export \
  --space-id <space_id> \
  --target-layer L1 \
  --link-people \
  --dry-run --json

# Preview people import into <MEMORY_HOME>/people/ (supports: people-markdown, people-csv;
# do NOT pass --space-id, --target, --link-people, or --split-level)
memdock import --from people-csv \
  --source /path/to/contacts.csv \
  --dry-run --json
```

- Inspect the JSON report before applying: review `planned_files`, `planned_updates`, `changed_sources`, `ambiguous_people_links`, `potential_duplicates`, and `secret_findings`.
- Re-runs are idempotent via `imported_from` + `imported_source_hash`: unchanged entries are skipped (`skipped_unchanged`), and modified sources require explicit `--update-existing` (updates in place while preserving original `id` and backing up the previous card to `private/backups/`).
- Use `--split-level 1` or `--split-level 2` with `--from memory-file` when overriding auto heading detection.
- Keep `--from legacy` only for one-shot empty-target staging (`--link-people`, `--update-existing`, and `--split-level` are rejected; use `--from markdown` instead).
- Run without `--dry-run` only after the user confirms.

### 2. Unstructured Sources (Approval-Gated `mem_write` Distillation)

For raw chat exports, meeting transcripts, or unformatted scratchpads (MemDock does not bundle LLM APIs):

1. Read the source files in small batches and distill candidate items (`L0` active status, `L1` durable facts/decisions, `L2` reference details, and `people` profiles where explicitly supported).
2. Present a numbered proposal (target space/layer, titles, `business_fact_as_of`, and privacy/`<private>` boundaries) for user confirmation.
3. Persist approved items using `mem_write` (protected by write-approval policies, fail-closed `SECRET_DETECTED` scanning, and `private/backups/`).

## Step-by-Step Procedure

### 1. Prerequisite Check

Run:

```bash
python --version   # or python3 --version on Linux/macOS
uv --version
```

- Requires Python **3.11+** and `uv`.
- If either is missing, **stop and ask the user for approval** before following the official `uv` installation instructions.

### 2. Install MemDock (Persistent Tool Environment)

Run:

```bash
# Recommended: install from PyPI
uv tool install memdock

# Fallback: install directly from GitHub
# uv tool install git+https://github.com/littleshell112/MemDock
```

- If already installed, upgrade with `uv tool upgrade memdock`.
- Do **not** run `memdock init` from an ephemeral `uvx` cache environment (`memdock init` rejects ephemeral cache paths so MCP configs do not break when caches are cleaned).

### 3. Preview Binding (Dry Run)

In the target project directory, run:

```bash
memdock init --dry-run --json
```

- Automatically resolves the Git repository root (or current directory), derives a safe `space_id`, and detects workspace MCP client markers (`.agents/`, `.codex/`, `.cursor/`, `.mcp.json`, `CLAUDE.md`).
- If the command exits with code `3` and `"status": "needs_client"`, ask the user which client they are using (`antigravity`, `codex`, `claude-code`, `cursor`, `claude-desktop`, or `generic`), then re-run with `--client <name>`.

### 4. Apply Binding

Run:

```bash
memdock init --json
```

(Or include `--client <name>` if determined in Step 3.)

- Only ask about optional flags when the user explicitly requests them:
  - `--storage in-repo` (store cards inside `<workspace>/.memdock/` to sync with a private repo)
  - `--preset work-projects|personal-life|investing` (default is `general`)
  - `--people-access read_only|read_write` (grant access to external `~/.memdock/people/`; default is `none`)
  - `--read-only true` (start strictly read-only)
  - `--link-rules` (append an idempotent reference block into `AGENTS.md` / `CLAUDE.md`; off by default)
- For cross-space personal memory (`mode="hub"`), use `memdock hub --workspace <dir> --client <name>` (standalone), `memdock hub --attach --workspace <project>` (attached read-only Hub), or `memdock hub --global-snippet --client <name>` (non-project global chat snippet; never touches global client files).
- Re-running `memdock init --json` on an already-bound workspace is idempotent (`"status": "already_bound"`, exit code `0`).

### 5. Self-Check

Run:

```bash
memdock doctor --json
```

- Verify `"healthy": true`.
- If `"healthy": false`, report the exact `"issues"` list to the user without manually editing `config.toml`.

### 6. Handoff to User

Relay the `"next_steps"` from Step 4 clearly:

1. Ask the user to restart or reload MCP servers in their client.
2. After reload, verify connectivity by calling `mem_index()` with empty arguments.
