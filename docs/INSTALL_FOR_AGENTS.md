# Installing MemDock with an AI Agent

This document is a deterministic runbook for AI agents (Antigravity, Codex CLI, Claude Code, Cursor, etc.) installing and binding MemDock for a user with zero manual config editing.

## Rules & Prohibitions

- **NEVER** modify global user client configs (e.g. Claude Desktop's global JSON), other workspaces, or existing memory hubs.
- **NEVER** read, copy, or migrate existing notes automatically (migration is a separate user-initiated `memdock import` step).
- **NEVER** download or execute unapproved installer scripts without asking the user first.
- **NEVER** claim MemDock is ready to use until `memdock doctor --json` reports `"healthy": true` AND the user has reloaded/restarted their MCP client.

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
uv tool install git+https://github.com/littleshell112/MemDock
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
  - `--read-only true` (start strictly read-only)
  - `--link-rules` (append an idempotent reference block into `AGENTS.md` / `CLAUDE.md`; off by default)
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
