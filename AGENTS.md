# MemDock Contributor & Coding Agent Guide

For repository developers and coding agents modifying MemDock source code. For end-user installation and workspace binding, see `docs/INSTALL_FOR_AGENTS.md`.

## Architecture & Security Invariants

Core package lives under `src/memdock/` (version `0.3.1` in `pyproject.toml`):

- **MCP & retrieval**: `server.py` (stdio MCP server, `ToolAnnotations`, handshake `instructions`), `index.py` (`mtime`-cached search & snippet redaction), `cards.py` (`L0`/`L1`/`L2` parsing, line ranges, `<private>` blocks, `same_space_refs`), `frontmatter.py`.
- **Write safety & guards**: `writer.py` (`FileLock`, `FROZEN` sentinel, atomic writes, pre-write backups, recoverable trash, cross-device safe move), `secret_scan.py` (pure-stdlib pre-write credential scanner), `guards.py`, `security.py`, `errors.py`.
- **Config & multi-client binding**: `config.py` (`config.toml`, canonical path/overlap checks), `presets.py`, `adapters.py` (`antigravity`, `codex`, `claude-code`, `cursor`, `claude-desktop`, `generic`, incremental `.git/info/exclude`), `bind.py`, `bundled/`.
- **CLI, migration & ops**: `cli.py` (unified `memdock` entrypoint), `admin.py` (`doctor`, `trash`, `backups`, `unlock`, `unfreeze`), `migrate.py` (`legacy`/`markdown`/`obsidian` import), `profile.py`, `benchmark.py`.

Hard invariants — never violate these:

- Expose **exactly 3 MCP tools**: `mem_index`, `mem_read`, `mem_write`. Never expose offline ops (`admin.py`) as MCP tools.
- Keep `mem_index` entries strictly limited to their existing 8-key schema (`id`, `layer`, `title`, `status_summary`, `business_fact_as_of`, `updated`, `version`, `snippet`).
- Support both storage modes: `external` (`<MEMORY_HOME>/spaces/<space_id>/`) and `in_repo` (`<workspace>/<memory_subdir>/`, default `.memdock`).
- **`private/{locks,backups,trash}` and `user/profile.md` must always remain external** under `<MEMORY_HOME>` (default `~/.memdock`), even in `in_repo` mode.
- Keep write-path credential scanning fail-closed (`SECRET_DETECTED`) with zero matched secret echo, including inside code blocks and `<private>` blocks.
- Preserve `visibility: private` defaults and paragraph-level `<private>...</private>` anti-leak notices and snippet redaction.
- Never modify a user's `.gitignore` or global client configs; manage repo-local ignores only via `.git/info/exclude` inside the `# >>> memdock managed >>>` block.
- Never add `input()` prompts or break backward compatibility for V1.3/V1.5 `config.toml` (single `client`, omitted `storage_mode`/`preset`) or legacy `memdock-*` scripts.

## Repo Hygiene & Sync Rules

- **Zero heavy runtime dependencies**: keep `[project].dependencies` limited to `mcp>=2.4.0,<3`. Do not add third-party runtime packages without explicit approval.
- **Bundled/template parity**: keep these pairs byte-for-byte identical whenever editing either file (enforced by `tests/test_bundled_sync.py`):
  - `src/memdock/bundled/mem_write_gate.py` <-> `templates/workspace-plugin/hooks/mem_write_gate.py`
  - `src/memdock/bundled/work_l0_guard.py` <-> `templates/guards/work_l0_guard.py`
- Never commit personal absolute paths, usernames, credentials, realistic secret fixtures, or private vault names. Construct fake secrets dynamically in tests (e.g., `"ghp_" + "A1" * 18`).
- Do not commit personal `<!-- memdock:begin --> ... <!-- memdock:end -->` link blocks added if running `memdock init --link-rules` inside this repository.
- Use optional env var `MEMDOCK_HYGIENE_EXTRA_PATTERNS` (comma- or newline-separated) for local-only hygiene checks.

## Cross-Platform Conventions

- Read and write all text files explicitly with UTF-8 and **no BOM** (`encoding="utf-8"`).
- Prefer `pathlib.Path` for path manipulation and `canonical_path` / `canonical_key` from `config.py` for comparisons and overlap checks.
- Do not assume `os.replace` succeeds across filesystems or Windows drives (`EXDEV` / `WinError 17`); reuse `_safe_replace_file` in `writer.py` for cross-root moves.
- Test assertions checking Python executables must accept `python`, `python3`, `python3.x`, and `python.exe` (e.g., `re.fullmatch(r"python(\d+(\.\d+)*)?(\.exe)?", Path(cmd).name.lower())`).

## Verification Commands

```bash
# Full test suite
uv run pytest -v

# On Windows if an existing MCP process locks .venv scripts
uv run --no-sync pytest -v

# Hygiene and bundled/template byte-identity checks
uv run pytest tests/test_repo_hygiene.py tests/test_bundled_sync.py -v
```

- **CI matrix** (`.github/workflows/ci.yml`): `ubuntu-latest` × Python `3.11`/`3.12`/`3.13`, plus `windows-latest` and `macos-latest` × Python `3.12`, with `PYTHONUTF8=1`.
- Keep changes tested in isolated `tmp_path` sandboxes; never touch a real `~/.memdock` directory during tests.

## Doc Sync Checklist

When changing CLI flags, exit codes, default behaviors, config fields, MCP tool schemas, or safety rules, review and update:

- `README.md` / `README.zh-CN.md` (English homepage & Chinese mirror, quickstart, CLI examples)
- `docs/MANUAL.md` (full operator manual & exit codes)
- `docs/INSTALL_FOR_AGENTS.md` (agent installation runbook)
- `templates/` (when rule text, hook behavior, or plugin layout changes)
- `docs/ACCEPTANCE_REPORT.md` and `pyproject.toml` (for versioned releases)
