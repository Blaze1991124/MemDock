# Contributing to MemDock

Thank you for contributing to MemDock. Keep changes minimal, tested, and aligned with the invariants below.

## Development Setup

Requires Python **3.11+** and [`uv`](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/littleshell112/MemDock.git
cd MemDock
uv sync --dev
```

## Running Tests & Checks

```bash
# Full test suite
uv run pytest -v

# On Windows if an active MCP host locks .venv scripts
uv run --no-sync pytest -v

# Repo hygiene and bundled/template byte-parity checks
uv run pytest tests/test_repo_hygiene.py tests/test_bundled_sync.py -v

# Verify sdist and wheel packaging
uv build
```

CI runs `pytest` on `ubuntu-latest` (Python `3.11`, `3.12`, `3.13`) plus `windows-latest` and `macos-latest` (Python `3.12`) with `PYTHONUTF8=1`.

## Core Invariants

1. **Single runtime dependency**: Keep `[project].dependencies` limited to `mcp>=2.4.0,<3`. Do not add third-party runtime dependencies without prior maintainer approval.
2. **MCP tool contract**: Expose exactly 3 MCP tools (`mem_index`, `mem_read`, `mem_write`). Never expose offline admin commands as MCP tools. Keep `mem_index` entries strictly limited to their 8-key schema.
3. **Storage isolation**: Support both `external` and `in_repo` modes, and keep `private/{locks,backups,trash}`, `people/`, and `user/{profile.md,digest/,catalog.md}` external under `<MEMORY_HOME>`.
4. **Fail-closed safety**: Preserve `SECRET_DETECTED` pre-write scanning with zero echo, `visibility: private` defaults, and `<private>...</private>` notices and snippet redaction.
5. **Non-invasive defaults**: Never modify `.gitignore`, global client configs, or add interactive `input()` prompts. Keep V1.3–V1.6 `config.toml` and legacy `memdock-*` entrypoints backward compatible.
6. **Bundled/template parity**: Keep these pairs byte-for-byte identical:
   - `src/memdock/bundled/mem_write_gate.py` <-> `templates/workspace-plugin/hooks/mem_write_gate.py`
   - `src/memdock/bundled/work_l0_guard.py` <-> `templates/guards/work_l0_guard.py`
7. **Cross-platform & encoding**: Read and write all text files as UTF-8 without BOM (`encoding="utf-8"`), use `pathlib.Path`, reuse `_safe_replace_file` for cross-drive moves, and keep tests isolated in `tmp_path`.
8. **Hygiene**: Never commit personal paths, usernames, real credentials, or realistic secret fixtures (construct fake tokens dynamically in tests).

## Pull Request Checklist

- [ ] Tests pass locally (`uv run pytest -v`)
- [ ] `tests/test_repo_hygiene.py` and `tests/test_bundled_sync.py` pass
- [ ] New CLI flags, config fields, architecture changes, or behaviors are synced across docs (`README.md`, `README.zh-CN.md`, `docs/MANUAL.md`, `docs/INSTALL_FOR_AGENTS.md`, `SECURITY.md`) and visual architecture diagrams (`docs/assets/architecture-*.png`) as applicable
- [ ] No new runtime dependencies or personal paths introduced
