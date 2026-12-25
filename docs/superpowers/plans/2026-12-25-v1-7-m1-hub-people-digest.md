# MemDock V1.7 M1 (Hub, People, Digest & Dream Audit) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver MemDock V1.7 Milestone 1: `SessionCapabilities` unified authorization, `mode="hub"` (standalone workspace, `--attach`, and non-project `--global-snippet`), external `people/` relationship store with isolation-aware backlinks, `user/digest/` global summary store, offline `overview` / `dream-audit` CLIs, and full `admin`/`verify`/hook alignment.

**Architecture:** Introduce an immutable `SessionCapabilities` boundary in `capabilities.py` that translates workspace/hub/curation launch configs (and future V2.0 Scoped Tokens) into strict per-session permissions without adding a 4th MCP tool or altering the 8-key `IndexEntry` schema. Store `people/` and `user/digest/` exclusively under `<MEMORY_HOME>` reusing MemDock's existing `FileLock`, `secret_scan`, `<private>`, backup, and `.meta.json` trash pipelines.

**Tech Stack:** Python 3.11+ stdlib (`pathlib`, `tomllib`, `json`, `re`, `hashlib`, `secrets`, `argparse`, `os`), `mcp>=2.4.0,<3`, `pytest>=8.0` via `uv run --no-sync pytest`.

**Spec:** `docs/superpowers/specs/2026-12-25-v1-7-hub-people-dream-import-design.md` *(Scope note: this plan covers Milestone M1. Milestone M2 — multi-source `memdock import` enhancements — will be planned separately once M1 passes acceptance.)*

## Global Constraints

- Expose **strictly 3 MCP tools**: `mem_index`, `mem_read`, `mem_write` with standard `ToolAnnotations`. Never expose `overview`, `dream-audit`, `doctor`, `trash`, `backups`, `unlock`, or `unfreeze` as MCP tools.
- Keep `mem_index` entries strictly limited to their existing **8 keys**: `id`, `layer`, `title`, `status_summary`, `business_fact_as_of`, `updated`, `version`, `snippet`.
- Zero new runtime dependencies: `[project].dependencies` remains `["mcp>=2.4.0,<3"]`.
- `private/`, `user/` (including `profile.md`, `digest/`, `catalog.md`), and `people/` must **always remain external** under `<MEMORY_HOME>`, never inside `in_repo`.
- Fail-closed write-path credential scanning (`SECRET_DETECTED`, zero secret echo) and `<private>...</private>` snippet redaction apply uniformly to `people/` and `user/digest/`.
- Keep `src/memdock/bundled/mem_write_gate.py` byte-for-byte identical to `templates/workspace-plugin/hooks/mem_write_gate.py`.
- 100% backward compatible with V1.3–V1.6 `config.toml`, legacy `memdock-*` scripts, and all 141 existing pytest tests.
- All text files UTF-8 without BOM; never modify `.gitignore` or user global client config files; never use `input()`.

## Review Focus

1. **Shared `space_id` privilege escalation across workspaces**: Workspace A (`people_access="read_write"`) listed before Workspace B (`people_access="none"`) sharing `space_id="shared"` — Workspace B's 2nd tool call must still resolve Workspace B's binding and deny `people` access *(pinned in Task 5)*.
2. **Config wipe on subsequent `memdock init` / `--allow-update`**: Running `memdock init` on a new project or `--allow-update` (without `--people-access`) on an existing project must preserve `[people]`, `[digest]`, existing `people_access`, and attached `hub_clients` *(pinned in Task 7)*.
3. **Antigravity hook bypass when `layer` is omitted**: Calling `mem_write(action="update", id="p_xxxx")` without `layer` under `ask_delete_only` must still emit `"force_ask"` (never `"allow"`) *(pinned in Task 6)*.
4. **Corrupt single card crashing global views or backlinks**: One invalid UTF-8 `.md` file in one space must be tolerated with `[WARN]` so `hub` `mem_index`, `mem_read("p_xxxx")` backlinks, `overview`, and `dream-audit` still succeed for healthy cards *(pinned in Tasks 2, 5, 8)*.
5. **Soft-deleted person blocking edits to previously linked business cards**: After deleting `p_xxxx`, updating a business card's body (or removing the stale `p_xxxx`) must succeed; only newly added `p_xxxx` IDs are checked for existence *(pinned in Task 4)*.

## File Structure

- **Create**:
  - `src/memdock/capabilities.py` — `SessionCapabilities`, builders for `normal`/`hub`/`profile_curation`, composite ID parser `parse_hub_card_id`.
  - `src/memdock/people.py` — `PersonCard`, `PeopleStore` (load/scan/search/write/delete/backlinks with `people.lock`, `.meta.json` `entity_kind="people"`, `SECRET_DETECTED`).
  - `src/memdock/digest.py` — `DigestCard`, `DigestStore` (load/scan/search/latest-active/write/delete with `digest.lock`, `.meta.json` `entity_kind="digest"`, `SECRET_DETECTED`).
  - `src/memdock/overview.py` — offline read-only `build_overview`, `write_catalog_md`, `run_dream_audit`.
  - `templates/hub-plugin/{plugin.json,mcp_config.json,hooks.json,rules/AGENTS.md}` — reference Hub plugin & dream workflow templates.
  - `tests/test_v17_config_and_capabilities.py`, `tests/test_v17_people_and_digest.py`, `tests/test_v17_hub_server.py`, `tests/test_v17_hub_cli_and_hooks.py`, `tests/test_v17_overview_dream_and_admin.py`.
- **Modify**:
  - `src/memdock/config.py` — `PeopleConfig`, `DigestConfig`, `VALID_PEOPLE_ACCESS`, new optional `SpaceBinding` fields, `people/` overlap check, `HubConfig` helpers.
  - `src/memdock/cards.py` — `extract_people_refs` helper (fence-aware, supports `[[p_xxxx]]`, `[[p_xxxx|alias]]`, `[[p_xxxx#sec]]`).
  - `src/memdock/writer.py` — add `"people"` to `CORE_WRITABLE_FIELDS`, add `"related_cards"`, `"imported_from"`, `"imported_source_hash"` to `FORBIDDEN_SYSTEM_FIELDS`, incremental new-`p_xxxx` validation.
  - `src/memdock/index.py` — tolerant per-space scan helper `scan_space_cards_tolerant` & `space:` query prefix parser.
  - `src/memdock/server.py` — workspace-path pinning, `mode="hub"`, `--exclude-spaces`, `--hub-read-only`, mode-specific tool schemas/instructions, full `hub`/`people`/`digest` routing.
  - `src/memdock/bundled/mem_write_gate.py` & `templates/workspace-plugin/hooks/mem_write_gate.py` — `--mode hub`, `--allow-read-only-server`, global entity `layer`/`id` `"force_ask"`.
  - `src/memdock/adapters.py`, `src/memdock/bind.py`, `src/memdock/cli.py` — lossless config rendering, reserved `space_id` checks, `memdock hub` (standalone/`--attach`/`--global-snippet`), `--people-access`, `verify` alignment, `overview` & `dream-audit` CLI subcommands.
  - `src/memdock/admin.py` — `doctor` (`people`/`digest` counts & duplicate checks), `restore_trash` (`.meta.json` `entity_kind`), `restore_backup` (`--target-kind`).
  - Docs: `README.md`, `README.zh-CN.md`, `docs/MANUAL.md`, `templates/config.example.toml`.

---

### Task 1: Config Schema Extension & `SessionCapabilities`

**Files:**
- Modify: `src/memdock/config.py`
- Create: `src/memdock/capabilities.py`
- Test: `tests/test_v17_config_and_capabilities.py`

**Interfaces:**
- Consumes: `canonical_path`, `canonical_key`, `_paths_overlap` in `src/memdock/config.py`; `ErrorCode`, `MemDockError` in `src/memdock/errors.py`.
- Produces:
  - `config.py`: `VALID_PEOPLE_ACCESS: frozenset[str] = frozenset({"none", "read_only", "read_write"})`; `RESERVED_NEW_SPACE_IDS: frozenset[str] = frozenset({"private", "people", "digest", "profile"})`; `PeopleConfig(read_only: bool = True, allowed_extra_fields: tuple[str, ...] = ())`; `DigestConfig(read_only: bool = True)`; `SpaceBinding` optional fields `people_access: str = "none"`, `hub_clients: tuple[str, ...] = ()`, `hub_allowed_spaces: tuple[str, ...] | None = None`, `hub_exclude_spaces: tuple[str, ...] = ()`; `HubConfig` fields `people: PeopleConfig`, `digest: DigestConfig`, methods `is_people_writable() -> bool`, `is_digest_writable() -> bool`, `list_space_ids() -> list[str]`.
  - `capabilities.py`: `SessionCapabilities(mode, allowed_spaces, writable_spaces, people_access, digest_access, profile_access)`, `build_normal_capabilities(binding: SpaceBinding) -> SessionCapabilities`, `build_hub_capabilities(config: HubConfig, allowed_spaces_spec: list[str] | None, *, exclude_spaces: list[str] | None = None, hub_read_only: bool = False) -> SessionCapabilities`, `build_curation_capabilities(config: HubConfig, allowed_spaces: list[str]) -> SessionCapabilities`, `parse_hub_card_id(raw_id: str, allowed_spaces: tuple[str, ...]) -> tuple[str, str]`.

- [ ] **Step 1: Write failing tests in `tests/test_v17_config_and_capabilities.py`**

```python
from pathlib import Path
import pytest
from memdock.capabilities import (
    SessionCapabilities,
    build_hub_capabilities,
    build_normal_capabilities,
    parse_hub_card_id,
)
from memdock.config import load_config
from memdock.errors import ErrorCode, MemDockError


def test_load_config_defaults_and_empty_bindings(tmp_path: Path) -> None:
    home = tmp_path / "mem"
    home.mkdir()
    (home / "config.toml").write_text("read_only = false\n", encoding="utf-8")
    cfg = load_config(home)
    assert cfg.bindings == ()
    assert cfg.people.read_only is True
    assert cfg.people.allowed_extra_fields == ()
    assert cfg.digest.read_only is True
    assert cfg.is_people_writable() is False
    assert cfg.is_digest_writable() is False


def test_shared_space_allows_independent_people_access_and_hub_clients(tmp_path: Path) -> None:
    home = tmp_path / "mem"
    ws_a, ws_b = tmp_path / "a", tmp_path / "b"
    home.mkdir(); ws_a.mkdir(); ws_b.mkdir()
    (home / "config.toml").write_text(
        f'read_only = false\n[people]\nread_only = false\nallowed_extra_fields = ["relation_tier"]\n'
        f'[digest]\nread_only = false\n'
        f'[[bindings]]\nworkspace = "{ws_a.as_posix()}"\nspace_id = "shared"\nread_only = false\n'
        f'people_access = "read_write"\nhub_clients = ["antigravity"]\nhub_allowed_spaces = ["*"]\n'
        f'[[bindings]]\nworkspace = "{ws_b.as_posix()}"\nspace_id = "shared"\nread_only = false\n'
        f'people_access = "none"\n',
        encoding="utf-8",
    )
    cfg = load_config(home)
    assert cfg.resolve_workspace(ws_a).people_access == "read_write"
    assert cfg.resolve_workspace(ws_a).hub_clients == ("antigravity",)
    assert cfg.resolve_workspace(ws_b).people_access == "none"
    assert cfg.people.allowed_extra_fields == ("relation_tier",)
    assert cfg.is_people_writable() is True
    assert cfg.is_digest_writable() is True


def test_in_repo_overlapping_people_dir_rejected(tmp_path: Path) -> None:
    home = tmp_path / "mem"
    home.mkdir()
    (home / "config.toml").write_text(
        f'read_only = false\n[[bindings]]\nworkspace = "{home.as_posix()}"\n'
        f'space_id = "bad"\nstorage_mode = "in_repo"\nmemory_subdir = "people"\n',
        encoding="utf-8",
    )
    with pytest.raises(MemDockError) as exc:
        load_config(home)
    assert exc.value.code == ErrorCode.SPACE_UNBOUND


def test_hub_capabilities_wildcard_exclude_and_read_only(tmp_path: Path) -> None:
    home = tmp_path / "mem"
    w1, w2 = tmp_path / "w1", tmp_path / "w2"
    home.mkdir(); w1.mkdir(); w2.mkdir()
    (home / "config.toml").write_text(
        f'read_only = false\n'
        f'[[bindings]]\nworkspace = "{w1.as_posix()}"\nspace_id = "work"\n'
        f'[[bindings]]\nworkspace = "{w2.as_posix()}"\nspace_id = "life"\n',
        encoding="utf-8",
    )
    cfg = load_config(home)
    cap = build_hub_capabilities(cfg, ["*"], exclude_spaces=["life"], hub_read_only=True)
    assert cap == SessionCapabilities(
        mode="hub",
        allowed_spaces=("work",),
        writable_spaces=(),
        people_access="read_only",
        digest_access="read_only",
        profile_access="read_only",
    )
    assert parse_hub_card_id("work/m_1234", cap.allowed_spaces) == ("work", "m_1234")
    with pytest.raises(MemDockError) as exc:
        parse_hub_card_id("life/m_1234", cap.allowed_spaces)
    assert exc.value.code == ErrorCode.NOT_FOUND
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_v17_config_and_capabilities.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'memdock.capabilities'`).

- [ ] **Step 3: Extend `src/memdock/config.py`**
  - Add `VALID_PEOPLE_ACCESS`, `RESERVED_NEW_SPACE_IDS`, `PeopleConfig`, `DigestConfig`, optional `SpaceBinding` fields (`people_access`, `hub_clients`, `hub_allowed_spaces`, `hub_exclude_spaces` — all excluded from `_space_settings_signature`), `HubConfig` fields/methods (`people`, `digest`, `is_people_writable`, `is_digest_writable`, `list_space_ids`).
  - Validate `people_access in VALID_PEOPLE_ACCESS`, `hub_clients` entries in `VALID_CLIENTS`, and reject `in_repo` `space_root` overlapping `memory_home / "people"`. Keep `load_config` accepting empty `bindings = []` and historical non-`private` space IDs.

- [ ] **Step 4: Create `src/memdock/capabilities.py`**
  - Implement `SessionCapabilities`, `build_normal_capabilities`, `build_hub_capabilities` (supporting `None` or `["*"]` wildcard minus `exclude_spaces`, strict validation for explicit space lists, and `hub_read_only` downgrade), `build_curation_capabilities`, and `parse_hub_card_id` (requiring exact single `/`, non-empty parts, and space membership, else `ErrorCode.NOT_FOUND` with `"Resource not found."`).

- [ ] **Step 5: Run tests to verify pass and zero regressions**

Run: `uv run --no-sync pytest tests/test_v17_config_and_capabilities.py tests/test_config_and_security.py tests/test_storage_modes.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```powershell
git add -- src/memdock/config.py src/memdock/capabilities.py tests/test_v17_config_and_capabilities.py
git commit -m "feat(v1.7): add config schema for people/digest/hub and SessionCapabilities"
```

---

### Task 2: People Entity Store (`people.py`) & People Ref Extraction (`cards.py`)

**Files:**
- Modify: `src/memdock/cards.py`
- Create: `src/memdock/people.py`
- Test: `tests/test_v17_people_and_digest.py`

**Interfaces:**
- Consumes: `HubConfig` (`config.py`), `parse_document`, `render_new_card`, `update_frontmatter_lines`, `compute_version` (`frontmatter.py`), `find_private_ranges`, `strip_private_blocks`, `build_outline`, `extract_section`, `count_body_lines`, `range_overlaps` (`cards.py`), `scan_card_text`, `format_findings`, `redact_text` (`secret_scan.py`), `FileLock`, `atomic_write_with_backup`, `assert_not_frozen`, `_safe_replace_file`, `_write_bytes_fsync`, `_utc_timestamp` (`writer.py`), `IndexEntry`, `IndexPage`, `normalize_text`, `parse_cursor`, `truncate_lead` (`index.py`).
- Produces:
  - `cards.py`: `extract_people_refs(body: str, frontmatter: dict[str, Any] | None = None) -> list[str]` (fence-aware extraction of `[[p_<hex>]]`, `[[p_<hex>|alias]]`, `[[p_<hex>#sec]]` merged with `frontmatter["people"]`, deduplicated in order).
  - `people.py`: `VALID_PERSON_STATUSES = frozenset({"unverified", "verified", "inactive"})`, `PERSON_ID_RE`, `PersonCard` dataclass, `load_person_card(people_dir: Path, file_path: Path) -> PersonCard`, `PeopleStore(config: HubConfig, *, host_approval_verified: bool = False)` with methods:
    - `search(query: str | None = None, limit: int = 5, cursor: str | None = None) -> IndexPage`
    - `resolve(person_id: str) -> PersonCard | None`
    - `read_person(person_id: str, *, allowed_spaces: tuple[str, ...], mode: str | None = None, section: str | None = None, include_space_id: bool = False, index_backend: Any | None = None, short_card_chars: int = 4000, full_budget_chars: int = 12000) -> dict[str, Any]`
    - `write_person(action: str, *, person_id: str | None = None, base_version: str | None = None, changes: dict[str, Any] | None = None, summary: str = "", evidence: str = "", extra_writable_gate: bool = True) -> dict[str, Any]`
    - `list_all_people() -> list[PersonCard]` (tolerant of corrupt single files, logging `[WARN]`).

- [ ] **Step 1: Write failing tests for People in `tests/test_v17_people_and_digest.py`**

```python
from pathlib import Path
import pytest
from memdock.cards import extract_people_refs
from memdock.config import load_config
from memdock.errors import ErrorCode, MemDockError
from memdock.people import PeopleStore


def test_extract_people_refs_ignores_fenced_code_and_handles_aliases() -> None:
    body = "See [[p_aaaa1111|A总]] and [[p_bbbb2222#bio]].\n```\n[[p_cccc3333]]\n```\n"
    refs = extract_people_refs(body, {"people": ["p_00001111", "p_aaaa1111"]})
    assert refs == ["p_00001111", "p_aaaa1111", "p_bbbb2222"]


def test_people_crud_alias_search_inactive_and_secret_block(tmp_path: Path) -> None:
    home = tmp_path / "mem"
    home.mkdir()
    (home / "config.toml").write_text(
        'read_only = false\n[people]\nread_only = false\nallowed_extra_fields = ["relation_tier"]\n',
        encoding="utf-8",
    )
    cfg = load_config(home)
    store = PeopleStore(cfg, host_approval_verified=True)

    # Misusing 'title' gives corrective error
    with pytest.raises(MemDockError) as exc:
        store.write_person("create", changes={"title": "Alice"}, summary="s", evidence="e")
    assert exc.value.code == ErrorCode.INVALID_ARGUMENT
    assert "name" in exc.value.message

    # Create person with aliases + private block + extra field
    created = store.write_person(
        "create",
        changes={
            "name": "Example Person A",
            "aliases": ["A-Lead", "Homophone-A"],
            "disambiguation": "Partner tech lead",
            "org": "Acme Partner",
            "role": "Tech Lead",
            "status": "verified",
            "identity_verified_as_of": "2026-12-10",
            "relation_tier": "key",
            "body": "## Notes\nPrefers concise specs.\n<private>\nPrivate judgment.\n</private>\n",
        },
        summary="Add person A",
        evidence="Confirmed by user",
    )
    pid = created["id"]
    assert pid.startswith("p_")

    # Alias search hits with 8-key schema & redacted snippet
    page = store.search("Homophone-A", limit=5)
    assert len(page.items) == 1
    entry = page.items[0].to_dict()
    assert set(entry.keys()) == {
        "id", "layer", "title", "status_summary",
        "business_fact_as_of", "updated", "version", "snippet",
    }
    assert entry["layer"] == "people"
    assert "Private judgment" not in entry["snippet"]

    # Secret write rejected fail-closed with zero echo
    fake_secret = "ghp_" + "A1" * 18
    with pytest.raises(MemDockError) as sec_exc:
        store.write_person(
            "update",
            person_id=pid,
            base_version=created["version"],
            changes={"body": f"token: {fake_secret}\n"},
            summary="bad",
            evidence="bad",
        )
    assert sec_exc.value.code == ErrorCode.SECRET_DETECTED
    assert fake_secret not in sec_exc.value.message

    # Inactive excluded from empty query, found by status:inactive and keyword
    upd = store.write_person(
        "update",
        person_id=pid,
        base_version=created["version"],
        changes={"status": "inactive"},
        summary="archive",
        evidence="left org",
    )
    assert store.search(None).items == []
    assert [i.id for i in store.search("status:inactive").items] == [pid]
    assert [i.id for i in store.search("Example Person A").items] == [pid]

    # Soft-delete writes .meta.json with entity_kind="people"
    deleted = store.write_person(
        "delete", person_id=pid, base_version=upd["version"], summary="rm", evidence="ok"
    )
    assert deleted["status"] == "deleted"
    metas = list((home / "private" / "trash").glob("*.meta.json"))
    assert len(metas) == 1
    assert '"entity_kind": "people"' in metas[0].read_text(encoding="utf-8")


def test_people_backlinks_strict_isolation_and_corrupt_card_tolerance(tmp_path: Path) -> None:
    home = tmp_path / "mem"
    w1, w2 = tmp_path / "w1", tmp_path / "w2"
    home.mkdir(); w1.mkdir(); w2.mkdir()
    (home / "config.toml").write_text(
        f'read_only = false\n[people]\nread_only = false\n'
        f'[[bindings]]\nworkspace = "{w1.as_posix()}"\nspace_id = "proj_a"\nread_only = false\n'
        f'[[bindings]]\nworkspace = "{w2.as_posix()}"\nspace_id = "proj_b"\nread_only = false\n',
        encoding="utf-8",
    )
    cfg = load_config(home)
    store = PeopleStore(cfg, host_approval_verified=True)
    pid = store.write_person("create", changes={"name": "Alice"}, summary="add", evidence="ok")["id"]

    # Create one card in proj_a, one card in proj_b, and one corrupt UTF-8 file in proj_a
    (home / "spaces" / "proj_a" / "L0").mkdir(parents=True)
    (home / "spaces" / "proj_b" / "L1").mkdir(parents=True)
    (home / "spaces" / "proj_a" / "L0" / "a1.md").write_text(
        f"---\nid: m_a1\ntitle: Alpha Status\nlifecycle: active\npeople: [{pid}]\nupdated: 2026-12-20\n---\nBody\n",
        encoding="utf-8",
    )
    (home / "spaces" / "proj_a" / "L0" / "corrupt.md").write_bytes(b"\xff\xfeinvalid")
    (home / "spaces" / "proj_b" / "L1" / "b1.md").write_text(
        f"---\nid: m_b1\ntitle: Beta Secret\nvalidity: current\nupdated: 2026-12-21\n---\nMet [[{pid}]].\n",
        encoding="utf-8",
    )

    # Normal session allowed only proj_a: sees ONLY m_a1, total=1, survives corrupt.md
    res_a = store.read_person(pid, allowed_spaces=("proj_a",), include_space_id=False)
    assert res_a["related_cards_total"] == 1
    assert [c["id"] for c in res_a["related_cards"]] == ["m_a1"]
    assert "space_id" not in res_a["related_cards"][0]

    # Hub session allowed proj_a & proj_b: sees both with space prefixes
    res_hub = store.read_person(pid, allowed_spaces=("proj_a", "proj_b"), include_space_id=True)
    assert res_hub["related_cards_total"] == 2
    assert {c["id"] for c in res_hub["related_cards"]} == {"proj_a/m_a1", "proj_b/m_b1"}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_v17_people_and_digest.py -v`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `extract_people_refs` in `src/memdock/cards.py`**
  - Reuse the existing fence-tracking loop from `extract_same_space_refs`, match `[[p_<hex>]]` (stripping `|alias` and `#section`), merge with `frontmatter.get("people")`, validate `^p_[a-f0-9]+$`, and return unique IDs in appearance order.

- [ ] **Step 4: Implement `src/memdock/people.py`**
  - Implement `PersonCard`, `load_person_card`, and `PeopleStore` per Spec §5.4:
    - Exclusive lock `<MEMORY_HOME>/private/locks/people.lock`.
    - Reject `title` in `changes` with `"Use 'name' instead of 'title' for people cards."`; reject `related_cards`, `imported_from`, `imported_source_hash`, and other system fields.
    - Weighted scoring: `name` (400) > `aliases` (320) > `disambiguation`/`org`/`role`/`tags` (180) > body (50), plus phrase bonus; prefix filters `org:`, `role:`, `status:`, `tag:`; `inactive` excluded on empty query, included on `status:inactive` and down-weighted on keyword queries.
    - `read_person` returns standard `outline`/`section`/`full` budget payload, `visibility`, `has_private_blocks`, `private_line_ranges`, `related_cards` (capped at 20, active-first then `updated` desc), `related_cards_total`, `related_people`, and `DATA_BOUNDARY_NOTICE` across all 3 read modes; tolerates single corrupt card files with `[WARN]` to stderr.
    - `delete` moves file to `private/trash/` via `_safe_replace_file` and writes `.meta.json` with `"entity_kind": "people"`, `"card_id": pid`, `"rel_path": f"{pid}.md"`, `"layer": "people"`.

- [ ] **Step 5: Run tests to verify pass**

Run: `uv run --no-sync pytest tests/test_v17_people_and_digest.py tests/test_frontmatter_and_cards.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```powershell
git add -- src/memdock/cards.py src/memdock/people.py tests/test_v17_people_and_digest.py
git commit -m "feat(v1.7): add external PeopleStore with alias search and isolated backlinks"
```

---

### Task 3: Global Digest Store (`digest.py`)

**Files:**
- Create: `src/memdock/digest.py`
- Modify: `tests/test_v17_people_and_digest.py`

**Interfaces:**
- Consumes: `HubConfig` (`config.py`), `frontmatter.py`, `cards.py`, `secret_scan.py`, `writer.py` (`FileLock`, `atomic_write_with_backup`, `_safe_replace_file`), `index.py` (`IndexEntry`, `IndexPage`).
- Produces:
  - `digest.py`: `VALID_DIGEST_KINDS = frozenset({"active", "periodic"})`, `DIGEST_ID_RE`, `DigestCard` dataclass, `load_digest_card(digest_dir: Path, file_path: Path) -> DigestCard`, `DigestStore(config: HubConfig, *, host_approval_verified: bool = False)` with methods:
    - `search(query: str | None = None, limit: int = 5, cursor: str | None = None) -> IndexPage`
    - `get_latest_active_entry() -> IndexEntry | None`
    - `resolve(digest_id: str) -> DigestCard | None`
    - `read_digest(digest_id: str, *, mode: str | None = None, section: str | None = None, short_card_chars: int = 4000, full_budget_chars: int = 12000) -> dict[str, Any]`
    - `write_digest(action: str, *, digest_id: str | None = None, base_version: str | None = None, changes: dict[str, Any] | None = None, summary: str = "", evidence: str = "") -> dict[str, Any]`
    - `list_all_digests() -> list[DigestCard]`

- [ ] **Step 1: Add failing digest tests to `tests/test_v17_people_and_digest.py`**

```python
from memdock.digest import DigestStore


def test_digest_crud_latest_active_secret_and_trash_sidecar(tmp_path: Path) -> None:
    home = tmp_path / "mem"
    home.mkdir()
    (home / "config.toml").write_text(
        "read_only = false\n[digest]\nread_only = false\n", encoding="utf-8"
    )
    store = DigestStore(load_config(home), host_approval_verified=True)

    d_periodic = store.write_digest(
        "create",
        changes={
            "title": "Weekly 2026-W51",
            "digest_kind": "periodic",
            "period": "2026-W51",
            "covered_spaces": ["work"],
            "body": "## Summary\nArchived week.\n",
        },
        summary="weekly",
        evidence="dream",
    )
    d_active = store.write_digest(
        "create",
        changes={
            "title": "Current Global Digest",
            "digest_kind": "active",
            "covered_spaces": ["work", "life"],
            "business_fact_as_of": "2026-12-25",
            "body": "## Now\nAll tracks green.\n<private>\nHidden.\n</private>\n",
        },
        summary="active digest",
        evidence="dream",
    )
    latest = store.get_latest_active_entry()
    assert latest is not None
    assert latest.id == d_active["id"]
    assert latest.layer == "digest"
    assert latest.status_summary == "active"
    assert "Hidden" not in latest.snippet

    read_res = store.read_digest(d_active["id"])
    assert read_res["has_private_blocks"] is True
    assert read_res["visibility"] == "private"

    # Soft delete writes entity_kind="digest" sidecar
    store.write_digest(
        "delete",
        digest_id=d_periodic["id"],
        base_version=d_periodic["version"],
        summary="rm",
        evidence="cleanup",
    )
    metas = list((home / "private" / "trash").glob("*.meta.json"))
    assert any('"entity_kind": "digest"' in m.read_text(encoding="utf-8") for m in metas)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_v17_people_and_digest.py::test_digest_crud_latest_active_secret_and_trash_sidecar -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'memdock.digest'`).

- [ ] **Step 3: Implement `src/memdock/digest.py`**
  - Store under `<MEMORY_HOME>/user/digest/d_<8hex>.md`, locked with `private/locks/digest.lock`.
  - Support writable fields `title`, `digest_kind` (`active` | `periodic`, default `active`), `period`, `covered_spaces`, `business_fact_as_of`, `visibility` (default `private`), `tags`, `body`, `replace`.
  - Enforce `config.is_digest_writable()`, `host_approval_verified`, `secret_scan.scan_card_text`, `base_version`, backup, and `.meta.json` sidecar with `"entity_kind": "digest"`.
  - `get_latest_active_entry()` prefers `digest_kind == "active"` (sorted by `(updated or "", id)` descending), falling back to latest `periodic` entry if no active digest exists.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run --no-sync pytest tests/test_v17_people_and_digest.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add -- src/memdock/digest.py tests/test_v17_people_and_digest.py
git commit -m "feat(v1.7): add external DigestStore under user/digest/"
```

---

### Task 4: Business Card `people` Field Validation & Protected Provenance Fields (`writer.py`)

**Files:**
- Modify: `src/memdock/writer.py`
- Test: `tests/test_guards_and_writer.py`

**Interfaces:**
- Consumes: `PeopleStore.resolve` (`people.py`), `PERSON_ID_RE` (`people.py`).
- Produces:
  - `writer.py`: `"people"` added to `CORE_WRITABLE_FIELDS`; `"related_cards"`, `"imported_from"`, `"imported_source_hash"` added to `FORBIDDEN_SYSTEM_FIELDS`.
  - `MemoryWriter.write_card(..., people_access: str = "none")` (default `"none"` preserves 100% call compatibility): enforces Spec §5.4.4 incremental `people` validation.

- [ ] **Step 1: Add failing tests to `tests/test_guards_and_writer.py`**

```python
def test_writer_people_field_incremental_validation_and_deleted_person_tolerance(tmp_path: Path) -> None:
    # 1. people_access="none": rejects explicit `people` change with INVALID_ARGUMENT,
    #    but allows updating body on a card that already has `people: [p_11111111]` on disk.
    # 2. people_access="read_only" or "read_write": allows adding existing p_id,
    #    rejects adding non-existent p_deadbeef with INVALID_ARGUMENT.
    # 3. After deleting p_id, updating card body or removing stale p_id succeeds without error.
    # 4. Writing `imported_from`, `imported_source_hash`, or `related_cards` via mem_write fails with INVALID_ARGUMENT.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_guards_and_writer.py -k people_field -v`
Expected: FAIL.

- [ ] **Step 3: Update `src/memdock/writer.py`**
  - Add `"people"` to `CORE_WRITABLE_FIELDS` and `"related_cards"`, `"imported_from"`, `"imported_source_hash"` to `FORBIDDEN_SYSTEM_FIELDS`.
  - Add optional `people_access: str = "none"` to `MemoryWriter.write_card`.
  - When `"people"` is present in `changes`:
    - If `people_access == "none"`, raise `INVALID_ARGUMENT` (`"People access is disabled for this workspace (people_access='none')."`).
    - Validate `changes["people"]` is a list of strings matching `^p_[a-f0-9]+$`, deduplicating in order.
    - Compute `newly_added = [pid for pid in normalized if pid not in existing_people_ids]`; verify each ID in `newly_added` resolves in `PeopleStore(self.config)`. Existing stale IDs (when unchanged or removed) never block writes.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run --no-sync pytest tests/test_guards_and_writer.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add -- src/memdock/writer.py tests/test_guards_and_writer.py
git commit -m "feat(v1.7): support people references on business cards with incremental validation"
```

---

### Task 5: MCP Server `mode="hub"`, Workspace-Path Pinning, and `people`/`digest` Routing

**Files:**
- Modify: `src/memdock/index.py`
- Modify: `src/memdock/server.py`
- Test: `tests/test_v17_hub_server.py`

**Interfaces:**
- Consumes: `capabilities.py` (`SessionCapabilities`, `build_normal_capabilities`, `build_hub_capabilities`, `build_curation_capabilities`, `parse_hub_card_id`), `people.py` (`PeopleStore`), `digest.py` (`DigestStore`), `cards.py` (`extract_people_refs`), `writer.py` (`MemoryWriter.write_card(..., people_access=...)`).
- Produces:
  - `index.py`: `ScanIndexBackend.scan_space_cards_tolerant(space_id: str) -> list[Card]` (reuses mtime cache, skips corrupt single files with `[WARN]` to stderr) and `parse_space_prefix_filters(query: str | None) -> tuple[list[str], str]`.
  - `server.py`: `create_server(..., mode: str = "normal", allowed_spaces: list[str] | None = None, exclude_spaces: list[str] | None = None, hub_read_only: bool = False, ...)`, CLI args `--mode {normal,profile_curation,hub}`, `--exclude-spaces`, `--hub-read-only`.

- [ ] **Step 1: Write failing tests in `tests/test_v17_hub_server.py`**

Cover all core and edge-case behaviors via direct MCP server tool calls (using the same test harness pattern as `tests/test_mcp_server.py`):
1. `test_normal_mode_pins_workspace_path_preventing_shared_space_privilege_escalation`: Workspace A (`people_access="read_write"`) precedes Workspace B (`people_access="none"`) on shared `space_id="shared"`; Workspace B's 1st and 2nd `mem_index(layer="people")` calls both fail (never escalate to A).
2. `test_normal_mode_people_fallback_and_write_gates`: When `people_access="none"`, `mem_read("p_legacy")` falls back to local space card (returns `NOT_FOUND` if absent); when `people_access="read_only"`, `mem_read("p_xxxx")` returns single-space backlinks only and `mem_write(layer="people")` returns `READ_ONLY`; when `binding.read_only=True` + `people_access="read_write"`, writing `people` still returns `READ_ONLY`.
3. `test_hub_mode_starts_without_workspace_or_roots_and_opens_with_digest_and_profile`: `mode="hub"` with `allowed_spaces=None` (defaults to `["*"]`), empty `mem_index()` returns `mode="hub"`, cross-space active L0 items with `space/m_xxxx` IDs, `profile_entry`, and `digest_entry`. Works even when `bindings = []`.
4. `test_hub_mode_composite_id_read_space_filter_and_corrupt_tolerance`: `space:work` filter (and multi-`space:` union), `space:` rejected with `layer="people"`, `mem_read("work/m_1")` returns `same_space_refs` prefixed with `work/`, unauthorized space returns `NOT_FOUND`, and a corrupt UTF-8 file in `life` does not break `hub` `mem_index`.
5. `test_hub_mode_write_boundaries_and_hub_read_only_flag`: `hub` rejects `L0`/`L1`/`L2` writes with `READ_ONLY`, allows `people`/`digest` writes when writable + approved, rejects mismatched `layer` vs `id` prefix or `create` with `id` with `INVALID_ARGUMENT`; `--hub-read-only` conflicts with `--write-policy` (`INVALID_ARGUMENT`) and forces `people_read_only=True`, `digest_read_only=True`, and `READ_ONLY` on all writes.
6. `test_tool_definitions_keep_exactly_3_tools_and_mode_specific_schema`: `on_list_tools` returns strictly `{"mem_index", "mem_read", "mem_write"}` in all 3 modes; `hub` schema documents `people` and `digest` fields and `instructions` warns not to strip `<space_id>/` prefix.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_v17_hub_server.py -v`
Expected: FAIL.

- [ ] **Step 3: Add `scan_space_cards_tolerant` & `space:` prefix helper to `src/memdock/index.py`**
  - Parse `space:<id>` tokens cleanly (multiple `space:` terms treated as union), and add tolerant per-file loading for `hub` / backlinks / offline scanners so a corrupt UTF-8 file emits `[WARN]` and does not crash healthy spaces.

- [ ] **Step 4: Implement `mode="hub"`, workspace pinning, and `people`/`digest` routing in `src/memdock/server.py`**
  - In `_resolve_normal_context()`, pin `pinned_workspace` (canonical path) alongside `pinned_space_id` and reload via `config.resolve_workspace(pinned_workspace)` asserting `binding.space_id == pinned_space_id`.
  - Wire `SessionCapabilities` across `_handle_mem_index`, `_handle_mem_read`, `_handle_mem_write`.
  - Add `referenced_people` to business-card `mem_read` when `people_access != "none"`.
  - Update `_build_tool_definitions(mode)`, `_build_changes_schema(mode)`, `build_server_instructions(mode, ...)`, and `build_parser()` (`--mode`, `--exclude-spaces`, `--hub-read-only`).

- [ ] **Step 5: Run tests to verify pass and zero MCP regressions**

Run: `uv run --no-sync pytest tests/test_v17_hub_server.py tests/test_mcp_server.py tests/test_v16_features.py tests/test_index.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```powershell
git add -- src/memdock/index.py src/memdock/server.py tests/test_v17_hub_server.py
git commit -m "feat(v1.7): add hub mode, workspace pinning, and people/digest MCP routing"
```

---

### Task 6: Antigravity Hook Gate (`mem_write_gate.py`) & Bundled/Template Parity

**Files:**
- Modify: `src/memdock/bundled/mem_write_gate.py`
- Modify: `templates/workspace-plugin/hooks/mem_write_gate.py` *(byte-identical mirror)*
- Test: `tests/test_v17_hub_cli_and_hooks.py`

**Interfaces:**
- Consumes: Antigravity PreToolUse protojson stdin payload.
- Produces: CLI flags `--mode {normal,profile_curation,hub}`, `--allow-read-only-server <server_name>` (repeatable or single), strict protojson output (`"allow"`, `"force_ask"`, `"deny"`, or `{}`).

- [ ] **Step 1: Write failing hook tests in `tests/test_v17_hub_cli_and_hooks.py`**

```python
def test_gate_forces_ask_for_people_and_digest_even_when_layer_omitted(tmp_path: Path) -> None:
    # Under mode="normal", write_policy="ask_delete_only":
    # - mem_write(action="update", id="p_a1b2c3d4") (layer omitted) -> decision == "force_ask"
    # - mem_write(action="create", layer="people", ...) -> decision == "force_ask"
    # - mem_write(action="update", id="d_12345678") (layer omitted) -> decision == "force_ask"
    # - mem_write(action="update", id="m_12345678") -> decision == "allow"
    # Under write_policy="auto" -> decision == "allow".


def test_gate_allow_read_only_attached_hub_server_and_mode_hub(tmp_path: Path) -> None:
    # 1. mode="normal", --expected-server memory-hub-work_work --allow-read-only-server memory-hub-work_hub:
    #    - mem_index/mem_read on memory-hub-work_hub (with aligned workspace) -> {} (pass-through)
    #    - mem_write on memory-hub-work_hub -> decision == "deny"
    #    - mem_index on memory-hub-work_hub from WRONG workspace -> decision == "deny"
    # 2. mode="hub", --expected-server memory-hub-hub_hub:
    #    - skips [[bindings]] check, denies wrong server_name, allows mem_index/mem_read on expected_server,
    #      and emits "force_ask" on mem_write under ask_all / ask_delete_only.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_v17_hub_cli_and_hooks.py -k gate -v`
Expected: FAIL.

- [ ] **Step 3: Update `src/memdock/bundled/mem_write_gate.py` and mirror to `templates/workspace-plugin/hooks/mem_write_gate.py`**
  - Add `"hub"` to `--mode` choices and `--allow-read-only-server` (`action="append"`).
  - Run workspace alignment check first; if `server_name` is in `allow_read_only_servers`, pass through `mem_index`/`mem_read` and return `{"decision": "deny", ...}` for `mem_write`.
  - In `mem_write` policy evaluation, detect global entities via `layer in {"people", "digest", "profile"}` OR `id == "user_profile"` OR `str(id).startswith(("p_", "d_"))`; unless `write_policy == "auto"`, always emit `{"decision": "force_ask", ...}`.
  - Copy exact bytes to `templates/workspace-plugin/hooks/mem_write_gate.py`.

- [ ] **Step 4: Run tests including bundled parity gate**

Run: `uv run --no-sync pytest tests/test_v17_hub_cli_and_hooks.py tests/test_bundled_sync.py tests/test_hooks_and_templates.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add -- src/memdock/bundled/mem_write_gate.py templates/workspace-plugin/hooks/mem_write_gate.py tests/test_v17_hub_cli_and_hooks.py
git commit -m "feat(v1.7): extend mem_write_gate for hub mode, attached read-only hub, and global entity force_ask"
```

---

### Task 7: Lossless `config.toml` Rendering, `memdock hub` CLI, `--people-access`, and `verify` Alignment

**Files:**
- Modify: `src/memdock/adapters.py`
- Modify: `src/memdock/bind.py`
- Modify: `src/memdock/cli.py`
- Create: `templates/hub-plugin/plugin.json`, `templates/hub-plugin/mcp_config.json`, `templates/hub-plugin/hooks.json`, `templates/hub-plugin/rules/AGENTS.md`
- Modify: `tests/test_v17_hub_cli_and_hooks.py`

**Interfaces:**
- Consumes: `config.py` (`RESERVED_NEW_SPACE_IDS`, `VALID_PEOPLE_ACCESS`), `bundled/mem_write_gate.py`.
- Produces:
  - `bind.py`: lossless `_render_config_toml` preserving `[people]`, `[digest]`, `people_access`, `hub_clients`, `hub_allowed_spaces`, `hub_exclude_spaces`; `bind_workspace(..., people_access: str | None = None)` (preserving existing `people_access` and `hub_clients*` on `allow_update=True`); `bind_hub_workspace(...)`; `attach_hub_to_workspace(...)`; `build_hub_global_snippet(...)`.
  - `adapters.py`: Antigravity single-plugin dual-server generation (`server_key="hub"` -> `memory-hub-<slug>_hub` + `--allow-read-only-server memory-hub-<slug>_hub`), Hub rule templates (EN/ZH including the 4-step Dream workflow), and `verify_client_alignment` validation for attached Hub servers.
  - `cli.py`: `memdock hub` subcommand (standalone / `--attach` / `--global-snippet`), `--people-access` on `init`/`bind`, `_derive_space_id` reserving `private`/`people`/`digest`/`profile`, and `already_bound` fast-path checking `people_access`.

- [ ] **Step 1: Add failing CLI, adapter, and config-preservation tests to `tests/test_v17_hub_cli_and_hooks.py`**

Cover:
1. `test_init_new_project_preserves_existing_people_digest_and_attached_hub`: Initialize repo 1 with `--people-access read_only`, attach hub (`--attach`), configure `[people]`/`[digest]` in `config.toml`, then run `memdock init` on repo 2 and `memdock init --allow-update` on repo 1 (without `--people-access`). Assert `[people]`, `[digest]`, repo 1's `people_access`, `hub_clients`, plugin `mcp_config.json` (`[slug, "hub"]`), and `memdock verify` all remain intact.
2. `test_hub_standalone_bootstraps_config_and_rejects_bound_workspace`: On an empty `memory_home`, `memdock hub --workspace <hub_dir> --client antigravity --people-read-only false --json` creates minimal `config.toml` (`bindings = []`, `[people].read_only = false`) and `.agents/plugins/memory-hub-hub/` with `--write-policy ask_all`; running standalone `memdock hub --workspace <already_bound_repo>` fails with `INVALID_ARGUMENT`.
3. `test_hub_attach_antigravity_and_codex_and_verify_alignment`: `--attach` on bound `antigravity` + `codex` workspace updates `hub_clients`, writes `server_key="hub"` + `--allow-read-only-server memory-hub-<slug>_hub` for Antigravity and `memdock-hub` for Codex, rejects `claude-desktop`/`generic`, and passes `verify_bindings()`.
4. `test_hub_global_snippet_defaults_read_only_and_never_touches_global_files`: `--global-snippet --client antigravity` emits JSON with `--mode hub --allowed-spaces * --hub-read-only`; passing `--allow-hub-write` emits `--write-policy ask_all`; `--dry-run` creates no `config.toml`.
5. `test_derive_space_id_avoids_reserved_names`: Running `memdock init` inside a folder named `people` derives `people-2` (or safe non-reserved slug) and explicit `--space-id people` is rejected.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_v17_hub_cli_and_hooks.py -v`
Expected: FAIL.

- [ ] **Step 3: Update `src/memdock/adapters.py`, `src/memdock/bind.py`, `src/memdock/cli.py`, and add `templates/hub-plugin/`**
  - Update `_render_config_toml()` and `bind_workspace()` for lossless V1.7 fields & reserved `space_id` enforcement.
  - Implement `bind_hub_workspace`, `attach_hub_to_workspace`, and `build_hub_global_snippet` with `--hub-read-only` (default on `--global-snippet` & forced on `--attach`) vs `--allow-hub-write`.
  - Update `apply_client_adapter` and `verify_client_alignment` to support attached Hub servers across `antigravity`, `codex`, `claude-code`, `cursor`.
  - Wire `memdock hub` and `--people-access` into `cli.py`; reserve `private`/`people`/`digest`/`profile` in `_derive_space_id`.

- [ ] **Step 4: Run tests across adapters, bind, CLI, and hooks**

Run: `uv run --no-sync pytest tests/test_v17_hub_cli_and_hooks.py tests/test_adapters.py tests/test_bind.py tests/test_cli_and_import.py tests/test_hooks_and_templates.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add -- src/memdock/adapters.py src/memdock/bind.py src/memdock/cli.py templates/hub-plugin tests/test_v17_hub_cli_and_hooks.py
git commit -m "feat(v1.7): add memdock hub CLI, lossless config rendering, and attached hub verification"
```

---

### Task 8: Offline `overview`, `dream-audit`, and `admin.py` Alignment

**Files:**
- Create: `src/memdock/overview.py`
- Modify: `src/memdock/admin.py`
- Modify: `src/memdock/cli.py`
- Test: `tests/test_v17_overview_dream_and_admin.py`

**Interfaces:**
- Consumes: `config.py` (`load_config`), `index.py` (`ScanIndexBackend.scan_space_cards_tolerant`), `people.py` (`PeopleStore`, `load_person_card`), `digest.py` (`DigestStore`, `load_digest_card`), `cards.py` (`extract_people_refs`, `strip_private_blocks`), `secret_scan.py` (`redact_text`), `writer.py` (`FileLock`, `_atomic_write_bytes`).
- Produces:
  - `overview.py`: `build_overview(memory_home: Path, *, spaces: list[str] | None = None) -> dict[str, Any]`, `write_catalog_md(memory_home: Path, report: dict[str, Any]) -> Path`, `run_dream_audit(memory_home: Path, *, since: str | None = None, stale_days: int = 30, spaces: list[str] | None = None) -> dict[str, Any]`.
  - `admin.py`: `doctor()` extended with `people_read_only`, `digest_read_only`, `people_count`, `digest_count`, `people_duplicate_ids`, `digest_duplicate_ids`; `restore_trash()` dispatching on `.meta.json` `entity_kind`; `restore_backup(..., target_kind: str = "space", space_id: str | None = None)`.
  - `cli.py`: `memdock overview` & `memdock dream-audit` subcommands.

- [ ] **Step 1: Write failing tests in `tests/test_v17_overview_dream_and_admin.py`**

Cover:
1. `test_overview_and_write_catalog_redacts_private_and_tolerates_corrupt`: Verifies space counts, active L0 listing, people/digest summaries, `--write-catalog` output at `<MEMORY_HOME>/user/catalog.md` with `<private>` stripped and secrets redacted, and tolerance of a corrupt card.
2. `test_dream_audit_is_read_only_and_detects_changes_stale_broken_links_duplicates`: Seeds recent change, overdue `review_due`, 45-day stale active L0, `unverified` person, broken `[[m_999999]]` & `[[p_999999]]` (ignoring fenced code blocks), and duplicate title; asserts all 6 report sections populated and zero filesystem mutations.
3. `test_admin_doctor_trash_and_backups_restore_for_people_and_digest`: Verifies `doctor()` reports `people`/`digest` counts and flags duplicate IDs (`healthy=False`); soft-deleted `people` and `digest` cards restore cleanly via `restore_trash()` using `.meta.json` `entity_kind` and `people.lock`/`digest.lock`; `restore_backup(..., target_kind="people"|"digest")` restores without `--space-id` and rejects path traversal.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_v17_overview_dream_and_admin.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `src/memdock/overview.py`, update `src/memdock/admin.py`, and wire `overview` / `dream-audit` in `src/memdock/cli.py`**
  - Keep `run_dream_audit` strictly read-only.
  - Ensure `restore_trash` preserves 100% compatibility when `.meta.json` lacks `entity_kind` (defaults to `"space"`).
  - Ensure `restore_backup` accepts `--target-kind {space,people,digest}` (default `space`, making `--space-id` required only when `target_kind == "space"`).

- [ ] **Step 4: Run tests across overview, dream-audit, and admin**

Run: `uv run --no-sync pytest tests/test_v17_overview_dream_and_admin.py tests/test_admin.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add -- src/memdock/overview.py src/memdock/admin.py src/memdock/cli.py tests/test_v17_overview_dream_and_admin.py
git commit -m "feat(v1.7): add offline overview, dream-audit, and admin recovery for people/digest"
```

---

### Task 9: Documentation Sync & Full Acceptance Verification

**Files:**
- Modify: `README.md`, `README.zh-CN.md`, `docs/MANUAL.md`, `templates/config.example.toml`

**Interfaces:**
- Consumes: Finalized M1 CLI flags, config fields, and MCP behaviors from Tasks 1–8.
- Produces: Synchronized bilingual docs and updated `config.example.toml` passing all repo hygiene checks.

- [ ] **Step 1: Update `templates/config.example.toml`, `docs/MANUAL.md`, `README.md`, and `README.zh-CN.md`**
  - Document `mode="hub"`, `memdock hub` (standalone / `--attach` / `--global-snippet` + security guidance for sensitive team repos), `people/` schema & `people_access`, `user/digest/`, `memdock overview`, `memdock dream-audit`, and updated `backups restore --target-kind`.
  - Keep zero personal paths, zero real names, zero realistic credential literals, and UTF-8 without BOM.

- [ ] **Step 2: Run the full test suite and hygiene/sync gates**

Run: `uv run --no-sync pytest -v`
Expected: ALL existing 141 tests + all new V1.7 M1 tests PASS with 0 failures.

Run: `uv run --no-sync pytest tests/test_repo_hygiene.py tests/test_bundled_sync.py -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```powershell
git add -- README.md README.zh-CN.md docs/MANUAL.md templates/config.example.toml
git commit -m "docs(v1.7): document hub mode, people store, global digest, and dream-audit"
```
