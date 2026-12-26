"""Tests for V1.7 M1 Task 2: PeopleStore (people.py) and extract_people_refs (cards.py)."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from memdock.cards import PERSON_ID_RE, extract_people_refs
from memdock.config import (
    DigestConfig,
    HubConfig,
    PeopleConfig,
    ProfileConfig,
    SpaceBinding,
    canonical_path,
)
from memdock.digest import (
    DIGEST_ID_RE,
    VALID_DIGEST_KINDS,
    DigestCard,
    DigestStore,
    load_digest_card,
)
from memdock.errors import ErrorCode, MemDockError
from memdock.frontmatter import render_new_card
from memdock.index import ScanIndexBackend
from memdock.people import (
    PERSON_ID_RE as PEOPLE_PERSON_ID_RE,
    VALID_PERSON_STATUSES,
    PeopleStore,
    PersonCard,
    load_person_card,
)
from memdock.server import DATA_BOUNDARY_NOTICE


def _make_config(
    tmp_path: Path,
    *,
    spaces: tuple[str, ...] = ("work", "secret"),
    global_read_only: bool = False,
    people_read_only: bool = False,
    digest_read_only: bool = False,
    allowed_extra_fields: tuple[str, ...] = (),
) -> HubConfig:
    home = canonical_path(tmp_path / "memory_home")
    home.mkdir(parents=True, exist_ok=True)
    bindings: list[SpaceBinding] = []
    for sid in spaces:
        ws = canonical_path(tmp_path / f"ws_{sid}")
        ws.mkdir(parents=True, exist_ok=True)
        (home / "spaces" / sid / "L0").mkdir(parents=True, exist_ok=True)
        (home / "spaces" / sid / "L1").mkdir(parents=True, exist_ok=True)
        bindings.append(SpaceBinding(workspace=ws, space_id=sid, read_only=False))
    return HubConfig(
        memory_home=home,
        read_only=global_read_only,
        profile=ProfileConfig(read_only=True),
        bindings=tuple(bindings),
        people=PeopleConfig(
            read_only=people_read_only,
            allowed_extra_fields=allowed_extra_fields,
        ),
        digest=DigestConfig(read_only=digest_read_only),
    )


def _write_space_card(
    config: HubConfig,
    space_id: str,
    layer: str,
    card_id: str,
    *,
    title: str,
    updated: str = "2026-12-20",
    lifecycle: str | None = None,
    validity: str | None = None,
    people: list[str] | None = None,
    business_fact_as_of: str | None = None,
    body: str = "",
) -> Path:
    fm: dict[str, object] = {
        "id": card_id,
        "title": title,
        "layer": layer,
        "updated": updated,
    }
    if layer == "L0":
        fm["lifecycle"] = lifecycle or "active"
    elif layer == "L1":
        fm["validity"] = validity or "current"
    if people is not None:
        fm["people"] = people
    if business_fact_as_of is not None:
        fm["business_fact_as_of"] = business_fact_as_of

    target = config.memory_home / "spaces" / space_id / layer / f"{card_id}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_new_card(fm, body), encoding="utf-8", newline="\n")
    return target


def _write_raw_person(
    memory_home: Path,
    person_id: str,
    *,
    name: str,
    status: str = "unverified",
    visibility: str = "private",
    aliases: list[str] | None = None,
    disambiguation: str | None = None,
    org: str | None = None,
    role: str | None = None,
    relationship: str | None = None,
    identity_verified_as_of: str | None = None,
    last_contact_at: str | None = None,
    tags: list[str] | None = None,
    updated: str = "2026-12-20",
    body: str = "",
) -> Path:
    fm: dict[str, object] = {
        "id": person_id,
        "name": name,
        "status": status,
        "visibility": visibility,
        "updated": updated,
    }
    if aliases is not None:
        fm["aliases"] = aliases
    if disambiguation is not None:
        fm["disambiguation"] = disambiguation
    if org is not None:
        fm["org"] = org
    if role is not None:
        fm["role"] = role
    if relationship is not None:
        fm["relationship"] = relationship
    if identity_verified_as_of is not None:
        fm["identity_verified_as_of"] = identity_verified_as_of
    if last_contact_at is not None:
        fm["last_contact_at"] = last_contact_at
    if tags is not None:
        fm["tags"] = tags
    target = memory_home / "people" / f"{person_id}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_new_card(fm, body), encoding="utf-8", newline="\n")
    return target


# ---------------------------------------------------------------------------
# extract_people_refs (cards.py)
# ---------------------------------------------------------------------------


def test_extract_people_refs_fence_aware_and_deduplicated() -> None:
    assert PERSON_ID_RE is PEOPLE_PERSON_ID_RE
    assert VALID_PERSON_STATUSES == frozenset({"unverified", "verified", "inactive"})

    body = (
        "Met [[p_1111aaaa]] and [[p_2222bbbb|Jordan]] today.\n"
        "See [[p_3333cccc#Background]] and [[p_4444dddd#Notes|Alias]].\n"
        "Duplicate [[p_1111aaaa]] and card ref [[m_1234abcd]] and invalid [[p_zzzz]].\n"
        "```markdown\n"
        "Ignored inside backtick fence: [[p_deadbeef]]\n"
        "```\n"
        "~~~\n"
        "Ignored inside tilde fence: [[p_cafebabe|Nope]]\n"
        "~~~\n"
        "After fence: [[p_5555eeee]]\n"
    )
    fm = {
        "people": ["p_0000ffff", "p_2222bbbb", "not_a_person", "p_0000ffff"],
    }

    refs = extract_people_refs(body, fm)
    assert refs == [
        "p_0000ffff",
        "p_2222bbbb",
        "p_1111aaaa",
        "p_3333cccc",
        "p_4444dddd",
        "p_5555eeee",
    ]
    assert extract_people_refs("No refs here", None) == []


# ---------------------------------------------------------------------------
# PeopleStore CRUD, gates, validation, secret scan, trash
# ---------------------------------------------------------------------------


def test_people_crud_lifecycle_and_trash_metadata(tmp_path: Path) -> None:
    cfg = _make_config(
        tmp_path,
        allowed_extra_fields=("relation_tier", "our_owner"),
    )
    store = PeopleStore(cfg, host_approval_verified=True)

    # Create
    created = store.write_person(
        "create",
        changes={
            "name": "Alex Chen",
            "aliases": ["AC", "Alex"],
            "disambiguation": "Platform Infra",
            "org": "Acme Corp",
            "role": "Staff Engineer",
            "relationship": "partner",
            "identity_verified_as_of": "2026-12-01",
            "last_contact_at": "2026-12-20",
            "tags": ["infra", "core"],
            "relation_tier": "tier1",
            "body": "# Background\nInitial collaboration notes.\n",
        },
        summary="Create Alex Chen profile",
        evidence="User introduced Alex Chen in planning call.",
    )
    assert created["status"] == "created"
    assert created["layer"] == "people"
    pid = created["id"]
    assert PERSON_ID_RE.fullmatch(pid)

    pfile = cfg.memory_home / "people" / f"{pid}.md"
    assert pfile.is_file()
    raw = pfile.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")

    loaded = load_person_card(cfg.memory_home / "people", pfile)
    assert isinstance(loaded, PersonCard)
    assert loaded.id == pid
    assert loaded.name == "Alex Chen"
    assert loaded.status == "unverified"
    assert loaded.visibility == "private"
    assert loaded.aliases == ("AC", "Alex")
    assert loaded.org == "Acme Corp"
    assert loaded.role == "Staff Engineer"
    assert loaded.frontmatter.get("relation_tier") == "tier1"

    # Update using replace + status change
    updated = store.write_person(
        "update",
        person_id=pid,
        base_version=created["version"],
        changes={
            "status": "verified",
            "visibility": "shareable",
            "replace": {
                "before": "Initial collaboration notes.",
                "after": "Verified architecture review partner.",
            },
        },
        summary="Verify Alex Chen role",
        evidence="Confirmed role in architecture review.",
    )
    assert updated["status"] == "updated"
    assert updated["version"] != created["version"]
    backups = list((cfg.memory_home / "private" / "backups").glob("*.md"))
    assert len(backups) >= 1

    # Stale base_version -> VERSION_CONFLICT
    with pytest.raises(MemDockError) as exc_conflict:
        store.write_person(
            "update",
            person_id=pid,
            base_version=created["version"],
            changes={"role": "Principal Engineer"},
            summary="Stale update",
            evidence="Stale evidence",
        )
    assert exc_conflict.value.code == ErrorCode.VERSION_CONFLICT

    # Replace not unique -> REPLACE_NOT_UNIQUE
    with pytest.raises(MemDockError) as exc_rep:
        store.write_person(
            "update",
            person_id=pid,
            base_version=updated["version"],
            changes={"replace": {"before": "NONEXISTENT_TEXT", "after": "X"}},
            summary="Bad replace",
            evidence="Bad replace evidence",
        )
    assert exc_rep.value.code == ErrorCode.REPLACE_NOT_UNIQUE

    # Unchanged update short-circuits cleanly
    unchanged = store.write_person(
        "update",
        person_id=pid,
        base_version=updated["version"],
        changes={"status": "verified"},
        summary="No-op status update",
        evidence="Already verified.",
    )
    assert unchanged["status"] == "unchanged"
    assert unchanged["version"] == updated["version"]

    # Delete -> moves to private/trash/<ts>_<rand4>_people_<pid>.md + .meta.json
    deleted = store.write_person(
        "delete",
        person_id=pid,
        base_version=updated["version"],
        summary="Remove obsolete contact",
        evidence="User requested deletion.",
    )
    assert deleted == {
        "status": "deleted",
        "id": pid,
        "layer": "people",
        "recoverable": True,
    }
    assert not pfile.exists()
    assert store.resolve(pid) is None

    trash_dir = cfg.memory_home / "private" / "trash"
    trashed_mds = list(trash_dir.glob(f"*_people_{pid}.md"))
    assert len(trashed_mds) == 1
    assert re.fullmatch(
        rf"\d{{8}}T\d{{6}}_\d{{6}}Z_[0-9a-f]{{4}}_people_{re.escape(pid)}\.md",
        trashed_mds[0].name,
    )
    meta_path = trashed_mds[0].with_suffix(".meta.json")
    assert meta_path.is_file()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["entity_kind"] == "people"
    assert meta["card_id"] == pid
    assert meta["rel_path"] == f"{pid}.md"
    assert meta["layer"] == "people"
    assert meta["summary"] == "Remove obsolete contact"
    assert meta["evidence"] == "User requested deletion."
    assert isinstance(meta["deleted_at"], str) and meta["deleted_at"]


def test_people_write_validation_gates_and_secret_scan(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    store = PeopleStore(cfg, host_approval_verified=True)

    # Reject 'title' with exact guidance message
    with pytest.raises(MemDockError) as exc_title:
        store.write_person(
            "create",
            changes={"title": "Wrong Field"},
            summary="Try title",
            evidence="Test",
        )
    assert exc_title.value.code == ErrorCode.INVALID_ARGUMENT
    assert exc_title.value.message == "Use 'name' instead of 'title' for people cards."

    # Reject forbidden system & import fields
    for forbidden in (
        "id",
        "updated",
        "version",
        "related_cards",
        "imported_from",
        "imported_source_hash",
    ):
        with pytest.raises(MemDockError) as exc_forb:
            store.write_person(
                "create",
                changes={"name": "Alex", forbidden: "x"},
                summary="Try forbidden",
                evidence="Test",
            )
        assert exc_forb.value.code == ErrorCode.INVALID_ARGUMENT

    # Reject create with non-empty person_id
    with pytest.raises(MemDockError) as exc_pid:
        store.write_person(
            "create",
            person_id="p_12345678",
            changes={"name": "Alex"},
            summary="Try explicit id",
            evidence="Test",
        )
    assert exc_pid.value.code == ErrorCode.INVALID_ARGUMENT

    # Reject missing summary/evidence
    with pytest.raises(MemDockError) as exc_sum:
        store.write_person("create", changes={"name": "Alex"}, summary="", evidence="ok")
    assert exc_sum.value.code == ErrorCode.INVALID_ARGUMENT

    # Reject invalid status / date / unknown extra field
    with pytest.raises(MemDockError) as exc_status:
        store.write_person(
            "create",
            changes={"name": "Alex", "status": "active"},
            summary="Bad status",
            evidence="Test",
        )
    assert exc_status.value.code == ErrorCode.INVALID_ARGUMENT

    with pytest.raises(MemDockError) as exc_date:
        store.write_person(
            "create",
            changes={"name": "Alex", "identity_verified_as_of": "2026-99-99"},
            summary="Bad date",
            evidence="Test",
        )
    assert exc_date.value.code == ErrorCode.INVALID_ARGUMENT

    with pytest.raises(MemDockError) as exc_extra:
        store.write_person(
            "create",
            changes={"name": "Alex", "unlisted_field": "val"},
            summary="Bad extra",
            evidence="Test",
        )
    assert exc_extra.value.code == ErrorCode.INVALID_ARGUMENT

    # Secret scan fail-closed with zero secret echo, even inside <private> and code block
    fake_secret = "ghp_" + "A1" * 18
    with pytest.raises(MemDockError) as exc_sec:
        store.write_person(
            "create",
            changes={
                "name": "Alex",
                "body": f"<private>\n```\ntoken = {fake_secret}\n```\n</private>\n",
            },
            summary="Try secret",
            evidence="Test",
        )
    assert exc_sec.value.code == ErrorCode.SECRET_DETECTED
    assert fake_secret not in exc_sec.value.message
    assert not list((cfg.memory_home / "people").glob("*.md"))
    assert not list((cfg.memory_home / "private" / "backups").glob("*.md"))

    # Gates: extra_writable_gate=False -> READ_ONLY
    with pytest.raises(MemDockError) as exc_gate:
        store.write_person(
            "create",
            changes={"name": "Alex"},
            summary="Gate blocked",
            evidence="Test",
            extra_writable_gate=False,
        )
    assert exc_gate.value.code == ErrorCode.READ_ONLY

    # Gates: config.is_people_writable() == False -> READ_ONLY
    ro_cfg = _make_config(tmp_path / "ro", people_read_only=True)
    ro_store = PeopleStore(ro_cfg, host_approval_verified=True)
    with pytest.raises(MemDockError) as exc_ro:
        ro_store.write_person(
            "create",
            changes={"name": "Alex"},
            summary="RO blocked",
            evidence="Test",
        )
    assert exc_ro.value.code == ErrorCode.READ_ONLY

    # Gates: host_approval_verified=False -> APPROVAL_UNVERIFIED
    unapproved = PeopleStore(cfg, host_approval_verified=False)
    with pytest.raises(MemDockError) as exc_app:
        unapproved.write_person(
            "create",
            changes={"name": "Alex"},
            summary="No approval",
            evidence="Test",
        )
    assert exc_app.value.code == ErrorCode.APPROVAL_UNVERIFIED

    # Gates: FROZEN sentinel -> FROZEN
    frozen_path = cfg.memory_home / "private" / "locks" / "FROZEN"
    frozen_path.parent.mkdir(parents=True, exist_ok=True)
    frozen_path.write_text("frozen for test\n", encoding="utf-8")
    with pytest.raises(MemDockError) as exc_frz:
        store.write_person(
            "create",
            changes={"name": "Alex"},
            summary="Frozen",
            evidence="Test",
        )
    assert exc_frz.value.code == ErrorCode.FROZEN


# ---------------------------------------------------------------------------
# PeopleStore.search: 8-key schema, weights, filters, inactive, redaction
# ---------------------------------------------------------------------------


def test_people_search_schema_ranking_filters_and_redaction(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    fake_secret = "ghp_" + "B2" * 18

    _write_raw_person(
        cfg.memory_home,
        "p_00000001",
        name="Jordan Lin",
        status="verified",
        org="Acme Corp",
        role="Architect",
        identity_verified_as_of="2026-12-10",
        updated="2026-12-15",
        tags=["cloud"],
        body=f"Public summary.\n<private>Top secret judgment</private>\nLeak: {fake_secret}\n",
    )
    _write_raw_person(
        cfg.memory_home,
        "p_00000002",
        name="Morgan Wu",
        aliases=["Jordy", "Lin-Alias"],
        status="unverified",
        org="Beta Labs",
        role="PM",
        updated="2026-12-22",
        tags=["product"],
        body="Works on roadmap.",
    )
    _write_raw_person(
        cfg.memory_home,
        "p_00000003",
        name="Taylor Park",
        status="verified",
        disambiguation="Met via Jordan referral",
        org="Acme Corp",
        updated="2026-12-21",
        body="Collaboration history.",
    )
    _write_raw_person(
        cfg.memory_home,
        "p_00000004",
        name="Jordan Old",
        status="inactive",
        org="Legacy Inc",
        role="Advisor",
        updated="2026-12-25",
        body="Former contact.",
    )
    _write_raw_person(
        cfg.memory_home,
        "p_00000005",
        name="Casey Zhao",
        status="verified",
        updated="2026-12-10",
        body="Mentioned Jordan in meeting notes.",
    )

    store = PeopleStore(cfg)

    # Empty query: excludes inactive, sorts verified before unverified, then updated desc, id asc
    empty_page = store.search(query=None, limit=10)
    ids = [item.id for item in empty_page.items]
    assert "p_00000004" not in ids
    assert ids == ["p_00000003", "p_00000001", "p_00000005", "p_00000002"]

    # Strict 8-key schema & title formatting & snippet redaction
    by_id = {item.id: item.to_dict() for item in empty_page.items}
    expected_keys = {
        "id",
        "layer",
        "title",
        "status_summary",
        "business_fact_as_of",
        "updated",
        "version",
        "snippet",
    }
    for entry_dict in by_id.values():
        assert set(entry_dict.keys()) == expected_keys
        assert entry_dict["layer"] == "people"

    assert by_id["p_00000001"]["title"] == "Jordan Lin（Acme Corp｜Architect）"
    assert by_id["p_00000003"]["title"] == "Taylor Park（Acme Corp）"
    assert by_id["p_00000005"]["title"] == "Casey Zhao"
    assert by_id["p_00000001"]["status_summary"] == "verified"
    assert by_id["p_00000001"]["business_fact_as_of"] == "2026-12-10"
    assert "Top secret judgment" not in by_id["p_00000001"]["snippet"]
    assert fake_secret not in by_id["p_00000001"]["snippet"]

    # Keyword query without status: includes inactive with penalty (active name match > inactive name match)
    kw_page = store.search(query="Jordan", limit=10)
    kw_ids = [item.id for item in kw_page.items]
    assert "p_00000004" in kw_ids
    assert kw_ids.index("p_00000001") < kw_ids.index("p_00000004")
    # Disambiguation match (180) > body-only match (50)
    assert kw_ids.index("p_00000003") < kw_ids.index("p_00000005")

    # Alias match beats body match (320 > 50)
    alias_page = store.search(query="Jordy", limit=5)
    assert [item.id for item in alias_page.items] == ["p_00000002"]

    # Explicit status:inactive returns inactive contact; status:active must NOT match inactive
    inactive_page = store.search(query="status:inactive", limit=5)
    assert [item.id for item in inactive_page.items] == ["p_00000004"]
    assert store.search(query="status:active", limit=5).items == []

    # Prefix filters org:, role:, tag:
    org_page = store.search(query="org:acme role:architect tag:cloud", limit=5)
    assert [item.id for item in org_page.items] == ["p_00000001"]

    # Pagination
    p1 = store.search(query=None, limit=2)
    assert len(p1.items) == 2
    assert p1.next_cursor == "offset:2"
    p2 = store.search(query=None, limit=2, cursor=p1.next_cursor)
    assert len(p2.items) == 2
    assert p2.next_cursor is None
    assert [i.id for i in p1.items] + [i.id for i in p2.items] == ids


# ---------------------------------------------------------------------------
# PeopleStore.read_person: modes, budget, isolation, backlinks, tolerance
# ---------------------------------------------------------------------------


def test_read_person_modes_budget_isolation_and_related_people(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path, spaces=("work", "secret"))
    pid_a = "p_aaaa0001"
    pid_b = "p_bbbb0002"
    pid_c = "p_cccc0003"

    long_body = (
        "# Overview\n"
        f"Collaborates with [[{pid_b}]] and self [[{pid_a}]] and missing [[p_99999999]].\n"
        "<private>\nPrivate judgment line.\n</private>\n"
        "# Detailed Log\n"
        + ("Detailed entry line.\n" * 40)
    )
    _write_raw_person(
        cfg.memory_home,
        pid_a,
        name="Alex Chen",
        status="verified",
        org="Acme Corp",
        role="Lead",
        body=long_body,
    )
    _write_raw_person(cfg.memory_home, pid_b, name="Jordan Lin", body="Peer contact.\n")
    _write_raw_person(
        cfg.memory_home,
        pid_c,
        name="Morgan Wu",
        body=f"Introduced by [[{pid_a}|Alex]].\n",
    )

    # Space 'work': 21 matching cards (20 active + 1 inactive) to verify cap=20, total=21, active-first sorting
    _write_space_card(
        cfg,
        "work",
        "L0",
        "m_00000000",
        title="Closed Task",
        lifecycle="closed",
        updated="2026-12-30",
        people=[pid_a],
    )
    for i in range(1, 21):
        cid = f"m_{i:08x}"
        day = f"2026-12-{(i % 28) + 1:02d}"
        if i % 2 == 0:
            _write_space_card(
                cfg,
                "work",
                "L1",
                cid,
                title=f"Fact {i}",
                updated=day,
                business_fact_as_of=day,
                people=[pid_a],
            )
        else:
            _write_space_card(
                cfg,
                "work",
                "L0",
                cid,
                title=f"Task {i}",
                updated=day,
                body=f"Follow up with [[{pid_a}|Alex]].\n",
            )
    # Card in 'work' with ONLY fenced mention -> must NOT match
    _write_space_card(
        cfg,
        "work",
        "L1",
        "m_fenced01",
        title="Code Example",
        updated="2026-12-29",
        body=f"```\n[[{pid_a}]]\n```\n",
    )
    # Card in unauthorized space 'secret' -> MUST NEVER leak when allowed_spaces=("work",)
    _write_space_card(
        cfg,
        "secret",
        "L0",
        "m_sec00001",
        title="Confidential Secret Deal",
        updated="2026-12-31",
        people=[pid_a],
    )

    store = PeopleStore(cfg)
    idx_backend = ScanIndexBackend(cfg.memory_home, config=cfg)

    # 1. Default outline when body exceeds short_card_chars
    outline_res = store.read_person(
        pid_a,
        allowed_spaces=("work",),
        include_space_id=False,
        index_backend=idx_backend,
        short_card_chars=100,
        full_budget_chars=300,
    )
    assert outline_res["mode_used"] == "outline"
    assert outline_res["budget_exceeded"] is False
    assert outline_res["visibility"] == "private"
    assert outline_res["has_private_blocks"] is True
    assert outline_res["private_line_ranges"] == [[3, 5]]
    assert outline_res["data_boundary_notice"] == DATA_BOUNDARY_NOTICE
    assert outline_res["related_cards_total"] == 21
    assert len(outline_res["related_cards"]) == 20
    # Strict cross-space isolation: secret card absent & not counted
    assert all("secret" not in item["id"] for item in outline_res["related_cards"])
    assert all("space_id" not in item for item in outline_res["related_cards"])
    # Inactive card (m_00000000) ranked last (pushed out of top 20 by 20 active cards)
    assert all(item["id"] != "m_00000000" for item in outline_res["related_cards"])
    assert outline_res["related_people"] == [pid_b, pid_c]

    # 2. Explicit full over full_budget_chars degrades safely to outline
    degraded = store.read_person(
        pid_a,
        allowed_spaces=("work",),
        mode="full",
        include_space_id=True,
        index_backend=idx_backend,
        short_card_chars=100,
        full_budget_chars=300,
    )
    assert degraded["mode_used"] == "outline"
    assert degraded["budget_exceeded"] is True
    assert degraded["related_cards_total"] == 21
    assert degraded["related_cards"][0]["space_id"] == "work"
    assert degraded["related_cards"][0]["id"].startswith("work/m_")

    # 3. Section mode returns related_cards, related_cards_total, related_people too
    sec_res = store.read_person(
        pid_a,
        allowed_spaces=("work", "secret"),
        mode="section",
        section="sec_0",
        include_space_id=True,
        index_backend=idx_backend,
        short_card_chars=100,
        full_budget_chars=300,
    )
    assert sec_res["mode_used"] == "section"
    assert sec_res["section"]["section_id"] == "sec_0"
    assert sec_res["section"]["has_private_blocks"] is True
    assert sec_res["related_cards_total"] == 22
    assert sec_res["related_cards"][0]["id"] == "secret/m_sec00001"
    assert sec_res["related_cards"][0]["space_id"] == "secret"
    assert sec_res["related_people"] == [pid_b, pid_c]

    # 4. Full mode when within budget
    full_res = store.read_person(
        pid_a,
        allowed_spaces=("work",),
        mode="full",
        include_space_id=False,
        short_card_chars=5000,
        full_budget_chars=12000,
    )
    assert full_res["mode_used"] == "full"
    assert full_res["line_count"] > 10
    assert full_res["content"] == long_body
    assert full_res["related_cards_total"] == 21
    assert full_res["related_people"] == [pid_b, pid_c]


def test_corrupt_single_file_tolerance_in_people_and_backlinks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = _make_config(tmp_path, spaces=("work",))
    pid = "p_1234abcd"
    _write_raw_person(cfg.memory_home, pid, name="Alex Chen", status="verified")

    # Write a corrupt non-UTF-8 person card and a missing-id person card
    (cfg.memory_home / "people" / "p_badutf8.md").write_bytes(b"\xff\xfe\x00\x01")
    (cfg.memory_home / "people" / "p_noid.md").write_text(
        "No frontmatter here.\n", encoding="utf-8"
    )

    # Write one valid card and one corrupt non-UTF-8 card in 'work' space
    _write_space_card(
        cfg,
        "work",
        "L0",
        "m_good0001",
        title="Healthy Work Card",
        people=[pid],
    )
    (cfg.memory_home / "spaces" / "work" / "L1" / "m_corrupt.md").write_bytes(
        b"\xff\xfeinvalid"
    )

    store = PeopleStore(cfg)
    people = store.list_all_people(tolerant=True)
    assert [p.id for p in people] == [pid]
    captured = capsys.readouterr()
    assert "[WARN]" in captured.err

    # Strict mode (tolerant=False) raises on corrupt person card
    with pytest.raises(MemDockError) as exc_strict:
        store.list_all_people(tolerant=False)
    assert exc_strict.value.code == ErrorCode.INVALID_ARGUMENT

    # Backlink scan tolerates corrupt single card both with and without ScanIndexBackend
    idx = ScanIndexBackend(cfg.memory_home, config=cfg)
    res_with_idx = store.read_person(
        pid, allowed_spaces=("work",), index_backend=idx
    )
    assert res_with_idx["related_cards_total"] == 1
    assert [c["id"] for c in res_with_idx["related_cards"]] == ["m_good0001"]
    captured2 = capsys.readouterr()
    assert "[WARN]" in captured2.err

    res_no_idx = store.read_person(
        pid, allowed_spaces=("work",), index_backend=None
    )
    assert res_no_idx["related_cards_total"] == 1
    assert [c["id"] for c in res_no_idx["related_cards"]] == ["m_good0001"]


# ---------------------------------------------------------------------------
# DigestStore (Task 3)
# ---------------------------------------------------------------------------


def _write_raw_digest(
    memory_home: Path,
    digest_id: str,
    *,
    title: str,
    digest_kind: str = "active",
    period: str | None = None,
    covered_spaces: list[str] | None = None,
    business_fact_as_of: str | None = None,
    visibility: str = "private",
    tags: list[str] | None = None,
    updated: str = "2026-12-20",
    body: str = "",
) -> Path:
    fm: dict[str, object] = {
        "id": digest_id,
        "title": title,
        "digest_kind": digest_kind,
        "visibility": visibility,
        "updated": updated,
    }
    if period is not None:
        fm["period"] = period
    if covered_spaces is not None:
        fm["covered_spaces"] = covered_spaces
    if business_fact_as_of is not None:
        fm["business_fact_as_of"] = business_fact_as_of
    if tags is not None:
        fm["tags"] = tags
    target = memory_home / "user" / "digest" / f"{digest_id}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_new_card(fm, body), encoding="utf-8", newline="\n")
    return target


def test_digest_crud_lifecycle_and_trash_metadata(tmp_path: Path) -> None:
    assert VALID_DIGEST_KINDS == frozenset({"active", "periodic"})
    cfg = _make_config(tmp_path)
    store = DigestStore(cfg, host_approval_verified=True)

    # Create
    created = store.write_digest(
        "create",
        changes={
            "title": "Global Active Overview",
            "covered_spaces": ["work", "personal"],
            "business_fact_as_of": "2026-12-25",
            "tags": ["weekly", "hub"],
            "body": "# Priorities\nShip V1.7 M1 digest store.\n",
        },
        summary="Create initial global active digest",
        evidence="Consolidated active priorities across spaces.",
    )
    assert created["status"] == "created"
    assert created["layer"] == "digest"
    did = created["id"]
    assert DIGEST_ID_RE.fullmatch(did)

    dfile = cfg.memory_home / "user" / "digest" / f"{did}.md"
    assert dfile.is_file()
    raw = dfile.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")

    loaded = load_digest_card(cfg.memory_home / "user" / "digest", dfile)
    assert isinstance(loaded, DigestCard)
    assert loaded.id == did
    assert loaded.title == "Global Active Overview"
    assert loaded.digest_kind == "active"
    assert loaded.visibility == "private"
    assert loaded.covered_spaces == ("work", "personal")
    assert loaded.business_fact_as_of == "2026-12-25"
    assert loaded.tags == ("weekly", "hub")

    # Update via replace + metadata change
    updated = store.write_digest(
        "update",
        digest_id=did,
        base_version=created["version"],
        changes={
            "digest_kind": "periodic",
            "period": "2026-W52",
            "visibility": "shareable",
            "replace": {
                "before": "Ship V1.7 M1 digest store.",
                "after": "Shipped V1.7 M1 digest store and verified tests.",
            },
        },
        summary="Archive weekly digest",
        evidence="Week 52 milestone wrapped up.",
    )
    assert updated["status"] == "updated"
    assert updated["version"] != created["version"]
    backups = list((cfg.memory_home / "private" / "backups").glob("*.md"))
    assert len(backups) >= 1

    # Stale base_version -> VERSION_CONFLICT
    with pytest.raises(MemDockError) as exc_conflict:
        store.write_digest(
            "update",
            digest_id=did,
            base_version=created["version"],
            changes={"title": "Stale Title"},
            summary="Stale update",
            evidence="Stale evidence",
        )
    assert exc_conflict.value.code == ErrorCode.VERSION_CONFLICT

    # Replace not unique -> REPLACE_NOT_UNIQUE
    with pytest.raises(MemDockError) as exc_rep:
        store.write_digest(
            "update",
            digest_id=did,
            base_version=updated["version"],
            changes={"replace": {"before": "DOES_NOT_EXIST", "after": "X"}},
            summary="Bad replace",
            evidence="Bad replace evidence",
        )
    assert exc_rep.value.code == ErrorCode.REPLACE_NOT_UNIQUE

    # Unchanged update short-circuits cleanly
    unchanged = store.write_digest(
        "update",
        digest_id=did,
        base_version=updated["version"],
        changes={"digest_kind": "periodic"},
        summary="No-op digest_kind update",
        evidence="Already periodic.",
    )
    assert unchanged["status"] == "unchanged"
    assert unchanged["version"] == updated["version"]

    # Delete -> private/trash/<ts>_<rand4>_digest_<did>.md + .meta.json
    deleted = store.write_digest(
        "delete",
        digest_id=did,
        base_version=updated["version"],
        summary="Remove superseded weekly digest",
        evidence="User requested cleanup.",
    )
    assert deleted == {
        "status": "deleted",
        "id": did,
        "layer": "digest",
        "recoverable": True,
    }
    assert not dfile.exists()
    assert store.resolve(did) is None

    trash_dir = cfg.memory_home / "private" / "trash"
    trashed_mds = list(trash_dir.glob(f"*_digest_{did}.md"))
    assert len(trashed_mds) == 1
    assert re.fullmatch(
        rf"\d{{8}}T\d{{6}}_\d{{6}}Z_[0-9a-f]{{4}}_digest_{re.escape(did)}\.md",
        trashed_mds[0].name,
    )
    meta_path = trashed_mds[0].with_suffix(".meta.json")
    assert meta_path.is_file()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["entity_kind"] == "digest"
    assert meta["card_id"] == did
    assert meta["rel_path"] == f"{did}.md"
    assert meta["layer"] == "digest"
    assert meta["summary"] == "Remove superseded weekly digest"
    assert meta["evidence"] == "User requested cleanup."
    assert isinstance(meta["deleted_at"], str) and meta["deleted_at"]


def test_digest_write_validation_gates_and_secret_scan(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    store = DigestStore(cfg, host_approval_verified=True)

    # Reject unknown field & forbidden fields
    for bad_field in (
        "unknown_extra",
        "id",
        "updated",
        "version",
        "related_cards",
        "imported_from",
        "imported_source_hash",
    ):
        with pytest.raises(MemDockError) as exc_field:
            store.write_digest(
                "create",
                changes={"title": "Test", bad_field: "val"},
                summary="Try forbidden/unknown",
                evidence="Test",
            )
        assert exc_field.value.code == ErrorCode.INVALID_ARGUMENT

    # Reject create with non-empty digest_id or missing title
    with pytest.raises(MemDockError) as exc_did:
        store.write_digest(
            "create",
            digest_id="d_12345678",
            changes={"title": "Explicit ID"},
            summary="Try explicit id",
            evidence="Test",
        )
    assert exc_did.value.code == ErrorCode.INVALID_ARGUMENT

    with pytest.raises(MemDockError) as exc_title:
        store.write_digest(
            "create",
            changes={"body": "Missing title"},
            summary="Try missing title",
            evidence="Test",
        )
    assert exc_title.value.code == ErrorCode.INVALID_ARGUMENT

    # Reject missing summary / evidence
    with pytest.raises(MemDockError) as exc_sum:
        store.write_digest(
            "create",
            changes={"title": "Valid"},
            summary="  ",
            evidence="ok",
        )
    assert exc_sum.value.code == ErrorCode.INVALID_ARGUMENT

    # Reject invalid digest_kind / visibility / business_fact_as_of / covered_spaces
    with pytest.raises(MemDockError) as exc_kind:
        store.write_digest(
            "create",
            changes={"title": "Valid", "digest_kind": "daily"},
            summary="Bad kind",
            evidence="Test",
        )
    assert exc_kind.value.code == ErrorCode.INVALID_ARGUMENT

    with pytest.raises(MemDockError) as exc_vis:
        store.write_digest(
            "create",
            changes={"title": "Valid", "visibility": "public"},
            summary="Bad vis",
            evidence="Test",
        )
    assert exc_vis.value.code == ErrorCode.INVALID_ARGUMENT

    with pytest.raises(MemDockError) as exc_date:
        store.write_digest(
            "create",
            changes={"title": "Valid", "business_fact_as_of": "2026-02-30"},
            summary="Bad date",
            evidence="Test",
        )
    assert exc_date.value.code == ErrorCode.INVALID_ARGUMENT

    with pytest.raises(MemDockError) as exc_spaces:
        store.write_digest(
            "create",
            changes={"title": "Valid", "covered_spaces": "work"},
            summary="Bad covered_spaces",
            evidence="Test",
        )
    assert exc_spaces.value.code == ErrorCode.INVALID_ARGUMENT

    # Secret scan fail-closed with zero echo, including inside <private> and code blocks
    fake_secret = "ghp_" + "D4" * 18
    with pytest.raises(MemDockError) as exc_sec:
        store.write_digest(
            "create",
            changes={
                "title": "Secret Digest",
                "body": f"<private>\n```\ntoken = {fake_secret}\n```\n</private>\n",
            },
            summary="Try secret",
            evidence="Test",
        )
    assert exc_sec.value.code == ErrorCode.SECRET_DETECTED
    assert fake_secret not in exc_sec.value.message
    assert not list((cfg.memory_home / "user" / "digest").glob("*.md"))
    assert not list((cfg.memory_home / "private" / "backups").glob("*.md"))

    # Gates: digest_read_only=True -> READ_ONLY
    ro_cfg = _make_config(tmp_path / "ro_digest", digest_read_only=True)
    ro_store = DigestStore(ro_cfg, host_approval_verified=True)
    with pytest.raises(MemDockError) as exc_ro:
        ro_store.write_digest(
            "create",
            changes={"title": "Blocked"},
            summary="RO blocked",
            evidence="Test",
        )
    assert exc_ro.value.code == ErrorCode.READ_ONLY

    # Gates: global_read_only=True -> READ_ONLY
    gro_cfg = _make_config(tmp_path / "ro_global", global_read_only=True)
    gro_store = DigestStore(gro_cfg, host_approval_verified=True)
    with pytest.raises(MemDockError) as exc_gro:
        gro_store.write_digest(
            "create",
            changes={"title": "Blocked"},
            summary="Global RO blocked",
            evidence="Test",
        )
    assert exc_gro.value.code == ErrorCode.READ_ONLY

    # Gates: host_approval_verified=False -> APPROVAL_UNVERIFIED
    unapproved = DigestStore(cfg, host_approval_verified=False)
    with pytest.raises(MemDockError) as exc_app:
        unapproved.write_digest(
            "create",
            changes={"title": "Unapproved"},
            summary="No approval",
            evidence="Test",
        )
    assert exc_app.value.code == ErrorCode.APPROVAL_UNVERIFIED

    # Gates: FROZEN sentinel -> FROZEN
    frozen_path = cfg.memory_home / "private" / "locks" / "FROZEN"
    frozen_path.parent.mkdir(parents=True, exist_ok=True)
    frozen_path.write_text("frozen for digest test\n", encoding="utf-8")
    with pytest.raises(MemDockError) as exc_frz:
        store.write_digest(
            "create",
            changes={"title": "Frozen"},
            summary="Frozen",
            evidence="Test",
        )
    assert exc_frz.value.code == ErrorCode.FROZEN


def test_digest_search_latest_active_and_redaction(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    store = DigestStore(cfg)

    # Empty store returns None for get_latest_active_entry and empty search
    assert store.get_latest_active_entry() is None
    assert store.search().items == []

    fake_secret = "ghp_" + "E5" * 18

    # Periodic cards only first -> get_latest_active_entry falls back to latest periodic
    _write_raw_digest(
        cfg.memory_home,
        "d_00000001",
        title="Weekly W50",
        digest_kind="periodic",
        period="2026-W50",
        covered_spaces=["work"],
        business_fact_as_of="2026-12-13",
        tags=["weekly"],
        updated="2026-12-13",
        body="Wrapped up sprint 50.",
    )
    _write_raw_digest(
        cfg.memory_home,
        "d_00000002",
        title="Weekly W51",
        digest_kind="periodic",
        period="2026-W51",
        covered_spaces=["work", "personal"],
        business_fact_as_of="2026-12-20",
        tags=["weekly", "review"],
        updated="2026-12-20",
        body="Wrapped up sprint 51.",
    )
    fallback_entry = store.get_latest_active_entry()
    assert fallback_entry is not None
    assert fallback_entry.id == "d_00000002"
    assert fallback_entry.layer == "digest"
    assert fallback_entry.status_summary == "periodic"

    # Add two active cards (same updated date -> id desc wins)
    _write_raw_digest(
        cfg.memory_home,
        "d_00000003",
        title="Active Hub A",
        digest_kind="active",
        covered_spaces=["work"],
        business_fact_as_of="2026-12-22",
        tags=["hub"],
        updated="2026-12-22",
        body=f"Public status.\n<private>Hidden note</private>\nToken: {fake_secret}\n",
    )
    _write_raw_digest(
        cfg.memory_home,
        "d_00000004",
        title="Active Hub B",
        digest_kind="active",
        covered_spaces=["work", "secret"],
        business_fact_as_of="2026-12-22",
        tags=["hub", "priority"],
        updated="2026-12-22",
        body="Active milestone focus on M1.",
    )

    latest_active = store.get_latest_active_entry()
    assert latest_active is not None
    assert latest_active.id == "d_00000004"
    assert latest_active.status_summary == "active"

    # Empty query: active first, then updated desc, then id desc
    page = store.search(query=None, limit=10)
    assert [item.id for item in page.items] == [
        "d_00000004",
        "d_00000003",
        "d_00000002",
        "d_00000001",
    ]
    expected_keys = {
        "id",
        "layer",
        "title",
        "status_summary",
        "business_fact_as_of",
        "updated",
        "version",
        "snippet",
    }
    by_id = {item.id: item.to_dict() for item in page.items}
    for entry_dict in by_id.values():
        assert set(entry_dict.keys()) == expected_keys
        assert entry_dict["layer"] == "digest"
    assert "Hidden note" not in by_id["d_00000003"]["snippet"]
    assert fake_secret not in by_id["d_00000003"]["snippet"]

    # Filters: tag:, kind:, status:
    assert [i.id for i in store.search("kind:periodic tag:review").items] == [
        "d_00000002"
    ]
    assert [i.id for i in store.search("status:active tag:priority").items] == [
        "d_00000004"
    ]
    assert [i.id for i in store.search("milestone").items] == ["d_00000004"]

    # Pagination
    p1 = store.search(limit=2)
    assert [i.id for i in p1.items] == ["d_00000004", "d_00000003"]
    assert p1.next_cursor == "offset:2"
    p2 = store.search(limit=2, cursor=p1.next_cursor)
    assert [i.id for i in p2.items] == ["d_00000002", "d_00000001"]
    assert p2.next_cursor is None


def test_read_digest_modes_budget_and_tolerance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = _make_config(tmp_path)
    did = "d_aaaa0001"
    long_body = (
        "# Executive Summary\n"
        "Cross-space focus.\n"
        "<private>\nPersonal reflection.\n</private>\n"
        "# Detailed Timeline\n"
        + ("Timeline detail line.\n" * 40)
    )
    _write_raw_digest(
        cfg.memory_home,
        did,
        title="2026 Year-End Digest",
        digest_kind="periodic",
        period="2026-12",
        covered_spaces=["work", "personal"],
        business_fact_as_of="2026-12-25",
        visibility="private",
        tags=["year-end"],
        updated="2026-12-25",
        body=long_body,
    )

    # Corrupt file should be skipped with [WARN] when tolerant=True
    (cfg.memory_home / "user" / "digest" / "d_badutf8.md").write_bytes(
        b"\xff\xfe\x00\x01"
    )
    (cfg.memory_home / "user" / "digest" / "d_nofm.md").write_text(
        "No frontmatter.\n", encoding="utf-8"
    )

    store = DigestStore(cfg)
    digests = store.list_all_digests(tolerant=True)
    assert [d.id for d in digests] == [did]
    captured = capsys.readouterr()
    assert "[WARN]" in captured.err

    with pytest.raises(MemDockError) as exc_strict:
        store.list_all_digests(tolerant=False)
    assert exc_strict.value.code == ErrorCode.INVALID_ARGUMENT

    # 1. Default outline when body exceeds short_card_chars
    outline_res = store.read_digest(
        did,
        short_card_chars=100,
        full_budget_chars=300,
    )
    assert outline_res["id"] == did
    assert outline_res["layer"] == "digest"
    assert outline_res["digest_kind"] == "periodic"
    assert outline_res["period"] == "2026-12"
    assert outline_res["covered_spaces"] == ["work", "personal"]
    assert outline_res["business_fact_as_of"] == "2026-12-25"
    assert outline_res["visibility"] == "private"
    assert outline_res["mode_used"] == "outline"
    assert outline_res["budget_exceeded"] is False
    assert outline_res["has_private_blocks"] is True
    assert outline_res["private_line_ranges"] == [[3, 5]]
    assert outline_res["data_boundary_notice"] == DATA_BOUNDARY_NOTICE
    assert outline_res["outline"][0]["has_private_blocks"] is True

    # 2. Explicit full over budget degrades to outline
    degraded = store.read_digest(
        did,
        mode="full",
        short_card_chars=100,
        full_budget_chars=300,
    )
    assert degraded["mode_used"] == "outline"
    assert degraded["budget_exceeded"] is True

    # 3. Section mode
    sec_res = store.read_digest(
        did,
        mode="section",
        section="sec_0",
        short_card_chars=100,
        full_budget_chars=300,
    )
    assert sec_res["mode_used"] == "section"
    assert sec_res["section"]["section_id"] == "sec_0"
    assert sec_res["section"]["start_line"] == 1
    assert sec_res["section"]["has_private_blocks"] is True

    # 4. Full mode within budget
    full_res = store.read_digest(
        did,
        mode="full",
        short_card_chars=5000,
        full_budget_chars=12000,
    )
    assert full_res["mode_used"] == "full"
    assert full_res["line_count"] > 10
    assert full_res["content"] == long_body

    # 5. Unknown ID -> NOT_FOUND
    with pytest.raises(MemDockError) as exc_nf:
        store.read_digest("d_99999999")
    assert exc_nf.value.code == ErrorCode.NOT_FOUND


def test_people_verification_hint_rules_and_schema(tmp_path: Path) -> None:
    from memdock.adapters import build_hub_rules_markdown
    from memdock.overview import run_dream_audit
    from memdock.server import _build_tool_definitions

    cfg = _make_config(tmp_path)
    (cfg.memory_home / "config.toml").write_text(
        "read_only = false\nbindings = []\n\n[profile]\nread_only = true\n\n[people]\nread_only = false\n",
        encoding="utf-8",
    )
    store = PeopleStore(cfg, host_approval_verified=True)
    pdir = cfg.memory_home / "people"

    # create with identity_verified_as_of and omitted status -> stays unverified + hint
    created = store.write_person(
        "create",
        changes={"name": "Demo Ver", "identity_verified_as_of": "2026-12-01"},
        summary="Create contact",
        evidence="Mentioned in meeting.",
    )
    assert "hint" in created
    assert "status='verified'" in created["hint"]
    assert load_person_card(pdir, pdir / f"{created['id']}.md").status == "unverified"

    # update with identity_verified_as_of on unverified card -> stays unverified + hint
    updated_no_status = store.write_person(
        "update",
        person_id=created["id"],
        base_version=created["version"],
        changes={"identity_verified_as_of": "2026-12-26"},
        summary="Set verification date",
        evidence="Checked org chart.",
    )
    assert "hint" in updated_no_status
    assert load_person_card(pdir, pdir / f"{created['id']}.md").status == "unverified"
    assert len(run_dream_audit(cfg.memory_home, since="2026-12-01")["unverified_people"]) == 1

    # unchanged update with same date still emits hint
    unchanged = store.write_person(
        "update",
        person_id=created["id"],
        base_version=updated_no_status["version"],
        changes={"identity_verified_as_of": "2026-12-26"},
        summary="Repeat date",
        evidence="Checked again.",
    )
    assert unchanged["status"] == "unchanged"
    assert "hint" in unchanged

    # explicit status='unverified' suppresses hint
    explicit_unver = store.write_person(
        "update",
        person_id=created["id"],
        base_version=updated_no_status["version"],
        changes={"identity_verified_as_of": "2026-12-26", "status": "unverified"},
        summary="Explicit pending",
        evidence="Pending confirmation.",
    )
    assert "hint" not in explicit_unver

    # explicit status='verified' clears hint and removes card from unverified_people
    verified = store.write_person(
        "update",
        person_id=created["id"],
        base_version=updated_no_status["version"],
        changes={"identity_verified_as_of": "2026-12-26", "status": "verified"},
        summary="Confirm identity",
        evidence="Confirmed directly.",
    )
    assert "hint" not in verified
    assert load_person_card(pdir, pdir / f"{created['id']}.md").status == "verified"
    assert run_dream_audit(cfg.memory_home, since="2026-12-01")["unverified_people"] == []

    # inactive card does not receive unverified hint
    inactive = store.write_person(
        "create",
        changes={"name": "Demo Inactive", "status": "inactive"},
        summary="Create inactive",
        evidence="Historical contact.",
    )
    inactive_upd = store.write_person(
        "update",
        person_id=inactive["id"],
        base_version=inactive["version"],
        changes={"identity_verified_as_of": "2026-12-26"},
        summary="Add historical date",
        evidence="Archive note.",
    )
    assert "hint" not in inactive_upd
    assert load_person_card(pdir, pdir / f"{inactive['id']}.md").status == "inactive"

    # Rules (ZH/EN), template, and hub schema stay aligned
    rules_zh = build_hub_rules_markdown(server_name="memdock-hub", lang="zh")
    rules_en = build_hub_rules_markdown(server_name="memdock-hub", lang="en")
    tpl_en = (
        Path(__file__).resolve().parent.parent
        / "templates"
        / "hub-plugin"
        / "rules"
        / "AGENTS.md"
    ).read_text(encoding="utf-8")
    assert 'status: "verified"' in rules_zh
    assert 'status: "verified"' in rules_en
    assert 'status: "verified"' in tpl_en

    hub_write = next(t for t in _build_tool_definitions("hub") if t.name == "mem_write")
    date_desc = hub_write.input_schema["properties"]["changes"]["properties"][
        "identity_verified_as_of"
    ]["description"]
    assert "status='verified'" in date_desc
