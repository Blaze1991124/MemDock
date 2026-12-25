# MemDock V1.7 M2 (Multi-Source Import, People Import & Incremental Sync) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver MemDock V1.7 Milestone 2: multi-source read-only importers (`people-markdown`, `people-csv`, `notion`, `json`, `memory-file`), deterministic `--link-people` reference attachment, source-fingerprint idempotent incremental imports (`imported_from` / `imported_source_hash` + `--update-existing`), and Agent-assisted unstructured migration docs.

**Architecture:** Extract new multi-source parsers, people-import pipeline, `--link-people` resolver, and fingerprint-based incremental updater into a dedicated stdlib module `src/memdock/importers.py`, keeping `migrate.py`'s legacy `stage_legacy_memory()` contract 100% untouched and preserving full backward compatibility on `import_markdown_directory()`. Wire all new formats and strict CLI argument guards into `src/memdock/cli.py`.

**Tech Stack:** Python 3.11+ stdlib (`csv`, `json`, `hashlib`, `pathlib`, `re`, `os`, `datetime`), existing MemDock core (`people.py`, `cards.py`, `frontmatter.py`, `secret_scan.py`, `writer.py`, `migrate.py`), `pytest>=8.0` via `uv run --no-sync pytest`.

**Spec:** `docs/superpowers/specs/2026-12-25-v1-7-hub-people-dream-import-design.md` *(Section 5.5 & Section 6 Milestone M2)*

## Global Constraints

- **Strictly 3 MCP tools** unchanged; `memdock import` remains an offline CLI-only operation.
- **Zero new runtime dependencies**: `[project].dependencies` remains `["mcp>=2.4.0,<3"]` (pure stdlib `csv`, `json`, etc.).
- **Source strictly read-only**: never modify, rename, or delete anything under `--source`.
- **Fail-closed credential scanning**: all new importers run `scan_card_text` before writing, default-skipping matches with `[WARN]` and supporting `--allow-secrets` escape hatch with zero matched secret echo.
- **`people/` always external** under `<MEMORY_HOME>/people/`, locked via `private/locks/people.lock`; never write `people/` inside `in_repo`.
- **Provenance fields**: `imported_from` MUST use source-relative POSIX paths/keys (NEVER host absolute paths or usernames); both `imported_from` and `imported_source_hash` are already protected in `FORBIDDEN_SYSTEM_FIELDS`.
- **100% backward compatible**: `stage_legacy_memory()` (`--from legacy`) keeps its exact 10-key return dict and empty-target guard; all 208 existing tests pass untouched.
- All text files UTF-8 without BOM; never use `input()`.

## Review Focus

1. **Cross-layer `--update-existing` creating `DUPLICATE_ID`**: Re-importing an updated file originally imported into `L1` with `--target-layer L2 --update-existing` must update the existing card **in place** in `L1` (preserving its `id` and writing a pre-update backup to `private/backups/`), never creating a duplicate copy in `L2` *(pinned in Task 1)*.
2. **`--link-people` guessing on homonyms or matching inside code fences**: When two people share a name/alias, `[[Same Name]]` must be reported in `ambiguous_people_links` without attaching either ID; `[[Unique Name]]` inside fenced code blocks must be ignored *(pinned in Task 1)*.
3. **Windows GB18030 / UTF-8-SIG CSV decoding and lossless unknown columns**: `people-csv` must cleanly decode UTF-8-SIG and GB18030 Chinese CSVs, preserve unknown columns in the card body, and skip rows matching secrets unless `--allow-secrets` is set *(pinned in Task 3)*.
4. **`--from legacy` guard and `people-*` flag hygiene**: Passing `--link-people`/`--update-existing`/`--split-level` with `--from legacy`, or passing `--space-id`/`--target`/`--link-people` with `--from people-markdown|people-csv`, must fail cleanly with `INVALID_ARGUMENT` *(pinned in Task 4)*.
5. **Atomic rollback on mid-batch failure during `--update-existing`**: If a batch fails after modifying an existing card and creating a new card, all modified cards must be restored to their original bytes and newly created files removed *(pinned in Tasks 1 & 3)*.

## File Structure

- **Create**:
  - `src/memdock/importers.py` — `ImportSourceItem`, `compute_source_hash`, source collectors (`notion`, `json`, `memory-file`, `people-markdown`, `people-csv`), `--link-people` resolver, `import_business_items`, `import_people_source`.
  - `tests/test_v17_importers.py` — comprehensive unit & CLI tests covering incremental sync, `--link-people`, all 5 new formats, CSV encodings, secret scanning, rollback, and CLI flag guards.
- **Modify**:
  - `src/memdock/migrate.py` — integrate `imported_from` / `imported_source_hash`, incremental `skipped_unchanged` / `changed_sources` / `update_existing`, and `link_people` into `import_markdown_directory()` while keeping `stage_legacy_memory()` 100% untouched.
  - `src/memdock/cli.py` — extend `memdock import` with `--from {legacy,markdown,obsidian,notion,json,memory-file,people-markdown,people-csv}`, `--link-people`, `--update-existing`, `--split-level`, single-file `--source`, and strict format-specific flag validation.
  - Docs: `docs/MANUAL.md`, `docs/INSTALL_FOR_AGENTS.md`, `README.md`, `README.zh-CN.md`.

---

### Task 1: Incremental Source-Fingerprint Engine & `--link-people` (`importers.py` + `migrate.py`)

**Files:**
- Create: `src/memdock/importers.py`
- Modify: `src/memdock/migrate.py`
- Create: `tests/test_v17_importers.py`

**Interfaces:**
- Consumes: `cards.py` (`Card`, `load_card`, `scan_space_cards`, `MANAGED_DIR_TO_LAYER`, `L1_VALID_VALIDITY`, `VALID_VISIBILITIES`), `frontmatter.py` (`parse_document`, `update_frontmatter_lines`, `render_new_card`), `people.py` (`PeopleStore`, `PersonCard`), `secret_scan.py` (`scan_card_text`, `format_findings`), `writer.py` (`FileLock`, `_atomic_write_bytes`, `_write_bytes_fsync`, `_utc_timestamp`, `_safe_filename_token`).
- Produces:
  - `importers.py`:
    - `ImportSourceItem` frozen dataclass (`source_key: str`, `raw_text: str`, `suggested_rel: Path`, `title_fallback: str`, `extra_updates: dict[str, Any] = field(default_factory=dict)`)
    - `compute_source_hash(raw_text: str) -> str` (normalize `\r\n`/`\r` to `\n`, UTF-8 SHA-256 hex `[:16]`)
    - `build_people_lookup(memory_home: Path) -> dict[str, list[str]]` (maps normalized `name` and each `alias` -> deduplicated sorted list of `p_xxxx` IDs)
    - `resolve_people_links(body: str, lookup: dict[str, list[str]]) -> tuple[list[str], list[dict[str, Any]]]` (fence-aware scan of `[[target]]` ignoring `m_*`/`p_*` IDs; returns `(unique_person_ids, ambiguous_mentions)`)
    - `import_business_items(*, items: list[ImportSourceItem], target_space_root: Path, memory_home: Path, space_id: str, target_layer: str = "L1", dry_run: bool = False, allow_secrets: bool = False, link_people: bool = False, update_existing: bool = False, skipped_count: int = 0, skipped_hidden: int = 0, initial_warnings: list[str] | None = None) -> dict[str, Any]`
  - `migrate.py`:
    - `import_markdown_directory(..., link_people: bool = False, update_existing: bool = False)` delegating to `import_business_items` while preserving 100% of existing report keys (`space_id`, `target_layer`, `target_space_root`, `dry_run`, `imported_count`, `planned_files`/`imported_files`, `skipped_count`, `skipped_hidden`, `skipped_secrets`, `secret_findings`, `allowed_secret_files`, `warning_count`, `warnings`) and appending new additive keys (`updated_count`, `updated_files`, `skipped_unchanged`, `changed_sources`, `linked_people_count`, `ambiguous_people_links`).

- [ ] **Step 1: Write failing tests in `tests/test_v17_importers.py`** covering:
  - Re-running `import_markdown_directory` on unchanged source skips all files (`imported_count == 0`, `skipped_unchanged == N`).
  - Modifying one source file and re-running without `update_existing` skips overwrite and reports it in `changed_sources`.
  - Re-running with `update_existing=True` and `--target-layer L2` updates the existing `L1` card **in place** (zero `DUPLICATE_ID`, preserves original `id`, writes pre-update backup in `private/backups/`).
  - `--link-people` attaches unique `[[Name]]` / `[[Alias]]` to frontmatter `people`, ignores fenced code blocks, and records homonyms in `ambiguous_people_links` without guessing.
  - Mid-batch failure during `update_existing=True` rolls back both newly created files and modified existing cards cleanly.
- [ ] **Step 2: Run test to verify RED** (`uv run --no-sync pytest tests/test_v17_importers.py -v`)
- [ ] **Step 3: Implement `ImportSourceItem`, `compute_source_hash`, `build_people_lookup`, `resolve_people_links`, and `import_business_items` in `src/memdock/importers.py`, and wire `import_markdown_directory` in `src/memdock/migrate.py`**
- [ ] **Step 4: Run focused + regression tests** (`uv run --no-sync pytest tests/test_v17_importers.py tests/test_cli_and_import.py tests/test_migrate_and_benchmark.py -v` and `uv run --no-sync pytest -q`)
- [ ] **Step 5: Commit** (`git add -- src/memdock/importers.py src/memdock/migrate.py tests/test_v17_importers.py` and `git commit -m "feat(v1.7): add incremental source-fingerprint import and --link-people"`)

---

### Task 2: Business Multi-Source Adapters (`notion`, `json`, `memory-file`)

**Files:**
- Modify: `src/memdock/importers.py`
- Modify: `tests/test_v17_importers.py`

**Interfaces:**
- Consumes: `ImportSourceItem`, `import_business_items` from Task 1.
- Produces:
  - `importers.py`:
    - `import_notion_directory(*, source_dir: Path, target_space_root: Path, memory_home: Path, space_id: str, target_layer: str = "L1", dry_run: bool = False, allow_secrets: bool = False, link_people: bool = False, update_existing: bool = False) -> dict[str, Any]`
    - `import_json_source(*, source_path: Path, target_space_root: Path, memory_home: Path, space_id: str, target_layer: str = "L1", dry_run: bool = False, allow_secrets: bool = False, link_people: bool = False, update_existing: bool = False) -> dict[str, Any]`
    - `import_memory_file(*, source_path: Path, target_space_root: Path, memory_home: Path, space_id: str, target_layer: str = "L1", split_level: int | None = None, dry_run: bool = False, allow_secrets: bool = False, link_people: bool = False, update_existing: bool = False) -> dict[str, Any]`

- [ ] **Step 1: Append failing tests to `tests/test_v17_importers.py`** covering:
  - `notion`: strips 32-hex ID suffix from filenames, titles, and relative `.md` links (e.g. `Project Spec 4a8f1234567890abcdef1234567890ab.md` -> title `Project Spec`), supports incremental re-import & `--link-people`.
  - `json`: supports JSON array, `{"memories": [...]}` / `{"items": [...]}` object, `.jsonl` line-delimited records, and directory of JSON files; derives title from `title`/`summary` or first body sentence; handles `tags`/`date`; skips secret-bearing entries unless `allow_secrets=True`.
  - `memory-file`: splits single `MEMORY.md` / `CLAUDE.md` by auto-detected first heading level or explicit `split_level=1|2` (`source_key = f"{name}#sec-{i}"`), ignores headings inside fenced code blocks, supports incremental re-import & `--update-existing`.
- [ ] **Step 2: Run test to verify RED**
- [ ] **Step 3: Implement `import_notion_directory`, `import_json_source`, and `import_memory_file` in `src/memdock/importers.py`**
- [ ] **Step 4: Run focused + full suite** (`uv run --no-sync pytest tests/test_v17_importers.py -v` and `uv run --no-sync pytest -q`)
- [ ] **Step 5: Commit** (`git add -- src/memdock/importers.py tests/test_v17_importers.py` and `git commit -m "feat(v1.7): add notion, json/jsonl, and memory-file importers"`)

---

### Task 3: People Multi-Source Importers (`people-markdown` & `people-csv`)

**Files:**
- Modify: `src/memdock/importers.py`
- Modify: `tests/test_v17_importers.py`

**Interfaces:**
- Consumes: `PeopleStore`, `load_person_card`, `VALID_PERSON_STATUSES`, `PERSON_ID_RE` (`people.py`), `compute_source_hash` (`importers.py`), `scan_card_text` (`secret_scan.py`), `FileLock`, `_atomic_write_bytes`, `_write_bytes_fsync` (`writer.py`).
- Produces:
  - `importers.py`:
    - `import_people_source(*, fmt: str, source_path: Path, memory_home: Path, dry_run: bool = False, allow_secrets: bool = False, update_existing: bool = False) -> dict[str, Any]` (`fmt in {"people-markdown", "people-csv"}`, accepts single file or directory for `people-markdown`, single `.csv` file for `people-csv`).

**Exact Spec Requirements (§5.5.1, §5.5.3):**
- Writes exclusively to `<MEMORY_HOME>/people/p_<8hex>.md` under `<MEMORY_HOME>/private/locks/people.lock`.
- `people-markdown`: skips template files (filename containing `template`/`模板` or `status: 模板`) and pure routing index tables (`index`/`索引` filenames); extracts `name` (from frontmatter `name`/`title`, first `#` heading, or filename stem), parses common EN/ZH bullet metadata lines (`org`/`所属组织`, `role`/`职务`/`角色`, `aliases`/`别名`/`称呼`, `disambiguation`/`消歧`, `relationship`/`关系`, `identity_verified_as_of`/`核验日期`), preserves full original body losslessly, defaults `status: unverified`, `visibility: private`.
- `people-csv`: decodes via `utf-8-sig` -> `utf-8` -> `gb18030` fallback; maps standard EN/ZH column aliases (`name/姓名`, `aliases/别名/称呼`, `disambiguation/消歧`, `org/组织/公司`, `role/职务/角色`, `relationship/关系`, `tags/标签`, `status/状态`, `identity_verified_as_of/核验日期`, `last_contact_at/最近联系`, `notes/备注`); appends all unknown non-empty columns into body as lossless `- **<col>**: <val>` lines; uses `source_key = f"{csv_name}#row-{row_num}"`.
- Deduplication & incremental sync:
  - Matches existing `imported_from` first: same `imported_source_hash` -> `skipped_unchanged`; changed hash -> `changed_sources` (or in-place update preserving `p_xxxx` + pre-update backup in `private/backups/` when `update_existing=True`).
  - For new entries not matched by `imported_from`: checks existing `people/` `(norm(name), norm(org))` -> duplicate skipped (`skipped_duplicates`); same `norm(name)` with different `org` -> imports with auto-annotated `disambiguation` hint and records in `potential_duplicates`.
  - Runs `scan_card_text` before writing (`skipped_secrets` / `--allow-secrets`), verifies via `load_person_card`, and atomically rolls back all created/modified files on error.

- [ ] **Step 1: Append failing tests to `tests/test_v17_importers.py`** covering:
  - `people-markdown` directory & single file: skips `__模板.md` and index file, parses ZH/EN fields, preserves body, handles `(name, org)` duplicate skip and same-name different-org `potential_duplicates`.
  - `people-csv`: UTF-8-SIG and GB18030 Chinese CSVs, unknown columns preserved in body, secret-bearing row skipped by default & allowed with `allow_secrets=True`.
  - Incremental re-import (`skipped_unchanged`, `changed_sources`, `update_existing=True` preserving original `p_xxxx` + backup in `private/backups/` + rollback on failure).
- [ ] **Step 2: Run test to verify RED**
- [ ] **Step 3: Implement `import_people_source` and its Markdown/CSV collectors in `src/memdock/importers.py`**
- [ ] **Step 4: Run focused + full suite** (`uv run --no-sync pytest tests/test_v17_importers.py tests/test_v17_people_and_digest.py -v` and `uv run --no-sync pytest -q`)
- [ ] **Step 5: Commit** (`git add -- src/memdock/importers.py tests/test_v17_importers.py` and `git commit -m "feat(v1.7): add people-markdown and people-csv importers with dedup and incremental sync"`)

---

### Task 4: Unified `memdock import` CLI Wiring & Strict Format Guards

**Files:**
- Modify: `src/memdock/cli.py`
- Modify: `tests/test_v17_importers.py`

**Interfaces:**
- Consumes: `importers.py` (`import_notion_directory`, `import_json_source`, `import_memory_file`, `import_people_source`), `migrate.py` (`import_markdown_directory`, `stage_legacy_memory`).
- Produces:
  - `cli.py`: updated `memdock import` parser supporting:
    - `--from {legacy,markdown,obsidian,notion,json,memory-file,people-markdown,people-csv}`
    - `--link-people` (boolean flag)
    - `--update-existing` (boolean flag)
    - `--split-level {1,2}` (optional int, only valid for `memory-file`)
  - Strict argument validation:
    - `--from legacy`: reject `--link-people`, `--update-existing`, `--split-level` with `INVALID_ARGUMENT`.
    - `--from people-markdown | people-csv`: reject `--space-id`, `--target`, `--link-people`, `--split-level` with `INVALID_ARGUMENT`; allow single-file or directory `--source`.
    - `--split-level` on any format other than `memory-file` -> `INVALID_ARGUMENT`.
    - Non-legacy business formats (`markdown`, `obsidian`, `notion`, `json`, `memory-file`): require `--space-id` (or `--target`), wire `--link-people` & `--update-existing`, and print concise summary including `updated`, `skipped_unchanged`, `changed_sources`, `linked_people`, `ambiguous_people_links`.

- [ ] **Step 1: Append failing CLI tests to `tests/test_v17_importers.py`** covering:
  - End-to-end `cli.main(["import", ...])` for `people-csv`, `people-markdown`, `notion`, `json`, `memory-file`, and `obsidian --link-people --update-existing` (`--json` & text output).
  - Strict rejections: `legacy --link-people`, `legacy --update-existing`, `people-csv --space-id work`, `people-markdown --link-people`, `markdown --split-level 2`.
- [ ] **Step 2: Run test to verify RED**
- [ ] **Step 3: Update `_build_import_parser` and `_cmd_import` in `src/memdock/cli.py`**
- [ ] **Step 4: Run focused + regression suite** (`uv run --no-sync pytest tests/test_v17_importers.py tests/test_cli_and_import.py tests/test_migrate_and_benchmark.py -v` and `uv run --no-sync pytest -q`)
- [ ] **Step 5: Commit** (`git add -- src/memdock/cli.py tests/test_v17_importers.py` and `git commit -m "feat(v1.7): wire multi-source, people, and incremental import flags into memdock CLI"`)

---

### Task 5: Docs Sync, Agent Migration Guide & Full Verification

**Files:**
- Modify: `docs/MANUAL.md`
- Modify: `docs/INSTALL_FOR_AGENTS.md`
- Modify: `README.md`
- Modify: `README.zh-CN.md`

**Interfaces:**
- Consumes: Finalized M2 CLI flags & formats from Tasks 1–4.
- Produces: Synchronized bilingual docs + Agent-assisted unstructured history migration guide passing all repo hygiene checks.

- [ ] **Step 1: Update `docs/MANUAL.md`, `docs/INSTALL_FOR_AGENTS.md`, `README.md`, and `README.zh-CN.md`**
  - Document `--from people-markdown | people-csv | notion | json | memory-file`, `--link-people`, `--update-existing`, `--split-level`, and source-fingerprint idempotent sync.
  - Add a concise **Agent-Assisted Unstructured Migration Guide** in `docs/MANUAL.md` and `docs/INSTALL_FOR_AGENTS.md` (how host Agents distill raw chat exports or messy docs via approval-gated `mem_write` without adding LLM APIs to MemDock).
  - Maintain absolute GitHub/raw URLs in READMEs, English-only `README.md`, zero personal paths/names/secrets, and UTF-8 without BOM.
- [ ] **Step 2: Run full test suite and hygiene/sync gates**
  - `uv run --no-sync pytest -v`
  - `uv run --no-sync pytest tests/test_repo_hygiene.py tests/test_bundled_sync.py tests/test_hooks_and_templates.py -v`
- [ ] **Step 3: Commit** (`git add -- README.md README.zh-CN.md docs/MANUAL.md docs/INSTALL_FOR_AGENTS.md` and `git commit -m "docs(v1.7): document multi-source/people importers and agent migration guide"`)
