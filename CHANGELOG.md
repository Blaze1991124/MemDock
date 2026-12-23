# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.2] - 2026-12-23

### Added
- Centered bilingual README hero with adaptive light/dark SVG logo (`logo-light.svg` / `logo-dark.svg`), PyPI Downloads and GitHub Stars badges, in-page anchor navigation, and `demo.gif` preview.
- High-DPI static architecture diagrams (`architecture-{light,dark}.png`, `architecture-zh-{light,dark}.png`) replacing raw Mermaid blocks for clean GitHub and PyPI rendering.
- `CODE_OF_CONDUCT.md` (Contributor Covenant v2.1, aligned with `SECURITY.md` private reporting) and `.github/ISSUE_TEMPLATE/config.yml` routing Q&A and Show & Tell to GitHub Discussions.
- `Programming Language :: Python :: 3.13` classifier in `pyproject.toml` (verified on Python 3.13 locally and in CI).

### Changed
- Rewrote all image and repository document links in `README.md` and `README.zh-CN.md` to absolute `raw.githubusercontent.com` / `github.com/.../blob/main/` URLs for PyPI compatibility.
- Folded secondary client setups and verbose recovery CLI commands in both READMEs under `<details><summary>` sections.
- Optimized `.github/workflows/ci.yml`: added `paths-ignore` for docs/templates, `permissions: contents: read`, PR-only `concurrency` cancellation, and streamlined matrix (`ubuntu-latest` × `3.11`/`3.12`/`3.13`, `windows-latest` & `macos-latest` × `3.12`).

## [0.3.1] - 2026-12-23

### Added
- `--lang {en,zh}` option (default `en`) on `memdock init`, `memdock bind`, and `memdock curate` to control the language of generated workspace rule files.
- `-V` / `--version` flag on the top-level `memdock` CLI reading `memdock.__version__`.
- Bilingual homepage split: English `README.md` with architecture diagram, objective comparison table, and `README.zh-CN.md`.
- PyPI package metadata (PEP 639 license, keywords, classifiers, project URLs) and `.github/workflows/release.yml` for Trusted Publishing on `v*` tags.
- Open-source community files: `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, GitHub issue templates, and PR template.

### Changed
- Switched default generated workspace rules and reference templates (`templates/workspace-plugin/rules/AGENTS.md`, `templates/curation-plugin/rules/AGENTS.md`) to concise English; Chinese output remains available via `--lang zh`.
- Updated `templates/config.example.toml` to reflect the V1.6 contract (`storage_mode`, `memory_subdir`, `preset`, `client`).
- Updated `docs/MANUAL.md` and `docs/ACCEPTANCE_REPORT.md` for `0.3.1` and cleaned `.gitignore` comments.

## [0.3.0] - 2026-12-22

### Added
- **V1.6 security & provenance features (F1–F6)**:
  - Pure-stdlib pre-write secret scanner (`secret_scan.py`) covering 11 credential rules (`aws_access_key_id`, `github_token`, `gitlab_token`, `anthropic_api_key`, `openai_api_key`, `google_api_key`, `slack_token`, `stripe_live_key`, `http_auth_credential`, `db_uri_password`, `private_key_block`), failing closed with `SECRET_DETECTED` and zero secret echo.
  - Standard MCP `ToolAnnotations` on `mem_index`, `mem_read`, and `mem_write`.
  - Body-relative section line numbers (`start_line` / `end_line`, `line_count`) in `mem_read` alongside 1-hop `same_space_refs`.
  - Paragraph-level `<private>...</private>` block detection, anti-leak notices, and `mem_index` snippet redaction (keeping the strict 8-key schema).
  - MCP handshake `instructions`, self-describing `mem_write.changes` JSON schema, actionable validation errors, and card authoring conventions in generated rule files.
  - Zero-config `memdock init` with Git root detection, `space_id` slug derivation, multi-client marker detection, `--dry-run`, idempotent `already_bound` fast-path, `--link-rules`, ephemeral `uvx` cache rejection, and `docs/INSTALL_FOR_AGENTS.md`.
- Cross-device safe move fallback (`_safe_replace_file`) for `EXDEV` / `WinError 17`, incremental `.git/info/exclude` block merging, persisted `clients` list for multi-client alignment verification, `test_bundled_sync.py`, and repository `AGENTS.md`.

### Changed
- Aligned package dependency lower bound to `mcp>=2.4.0,<3` and unified `_SERVER_VERSION` with package metadata (`0.3.0`).
- Hardened `admin.list_backups` and `doctor().backup_count` to include `config/*.toml` snapshots.
- Updated `tests/test_repo_hygiene.py` to remove hardcoded personal tokens and scan for user paths, credentials, and optional `MEMDOCK_HYGIENE_EXTRA_PATTERNS`.

## [0.2.0] - 2026-12-21

### Added
- **V1.5 lightweight generalization & OSS readiness**:
  - Dual storage modes: `external` (default) and `in_repo` (`<workspace>/<memory_subdir>/`, default `.memdock`) with `private/{locks,backups,trash}` and `user/profile.md` always externalized under `<MEMORY_HOME>`.
  - Card-level `visibility` (`private` default / `shareable`) with anti-leak boundary notice in `mem_read`.
  - Built-in space presets (`general`, `work-projects`, `personal-life`, `investing`) and bundled scripts loaded via `importlib.resources` (`src/memdock/bundled/`).
  - Multi-client host adapters (`antigravity`, `codex`, `claude-code`, `cursor`, `claude-desktop`, `generic`) with managed `.git/info/exclude` entries.
  - Unified `memdock` CLI (`init`, `bind`, `curate`, `verify`, `doctor`, `trash`, `backups`, `unlock`, `unfreeze`, `import`, `serve`, `bench`) and read-only Markdown/Obsidian importer (`--from markdown|obsidian|legacy`).
  - Apache-2.0 `LICENSE`, cross-platform GitHub Actions CI (`ubuntu-latest`, `macos-latest`, `windows-latest` × Python `3.11`, `3.12`), and initial `README.md`.
