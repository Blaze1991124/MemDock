# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| `0.4.x` | Yes |
| `< 0.4.0` | No |

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues.

Use [GitHub Security Advisories](https://github.com/littleshell112/MemDock/security/advisories/new) to report issues privately. Include:

- A clear description of the vulnerability and potential impact
- Steps to reproduce or a minimal proof of concept
- Affected version (`memdock --version`) and OS/Python environment

You can expect an acknowledgment within 7 days and coordinated disclosure once a fix is ready.

## Security Model & Boundaries

MemDock is a local-first stdio MCP server built around explicit safety invariants:

- **Minimal MCP surface**: Exposes exactly 3 tools (`mem_index`, `mem_read`, `mem_write`). Operational commands (`overview`, `dream-audit`, `import`, `doctor`, `verify`, `trash`, `backups`, `unlock`, `unfreeze`) stay strictly offline in the human CLI.
- **Fail-closed pre-write secret scanning**: High-confidence credential patterns across 11 pure-stdlib rules are rejected with `SECRET_DETECTED` before any disk write or backup across business spaces, `people/`, and `user/digest/`, with zero matched secret echo (including inside code blocks and `<private>` tags).
- **Session capability & isolation boundaries**: `SessionCapabilities` enforces per-mode (`normal`, `hub`, `profile_curation`) space and entity permissions. In `normal` mode, `people/` access defaults to `none` and `related_cards` backlinks never leak unauthorized spaces. Cards default to `visibility: private`, and paragraph-level `<private>...</private>` blocks trigger anti-leak notices in `mem_read` and redaction in `mem_index` snippets.
- **Externalized global & runtime state**: `private/{locks,backups,trash}`, `people/`, and `user/{profile.md,digest/,catalog.md}` always live under `<MEMORY_HOME>` (default `~/.memdock`), even in `in_repo` mode.
- **Write safety**: Double-gate `read_only` checks in `config.toml`, optimistic `base_version` locking, pre-write snapshots (`private/backups/`), and recoverable soft-delete trash (`private/trash/`).
- **Workspace hygiene**: MemDock never modifies `.gitignore` or global client configs; repo-local ignore entries are managed solely inside `# >>> memdock managed >>>` in `.git/info/exclude`.

## Out of Scope / Non-Goals

- MemDock does not encrypt files at rest on your local filesystem; rely on OS disk encryption (FileVault, BitLocker, LUKS) for physical or multi-user protection.
- Pattern-based secret scanning targets high-confidence token formats and cannot catch arbitrary passwords or custom secret formats; avoid storing credentials in memory cards and reference environment variable names instead.
