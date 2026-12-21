# MemDock V1.5 — ToC Personal Knowledge Base Generalization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Generalize MemDock V1.3 into an open-source, Local-First ToC Personal Context Overlay supporting both `external` (zero-pollution team Git repo) and `in_repo` (personal private repo synced) memory modes, private-judgment anti-leak guardrails, Space Presets, multi-client adapters (first-class `antigravity` & `codex` plus `claude-desktop`/`claude-code`/`cursor`/`generic`), a unified `memdock` CLI with generic Markdown/Obsidian import, and full open-source release hygiene.

**Architecture:** Extend `HubConfig` with `resolve_space_root(space_id)` so all 6 core call sites (`cards`, `index`, `writer`, `profile`, `server`, `admin`) transparently serve both `external` (`<memory_home>/spaces/<space_id>`) and `in_repo` (`<workspace>/<memory_subdir>`) spaces while anchoring `private/{locks,backups,trash}` and `user/profile.md` externally in `memory_home`. Decouple business schemas into `presets.py`, bundle standalone hook/guard scripts under `src/memdock/bundled/`, isolate client generation + `.git/info/exclude` management in `adapters.py`, and unify all commands under `memdock` (`cli.py`) while keeping 100% backward compatibility with V1.3 `config.toml` and `memdock-*` entrypoints.

**Tech Stack:** Python >= 3.11 (stdlib `tomllib`, `pathlib`, `argparse`, `json`, `os`, `shutil`, `hashlib`), `mcp>=1.6.0`, `hatchling`, `uv`, `pytest>=8.0`.

**Spec:** `docs/superpowers/specs/2026-12-21-memdock-v1-5-toc-generalization-design.md`

---

## Global Constraints

- **Python & Packaging:** Python `>=3.11`; zero new runtime dependencies beyond `mcp>=1.6.0`; UTF-8 without BOM for all file reads/writes; `pathlib` everywhere.
- **Backward Compatibility:** 100% compatible with V1.3 `config.toml` (missing `storage_mode` -> `"external"`, missing `preset` -> `"general"`, missing `client` -> `"antigravity"`), all 89 existing pytest cases, `mem_index` 8-key `IndexEntry` contract, and all existing `memdock-*` script entrypoints.
- **External Runtime State:** `private/{locks,backups,trash}` and `user/profile.md` MUST ALWAYS live inside `memory_home`, never inside an `in_repo` workspace directory.
- **No Unwanted Machine Side Effects:** Do NOT modify `C:\Users\15680\Documents\BlazeBrain` or `C:\Users\15680\Documents\MemoryHome`.
- **Open-Source Hygiene:** Zero personal usernames/paths (e.g. `15680`) or private project names in `src/`, `templates/`, `README.md`, `tests/`, or CI files; `LICENSE` is `Apache-2.0`.
- **Test Runner Note:** On Windows while Antigravity holds the old `memdock-server.exe`, run tests via `uv run --no-sync pytest -v`. Every CLI module must provide `main()`, `argparse`, and `[INFO]`/`[WARN]`/`[ERROR]` stderr logs.

## Review Focus

The five input classes or failure modes implied by the spec that are most likely to bite real users (each has a dedicated test pinned to its owning task below):

1. **Git Worktree `.git` Pointer File (Task 3):** When a workspace is a Git worktree, `<workspace>/.git` is a file containing `gitdir: <path>` (not a directory); `ensure_git_exclude` must resolve `gitdir` (and `commondir` if present) and write `info/exclude` there without crashing or modifying `.gitignore`.
2. **Existing `.codex/config.toml` / `.mcp.json` / `.cursor/mcp.json` Merge Preservation (Task 3):** When a user already has other MCP servers configured in `.codex/config.toml` or `.mcp.json`, running `memdock init --client codex|claude-code|cursor` must preserve existing entries and only upsert MemDock's `[mcp_servers.<server_name>]` / `mcpServers.<server_name>` idempotently.
3. **`in_repo` Hidden Root vs. Hidden Child Containment (Task 1):** A space whose `memory_subdir = ".memdock"` has a dot-prefixed root, which MUST be allowed, while `<workspace>/.memdock/.git/config` or `<workspace>/.memdock/private/secret.md` MUST still be rejected with opaque `NOT_FOUND`.
4. **Importing Conflicting Frontmatter into an Initialized Space (Task 4):** Running `memdock import --from obsidian` into a space already created by `memdock init` (which already contains empty `L0/`/`L1/` dirs or existing cards) where source notes have `layer: L0`, invalid `validity: draft`, or duplicate `id` must succeed under `FileLock`, deduplicate filenames, preserve originals in `imported_layer`/`imported_validity`/`imported_id`, and never overwrite existing cards or mutate source files.
5. **Non-`external` `in_repo` + `profile_curation` & `memdock-admin` Cross-Space Restore (Task 1):** An `in_repo` space must still participate in `profile_curation` (reading `profile_hint` into external `memory_home/user/profile.md`) and `memdock-admin trash/backups restore` must restore files back to `<workspace>/<memory_subdir>/...` rather than `<memory_home>/spaces/...`.

---

## File Structure Map

- **Task 1 (Dual Storage Mode Kernel):**
  - Modify: `src/memdock/config.py`, `src/memdock/security.py`, `src/memdock/cards.py`, `src/memdock/index.py`, `src/memdock/writer.py`, `src/memdock/profile.py`, `src/memdock/server.py`, `src/memdock/admin.py`
  - Create: `tests/test_storage_modes.py`
- **Task 2 (Visibility Anti-Leak, Space Presets & Bundled Scripts):**
  - Create: `src/memdock/presets.py`, `src/memdock/bundled/__init__.py`, `src/memdock/bundled/mem_write_gate.py`, `src/memdock/bundled/work_l0_guard.py`
  - Modify: `src/memdock/cards.py`, `src/memdock/writer.py`, `src/memdock/server.py`
  - Create: `tests/test_visibility_and_presets.py`
- **Task 3 (Multi-Client Host Adapters, `.git/info/exclude` & `bind.py`):**
  - Create: `src/memdock/adapters.py`
  - Modify: `src/memdock/bind.py`
  - Create: `tests/test_adapters.py`
- **Task 4 (Unified `memdock` CLI & Generic Markdown/Obsidian Importer):**
  - Create: `src/memdock/cli.py`
  - Modify: `src/memdock/migrate.py`, `pyproject.toml`
  - Create: `tests/test_cli_and_import.py`
- **Task 5 (Open-Source Readiness, CI & Docs):**
  - Create: `README.md`, `LICENSE`, `.github/workflows/ci.yml`
  - Modify: `docs/MANUAL.md`, `docs/ACCEPTANCE_REPORT.md`
  - Create: `tests/test_repo_hygiene.py`

---

### Task 1: Dual Storage Mode Kernel (`external` / `in_repo`)

**Files:**
- Modify: `src/memdock/config.py`
- Modify: `src/memdock/security.py`
- Modify: `src/memdock/cards.py`
- Modify: `src/memdock/index.py`
- Modify: `src/memdock/writer.py`
- Modify: `src/memdock/profile.py`
- Modify: `src/memdock/server.py`
- Modify: `src/memdock/admin.py`
- Test: `tests/test_storage_modes.py`

**Interfaces:**
- Produces in `src/memdock/config.py`:
  - `DEFAULT_MEMORY_HOME: Path = Path.home() / ".memdock"`
  - `VALID_STORAGE_MODES: frozenset[str] = frozenset({"external", "in_repo"})`
  - `VALID_CLIENTS: frozenset[str] = frozenset({"antigravity", "codex", "claude-desktop", "claude-code", "cursor", "generic"})`
  - `resolve_memory_home(cli_value: Path | str | None = None) -> Path` (priority: `cli_value` > `MEMDOCK_HOME` > `MEMORY_HOME` > `DEFAULT_MEMORY_HOME`)
  - `SpaceBinding` gains optional fields: `storage_mode: str = "external"`, `memory_subdir: str | None = None`, `preset: str = "general"`, `client: str = "antigravity"`
  - `HubConfig.resolve_space_root(self, space_id: str) -> Path`
- Produces in `src/memdock/cards.py`:
  - `scan_space_cards(memory_home: Path, space_id: str, *, space_root: Path | None = None) -> list[Card]`
- Produces in `src/memdock/index.py`:
  - `ScanIndexBackend(memory_home: Path, *, config: HubConfig | None = None)` (uses `config.resolve_space_root(space_id)` when `config` is provided, falls back to `memory_home / "spaces" / space_id` for legacy callers)
- Produces in `src/memdock/admin.py`:
  - `trash_list`, `trash_restore`, `backups_list`, `backups_restore`, `doctor` resolve target space roots via `config.resolve_space_root(space_id)` when `config` is loaded.

- [ ] **Step 1: Write failing tests in `tests/test_storage_modes.py`**

Cover:
1. `test_resolve_memory_home_priority(monkeypatch, tmp_path)` — asserts CLI arg > `MEMDOCK_HOME` > `MEMORY_HOME` > `Path.home() / ".memdock"`.
2. `test_v13_config_backward_compat(tmp_path)` — V1.3 `config.toml` without `storage_mode`/`memory_subdir`/`preset`/`client` loads cleanly with defaults `("external", None, "general", "antigravity")` and `resolve_space_root(sid) == canonical_path(memory_home / "spaces" / sid)`.
3. `test_in_repo_space_root_and_external_runtime_state(tmp_path)` — binds workspace with `storage_mode = "in_repo"`, `memory_subdir = ".memdock"`, `read_only = false`; creates/updates/deletes a card via `MemoryWriter`; asserts card lives in `<workspace>/.memdock/L1/...`, while `private/locks/`, `private/backups/`, `private/trash/` exist ONLY under `memory_home/private/` and NOT under `<workspace>/.memdock/`.
4. `test_in_repo_dot_root_allows_cards_blocks_hidden_children(tmp_path)` — `assert_within_root(workspace / ".memdock/L1/a.md", workspace / ".memdock")` succeeds; `assert_within_root(workspace / ".memdock/.git/config", workspace / ".memdock")` and `assert_within_root(workspace / ".memdock/private/x.md", workspace / ".memdock")` both raise `MemDockError(ErrorCode.NOT_FOUND)` (Review Focus #3).
5. `test_in_repo_rejects_escape_workspace_root_git_and_overlap(tmp_path)` — `load_config` rejects `memory_subdir = "."`, `"../outside"`, `".git/mem"`, two spaces whose `space_root` overlap or are ancestor/descendant, two workspaces sharing an `in_repo` `space_id`, and `space_root` overlapping `memory_home/private` or `memory_home/user` with `SPACE_UNBOUND` or `INVALID_ARGUMENT`.
6. `test_in_repo_profile_curation_and_admin_restore(tmp_path)` — `ProfileStore` scans `profile_hint` from an `in_repo` space and writes `memory_home/user/profile.md`; deleting a card via `MemoryWriter` and calling `admin.trash_restore` restores the card back into `<workspace>/.memdock/L1/...` (Review Focus #5).
7. `test_shared_external_space_allows_different_clients(tmp_path)` — two workspaces bound to the same `external` `space_id` with `client = "antigravity"` and `client = "codex"` load without conflict (proves `client` is excluded from `_space_settings_signature`).

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_storage_modes.py -v`
Expected: FAIL (`ImportError` / `AttributeError` for `resolve_memory_home`, `resolve_space_root`, etc.).

- [ ] **Step 3: Implement `DEFAULT_MEMORY_HOME`, `resolve_memory_home`, extended `SpaceBinding`, and `HubConfig.resolve_space_root` in `src/memdock/config.py`**

Key implementation details:
- Add `DEFAULT_MEMORY_HOME = Path.home() / ".memdock"`, `VALID_STORAGE_MODES`, `VALID_CLIENTS`, and `resolve_memory_home(cli_value: Path | str | None = None) -> Path`.
- Update `_parse_binding` to parse optional `storage_mode` (default `"external"`), `memory_subdir` (default `".memdock"` when `in_repo`, `None` when `external`; reject if provided for `external` or if empty/absolute/contains `..`/starts with `.git` or equals `.`), `preset` (default `"general"`), `client` (default `"antigravity"`).
- Update `_space_settings_signature` to include `(read_only, allowed_extra_fields, guard_command, guard_timeout_seconds, storage_mode, memory_subdir, preset)` and explicitly EXCLUDE `client`.
- In `load_config`, compute `resolved_space_root` for every binding:
  - For `in_repo`: resolve `binding.workspace / binding.memory_subdir`, verify strict containment inside `binding.workspace` (`target_key != ws_key`, `commonpath == ws_key`, no `.git` segment, no `..`), reject sharing an `in_repo` `space_id` across two different workspaces, and reject overlap with `home / "private"` or `home / "user"`.
  - Across ALL distinct `space_id`s: verify no two `space_root`s are equal or ancestor/descendant of one another (raise `SPACE_UNBOUND`).
- Add `HubConfig.resolve_space_root(self, space_id: str) -> Path` returning the validated canonical `Path`.

- [ ] **Step 4: Wire `space_root` resolution across `security.py`, `cards.py`, `index.py`, `writer.py`, `profile.py`, `server.py`, and `admin.py`**

- `security.py`: Confirm `assert_within_root(target, allowed_root)` only checks parts *relative* to `allowed_root` (so a dot-prefixed `allowed_root` like `<ws>/.memdock` passes while `<ws>/.memdock/.git/...` fails). Verify `raw_target.parts[len(root_parts):]` handles dot-prefixed `allowed_root` cleanly on both POSIX and Windows.
- `cards.py`: Add optional `space_root: Path | None = None` to `scan_space_cards(memory_home, space_id, *, space_root=None)`. When `space_root` is passed, validate `space_root.is_dir()` and use `canonical_path(space_root)` directly instead of forcing `assert_within_root(space_root, memory_home)`.
- `index.py`: Accept optional `config: HubConfig | None = None` in `ScanIndexBackend.__init__`; add helper `_resolve_space_root(self, space_id: str) -> Path` using `self._config.resolve_space_root(space_id)` when available else `self._memory_home / "spaces" / space_id`.
- `writer.py`: Replace `self._memory_home / "spaces" / space_id` with `self._config.resolve_space_root(space_id)` (and pass `space_root=space_root` to `scan_space_cards`). Keep all `private/locks`, `private/backups`, `private/trash` anchored at `self._memory_home`.
- `profile.py`: Replace `self._memory_home / "spaces" / space_id` with `self._config.resolve_space_root(space_id)` when scanning `profile_hint` across allowed spaces; keep `user/profile.md` anchored at `self._memory_home`.
- `server.py`: Pass `config=config` into `ScanIndexBackend(config.memory_home, config=config)`; replace direct `scan_space_cards(config.memory_home, space_id)` calls with `space_root=config.resolve_space_root(space_id)`; allow `--memory-home` CLI flag to default via `resolve_memory_home(args.memory_home)`.
- `admin.py`: Update `trash_restore` and `backups_restore` to load `config.toml` and resolve `space_root` via `config.resolve_space_root(space_id)` (falling back to `memory_home / "spaces" / space_id` only if `config.toml` is absent). Allow `--memory-home` to default via `resolve_memory_home`.

- [ ] **Step 5: Run full test suite to verify Task 1 passes with zero regressions**

Run: `uv run --no-sync pytest -v`
Expected: All existing 89 tests + all new `tests/test_storage_modes.py` tests PASS.

---

### Task 2: Private-Judgment Anti-Leak Guardrail (`visibility`), Space Presets & Bundled Scripts

**Files:**
- Create: `src/memdock/presets.py`
- Create: `src/memdock/bundled/__init__.py`
- Create: `src/memdock/bundled/mem_write_gate.py`
- Create: `src/memdock/bundled/work_l0_guard.py`
- Modify: `src/memdock/cards.py`
- Modify: `src/memdock/writer.py`
- Modify: `src/memdock/server.py`
- Test: `tests/test_visibility_and_presets.py`

**Interfaces:**
- Produces in `src/memdock/cards.py`:
  - `VALID_VISIBILITIES: frozenset[str] = frozenset({"private", "shareable"})`
  - `Card.visibility: str = "private"`
- Produces in `src/memdock/presets.py`:
  - `@dataclass(frozen=True) class SpacePreset(name: str, description: str, allowed_extra_fields: tuple[str, ...], default_l0_guard: bool, guidance_en: str, guidance_zh: str)`
  - `PRESETS: dict[str, SpacePreset]` (`general`, `work-projects`, `personal-life`, `investing`)
  - `get_preset(name: str) -> SpacePreset` (raises `MemDockError(ErrorCode.INVALID_ARGUMENT, ...)` on unknown name)
  - `list_presets() -> tuple[SpacePreset, ...]`
- Produces in `src/memdock/bundled/__init__.py`:
  - `read_bundled_script(filename: str) -> str` (uses `importlib.resources.files("memdock.bundled")` so it works under editable, wheel, `pipx`, and `uvx` installs)
  - `bundled_script_path(filename: str) -> Path` (for `work_l0_guard.py` when invoked locally, or copying to target directory)

- [ ] **Step 1: Write failing tests in `tests/test_visibility_and_presets.py`**

Cover:
1. `test_card_visibility_defaults_to_private_and_reads_shareable(tmp_path)` — card without `visibility` loads with `card.visibility == "private"`; card with `visibility: shareable` loads as `"shareable"`.
2. `test_writer_validates_visibility_and_persists(tmp_path)` — `mem_write` `create`/`update` accepts `visibility: "private"` and `"shareable"`, rejects `"public"` with `INVALID_ARGUMENT`.
3. `test_mem_read_returns_visibility_and_anti_leak_notice(tmp_path)` — `mem_read` payload includes `"visibility": "private"` and `DATA_BOUNDARY_NOTICE` mentioning private memory must not be copied into team docs/commits/deliverables without explicit user approval; `mem_index` entries still have exact 8 keys (no schema breakage); `profile_curation` still surfaces `profile_hint` from a `private` card.
4. `test_presets_catalog_and_unknown_error()` — verifies all 4 presets (`general`, `work-projects`, `personal-life`, `investing`), verifies `work-projects` has the exact 13 `allowed_extra_fields` and `default_l0_guard is False`, and `get_preset("unknown")` raises `INVALID_ARGUMENT`.
5. `test_bundled_scripts_readable_via_importlib_resources()` — `read_bundled_script("mem_write_gate.py")` and `read_bundled_script("work_l0_guard.py")` return valid Python source containing expected entry functions.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_visibility_and_presets.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'memdock.presets'`).

- [ ] **Step 3: Implement `visibility` in `cards.py`, `writer.py`, and `server.py`**

- `cards.py`: Add `VALID_VISIBILITIES = frozenset({"private", "shareable"})` and `visibility: str = "private"` on `Card`; in `load_card`, parse `fm.get("visibility")`, normalize lower-case if in `VALID_VISIBILITIES`, else default `"private"`.
- `writer.py`: Add `"visibility"` to `CORE_WRITABLE_FIELDS`; validate that if `"visibility"` is present in `changes`, its value is in `VALID_VISIBILITIES` (else raise `INVALID_ARGUMENT`).
- `server.py`: Add `"visibility": card.visibility` to `mem_read` response dict; upgrade `DATA_BOUNDARY_NOTICE` to explicitly include the anti-leak boundary rule for `visibility == "private"` (never write private memories or personal judgments into team docs, code comments, Git commit messages, or external deliverables without explicit user approval). Keep `mem_index` 8-key payload untouched.

- [ ] **Step 4: Create `src/memdock/presets.py` and `src/memdock/bundled/`**

- `src/memdock/presets.py`: Define the 4 immutable `SpacePreset` objects matching Spec §4.3 verbatim (`general`, `work-projects`, `personal-life`, `investing`) and `get_preset` / `list_presets`.
- `src/memdock/bundled/`: Copy `templates/workspace-plugin/hooks/mem_write_gate.py` -> `src/memdock/bundled/mem_write_gate.py` and `templates/guards/work_l0_guard.py` -> `src/memdock/bundled/work_l0_guard.py`; add `src/memdock/bundled/__init__.py` exposing `read_bundled_script(filename: str) -> str`.

- [ ] **Step 5: Run full test suite to verify Task 2 passes**

Run: `uv run --no-sync pytest -v`
Expected: All existing + new tests PASS.

---

### Task 3: Multi-Client Host Adapters (`antigravity`, `codex`, `claude-desktop`, `claude-code`, `cursor`, `generic`), `.git/info/exclude` & `bind.py`

**Files:**
- Create: `src/memdock/adapters.py`
- Modify: `src/memdock/bind.py`
- Test: `tests/test_adapters.py`

**Interfaces:**
- Consumes:
  - `memdock.config`: `HubConfig`, `SpaceBinding`, `VALID_CLIENTS`, `VALID_STORAGE_MODES`, `canonical_key`, `canonical_path`, `load_config`, `resolve_memory_home`
  - `memdock.presets`: `SpacePreset`, `get_preset`
  - `memdock.bundled`: `read_bundled_script`
- Produces in `src/memdock/adapters.py`:
  - `resolve_python_executable(repo_root: Path | None = None) -> Path` (cross-platform: checks `.venv/Scripts/python.exe` on Windows, `.venv/bin/python` on POSIX, falls back to `Path(sys.executable)`)
  - `ensure_git_exclude(workspace: Path, patterns: list[str]) -> bool` (handles both `.git/` dir and Git worktree `.git` pointer file; idempotent `# >>> memdock managed >>>` block; never touches `.gitignore`)
  - `@dataclass(frozen=True) class AdapterResult(client: str, server_name: str, files_written: tuple[Path, ...], git_exclude_updated: bool, snippet: str | None, notes: tuple[str, ...])`
  - `apply_client_adapter(*, client: str, workspace: Path, memory_home: Path, space_id: str, server_name: str, write_policy: str, read_only: bool, storage_mode: str, memory_subdir: str | None, preset: SpacePreset, git_exclude: bool, python_exe: Path | None = None, output_path: Path | None = None) -> AdapterResult`
  - `verify_client_alignment(*, binding: SpaceBinding, memory_home: Path, server_name: str) -> list[str]` (returns list of issue strings; empty list means aligned)
- Produces in `src/memdock/bind.py`:
  - `bind_workspace(...)` extended with optional parameters `storage_mode: str = "external"`, `memory_subdir: str | None = None`, `preset: str = "general"`, `client: str = "antigravity"`, `git_exclude: bool | None = None`, `with_l0_guard: bool = False`, `output_path: Path | None = None` (all existing positional/keyword callers stay 100% compatible!)
  - `verify_bindings(memory_home: Path, repo_root: Path | None = None) -> dict[str, Any]` delegates per-client checks to `verify_client_alignment`.

- [ ] **Step 1: Write failing tests in `tests/test_adapters.py`**

Cover:
1. `test_ensure_git_exclude_standard_repo_and_idempotency(tmp_path)` — creates `.git/info/exclude`, runs `ensure_git_exclude` twice, asserts single managed block, `.gitignore` untouched, returns `True`.
2. `test_ensure_git_exclude_git_worktree_pointer(tmp_path)` — creates a `.git` *file* pointing to `gitdir: ../real_git/worktrees/wt1` with `commondir` pointing to `../..`, asserts `ensure_git_exclude` writes `info/exclude` inside the real common git dir without crashing (Review Focus #1).
3. `test_codex_adapter_writes_and_merges_config_toml_and_verifies(tmp_path)` — pre-populates `.codex/config.toml` with an existing `[mcp_servers.other]`, runs `bind_workspace(..., client="codex", storage_mode="external", read_only=False)`, verifies:
   - `[mcp_servers.other]` is preserved intact;
   - `[mcp_servers.<server_name>]` exists with `command`, `args` containing `-m memdock.server`, `--memory-home`, `--workspace`, `--write-policy`, and `env = { PYTHONUTF8 = "1" }`;
   - `.codex/memdock-rules.md` exists and includes private-judgment anti-leak guidance;
   - `.git/info/exclude` ignores `.codex/config.toml` and `.codex/memdock-rules.md`;
   - `verify_bindings(memory_home)` reports `aligned: True`. (Review Focus #2)
4. `test_antigravity_adapter_copies_self_contained_hook_and_verifies(tmp_path)` — runs `bind_workspace(..., client="antigravity")`, asserts `hooks/mem_write_gate.py` is copied directly inside `.agents/plugins/memory-hub-<slug>/hooks/` (no external repo path hardcoded in `hooks.json`), and `verify_bindings` returns `aligned: True`.
5. `test_claude_code_cursor_claude_desktop_and_generic_adapters(tmp_path)` — verifies:
   - `claude-code` merges `.mcp.json` preserving existing servers + writes `.memdock-rules.md` + `verify_bindings` passes;
   - `cursor` merges `.cursor/mcp.json` + writes `.cursor/rules/memdock.mdc` + `verify_bindings` passes;
   - `claude-desktop` and `generic` write ZERO workspace files, return valid JSON snippet, and `verify_bindings` still returns `aligned: True`!
6. `test_in_repo_git_exclude_never_ignores_memory_subdir(tmp_path)` — binds an `in_repo` workspace (`memory_subdir=".memdock"`) with `client="codex"` inside a Git repo; verifies `.git/info/exclude` excludes `.codex/config.toml` but does NOT exclude `.memdock/`.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_adapters.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'memdock.adapters'`).

- [ ] **Step 3: Implement `src/memdock/adapters.py`**

Key implementation details:
- `resolve_python_executable`: cross-platform detection of `.venv/Scripts/python.exe` (Windows) / `.venv/bin/python` (macOS/Linux) else `Path(sys.executable)`.
- `ensure_git_exclude`: resolve `.git` dir or parse `gitdir:` file (+ `commondir` if present); read/create `<git_common_dir>/info/exclude` in UTF-8; replace or append `# >>> memdock managed >>> ... # <<< memdock managed <<<` block idempotently; never touch `.gitignore`.
- `codex` adapter: upsert `[mcp_servers.<server_name>]` cleanly in `<workspace>/.codex/config.toml` (using section-aware replacement or append while validating final output with `tomllib.loads`!), write `<workspace>/.codex/memdock-rules.md`, exclude both in `.git/info/exclude`, and include a clear note in `AdapterResult.notes` on non-Antigravity native MCP confirmation + backup/trash protection and optional `AGENTS.md` pointer.
- `antigravity` adapter: write self-contained `.agents/plugins/memory-hub-<slug>/{plugin.json,mcp_config.json,hooks/hooks.json,hooks/mem_write_gate.py,rules/memory-hub.md}` using `read_bundled_script("mem_write_gate.py")`, referencing the local copied `mem_write_gate.py` in `hooks.json`.
- `claude-code` / `cursor` / `claude-desktop` / `generic` adapters: standard MCP JSON (`mcpServers`), preserving existing entries on merge, passing `--write-policy` when `not read_only`, and returning clear approval/backup notes.
- `verify_client_alignment`: implements the exact per-client checks in Spec §4.4 (3).

- [ ] **Step 4: Update `src/memdock/bind.py` to support dual storage mode, presets, clients, and `adapters.py`**

- Update `_render_config_toml` to emit `storage_mode` (when `"in_repo"` or non-default), `memory_subdir` (when `"in_repo"`), `preset` (when non-default), and `client` (when non-default or explicitly set), keeping V1.3 files clean and round-trippable.
- Expand `preset` at `bind_workspace` write time: if `allowed_extra_fields` is not explicitly provided by caller, use `preset_obj.allowed_extra_fields`; if `with_l0_guard` is True, copy `work_l0_guard.py` into `<memory_home>/guards/work_l0_guard.py` (using `read_bundled_script`) and configure `guard_command`.
- Create initial `L0/`, `L1/`, `L2/` directories in the resolved `space_root` (works identically for `external` and `in_repo`).
- Delegate client file generation + `.git/info/exclude` to `apply_client_adapter`, and `verify_bindings` to `verify_client_alignment`.
- Preserve 100% compatibility of `memdock-bind` CLI defaults (`--read-only true`, `--client antigravity`, `--storage external`).

- [ ] **Step 5: Run full test suite to verify Task 3 passes**

Run: `uv run --no-sync pytest -v`
Expected: All existing + Task 1-3 tests PASS.

---

### Task 4: Unified `memdock` CLI & Generic Markdown/Obsidian Importer

**Files:**
- Create: `src/memdock/cli.py`
- Modify: `src/memdock/migrate.py`
- Modify: `pyproject.toml`
- Test: `tests/test_cli_and_import.py`

**Interfaces:**
- Consumes:
  - `memdock.config`: `resolve_memory_home`
  - `memdock.bind`: `bind_workspace`, `bind_curation_workspace`, `verify_bindings`, `main`
  - `memdock.admin`: `main`
  - `memdock.server`: `main`
  - `memdock.benchmark`: `main`
  - `memdock.writer`: `FileLock`
  - `memdock.cards`: `load_card`, `scan_space_cards`
- Produces in `src/memdock/migrate.py`:
  - `import_markdown_directory(*, source_dir: Path, target_space_root: Path, memory_home: Path, space_id: str, target_layer: str = "L1", dry_run: bool = False) -> dict[str, Any]`
- Produces in `src/memdock/cli.py`:
  - `main(argv: list[str] | None = None) -> int` supporting subcommands: `init`, `bind`, `curate`, `verify`, `doctor`, `trash`, `backups`, `unlock`, `unfreeze`, `import`, `serve`, `bench`
- Produces in `pyproject.toml`:
  - `[project.scripts]` adds `memdock = "memdock.cli:main"` alongside all existing `memdock-*` scripts.

- [ ] **Step 1: Write failing tests in `tests/test_cli_and_import.py`**

Cover:
1. `test_memdock_init_defaults_generic_writable_and_external(tmp_path)` — runs `cli.main(["init", "--workspace", str(ws), "--space-id", "demo", "--memory-home", str(home), "--json"])`, verifies exit code 0, `client == "generic"`, `read_only is False`, `write_policy == "ask_delete_only"`, zero workspace files written, `config.toml` valid, and `cli.main(["doctor", "--memory-home", str(home), "--json"])` reports `healthy: True`.
2. `test_memdock_init_in_repo_and_codex_client(tmp_path)` — runs `cli.main(["init", "--workspace", str(ws), "--space-id", "my-notes", "--memory-home", str(home), "--storage", "in-repo", "--memory-subdir", ".memdock", "--preset", "personal-life", "--client", "codex", "--json"])`, verifies `<ws>/.memdock/` created, `<ws>/.codex/config.toml` written, and `cli.main(["verify", "--memory-home", str(home), "--json"])` reports `aligned: True`.
3. `test_memdock_import_obsidian_into_existing_initialized_space(tmp_path)` — initializes a space with `memdock init` (and pre-places one existing card in `L1/` with `id: m_aaaaaaaa`), creates a fake Obsidian vault with `.obsidian/app.json`, `.git/HEAD`, two same-named notes in different subfolders (`a/note.md`, `b/note.md`), and a note with conflicting frontmatter (`id: m_aaaaaaaa`, `layer: L0`, `validity: draft`); runs `cli.main(["import", "--from", "obsidian", "--source", str(vault), "--memory-home", str(home), "--space-id", "demo", "--json"])`; asserts:
   - exit code 0;
   - source vault untouched;
   - `.obsidian/` and `.git/` skipped;
   - existing `L1` card NOT overwritten;
   - both `a/note.md` and `b/note.md` imported with deduplicated filenames;
   - conflicting frontmatter preserved in `imported_id: m_aaaaaaaa`, `imported_layer: L0`, `imported_validity: draft` while normalized to valid `id`, `layer: L1`, `validity: current`, `visibility: private`;
   - all imported cards parse cleanly via `scan_space_cards` with zero duplicate IDs (Review Focus #4).
4. `test_memdock_import_dry_run_writes_nothing(tmp_path)` — `--dry-run` returns planned count and creates zero files.
5. `test_memdock_cli_delegates_admin_and_legacy_import(tmp_path)` — verifies `memdock doctor`, `memdock trash list`, `memdock backups list`, and `memdock import --from legacy ...` all work cleanly.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_cli_and_import.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'memdock.cli'`).

- [ ] **Step 3: Implement `import_markdown_directory` in `src/memdock/migrate.py`**

Key implementation details:
- Validate `target_layer in {"L1", "L2"}`, `source_dir` is a directory and does not overlap `target_space_root`.
- Collect `.md` files recursively under `source_dir`, skipping any directory starting with `.` (`.obsidian`, `.git`, `.trash`, etc.) and symlinks.
- Acquire `FileLock(memory_home, space_id)` (unless `dry_run=True`); scan existing cards in `target_space_root` to seed `used_ids` and existing filenames in `target_space_root / target_layer`.
- For each source `.md`, derive target filename (flattening nested paths cleanly and adding deterministic short hash suffix if colliding with an existing file).
- Parse source frontmatter (tolerating plain Markdown without frontmatter); if `id` collides with `used_ids` -> backup to `imported_id` and allocate new deterministic `id`; if `layer` exists and `!= target_layer` -> backup to `imported_layer`; if `validity` exists and invalid for `target_layer` -> backup to `imported_validity`; set `layer: target_layer`, `validity: current`, `visibility: private`, `updated: <today>`.
- Write new files to `target_space_root / target_layer`, tracking `created_paths`; run post-write verification (`load_card` + zero duplicate IDs across space); on any error, unlink all `created_paths` (atomic rollback) and raise.

- [ ] **Step 4: Create `src/memdock/cli.py` and register `memdock` in `pyproject.toml`**

- Implement `memdock` unified CLI with clean subcommands:
  - `init`: defaults `--client generic`, `--storage external`, `--preset general`, `--read-only false`, `--write-policy ask_delete_only`, `--memory-home` via `resolve_memory_home`; calls `bind_workspace`, prints clear backup/trash safety notice + client snippet/next steps.
  - `bind` / `curate` / `verify`: forward to `memdock.bind`.
  - `doctor` / `trash` / `backups` / `unlock` / `unfreeze`: forward to `memdock.admin`.
  - `import`: dispatch `--from legacy` to `stage_legacy_memory` and `--from markdown|obsidian` to `import_markdown_directory` (resolving `target_space_root` from `config.toml` when `--space-id` is given or `--target` directly).
  - `serve` / `bench`: forward to `memdock.server` / `memdock.benchmark`.
- Add `memdock = "memdock.cli:main"` to `[project.scripts]` in `pyproject.toml` and update project `version = "0.2.0"` and `description`.

- [ ] **Step 5: Run full test suite to verify Task 4 passes**

Run: `uv run --no-sync pytest -v`
Expected: All existing + Task 1-4 tests PASS.

---

### Task 5: Open-Source Release Readiness (`README.md`, `LICENSE`, CI, Sanitization & Docs)

**Files:**
- Create: `README.md`
- Create: `LICENSE`
- Create: `.github/workflows/ci.yml`
- Modify: `docs/MANUAL.md`
- Modify: `docs/ACCEPTANCE_REPORT.md`
- Test: `tests/test_repo_hygiene.py`

**Interfaces:**
- Consumes: Final CLI commands from Task 4 (`memdock init`, `memdock import`, `memdock doctor`, etc.) and client adapters from Task 3 (`antigravity`, `codex`, `claude-desktop`, `claude-code`, `cursor`, `generic`).
- Produces: Open-source repository artifacts ready for public GitHub release.

- [ ] **Step 1: Write failing tests in `tests/test_repo_hygiene.py`**

Cover:
1. `test_oss_files_exist_and_valid()` — asserts `README.md`, `LICENSE` (contains `"Apache License"` and `"Version 2.0"`), and `.github/workflows/ci.yml` (contains `windows-latest`, `macos-latest`, `ubuntu-latest`, and `pytest`) all exist and are valid UTF-8 without BOM.
2. `test_no_personal_paths_or_private_names_in_public_files()` — scans all tracked/source files under `src/`, `templates/`, `tests/`, `README.md`, `.github/` (excluding this test file's own pattern literals) and asserts zero occurrences of personal machine paths (`15680`, `C:\\Users\\15680`, `C:/Users/15680`) or private user business names.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_repo_hygiene.py -v`
Expected: FAIL (`README.md` / `LICENSE` / `.github/workflows/ci.yml` missing).

- [ ] **Step 3: Create `LICENSE`, `README.md`, `.github/workflows/ci.yml` and update `docs/MANUAL.md` & `docs/ACCEPTANCE_REPORT.md`**

- `LICENSE`: Full standard Apache License 2.0 text.
- `README.md`: Concise bilingual (English + 简体中文) README positioning MemDock as a Local-First Personal Context Overlay for AI Agents (zero login, zero mandatory API key, plain Markdown), clearly contrasting `external` (team Git repo zero-pollution) vs. `in_repo` (personal private repo synced), 60-second quickstart for **Antigravity** and **ChatGPT Codex CLI** (plus Claude Desktop / Claude Code / Cursor / generic), Space Presets table, Markdown/Obsidian import, and `memdock doctor` recovery commands.
- `.github/workflows/ci.yml`: GitHub Actions workflow running `uv sync --dev` + `uv run pytest -v` on `ubuntu-latest`, `macos-latest`, and `windows-latest` with Python 3.11 and 3.12.
- `docs/MANUAL.md` & `docs/ACCEPTANCE_REPORT.md`: Document V1.5 dual storage modes, `visibility` anti-leak guardrail, Space Presets, multi-client adapters (`antigravity`, `codex`, etc.), unified `memdock` CLI, and latest verified test count.

- [ ] **Step 4: Run full verification suite**

Run: `uv run --no-sync pytest -v`
Expected: All tests across all files PASS with 0 failures and 0 warnings.

---

## Self-Review Checklist
- Spec coverage: §4.1 -> Task 1; §4.2 & §4.3 -> Task 2; §4.4 -> Task 3; §4.5 -> Task 4; §4.6 -> Task 5. Zero gaps.
- Type consistency: `resolve_memory_home`, `HubConfig.resolve_space_root`, `SpacePreset`, `read_bundled_script`, `apply_client_adapter`, `verify_client_alignment`, `import_markdown_directory` match identically across all tasks.
- Review Focus: All 5 failure modes are explicitly tested in Tasks 1, 3, and 4.
- User choices locked in: `BlazeBrain` untouched, `Apache-2.0`, first-class `antigravity` + `codex` (plus `claude-desktop`, `claude-code`, `cursor`, `generic`).
