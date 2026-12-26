## Summary

<!-- Briefly describe what changed and why. -->

## Type of Change

- [ ] Bug fix
- [ ] Feature
- [ ] Documentation
- [ ] Tests / CI / Packaging

## Checklist

- [ ] Tests pass locally (`uv run pytest -v` or `uv run --no-sync pytest -v`)
- [ ] `uv run pytest tests/test_repo_hygiene.py tests/test_bundled_sync.py -v` passes
- [ ] No new runtime dependencies added (`[project].dependencies` stays `mcp>=2.4.0,<3`)
- [ ] MCP surface stays at 3 tools (`mem_index`, `mem_read`, `mem_write`) and `mem_index` keeps its 8-key schema
- [ ] `private/{locks,backups,trash}`, `people/`, and `user/{profile.md,digest/,catalog.md}` remain external in both storage modes
- [ ] All text files are UTF-8 without BOM; no personal paths, credentials, or realistic secret fixtures committed
- [ ] Relevant docs and visual diagrams updated (`README.md`, `README.zh-CN.md`, `docs/MANUAL.md`, `docs/INSTALL_FOR_AGENTS.md`, `SECURITY.md`, `CHANGELOG.md`, `docs/assets/architecture-*.png`)
