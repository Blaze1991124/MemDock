"""Tests for MemDock V1.7 M1 Task 8: offline overview, dream-audit, and admin.py alignment."""

from __future__ import annotations

from datetime import date, timedelta
import json
import os
from pathlib import Path
import time
from typing import Any

import pytest

from memdock import cli
from memdock.admin import (
    doctor,
    list_backups,
    list_trash,
    restore_backup,
    restore_trash,
)
from memdock.bind import bind_workspace
from memdock.config import load_config
from memdock.digest import DigestStore
from memdock.errors import ErrorCode, MemDockError
from memdock.index import ScanIndexBackend
from memdock.people import PeopleStore
from memdock.writer import MemoryWriter

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_cli_json(
    argv: list[str],
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, Any]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    return code, payload


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    for current_root, dirnames, filenames in os.walk(root):
        dirnames.sort()
        cur = Path(current_root)
        rel_dir = cur.relative_to(root).as_posix()
        snap[f"D:{rel_dir}"] = (0, 0)
        for name in sorted(filenames):
            fp = cur / name
            st = fp.stat()
            snap[f"F:{fp.relative_to(root).as_posix()}"] = (st.st_mtime_ns, st.st_size)
    return snap


def _enable_people_and_digest_writes(mem_home: Path) -> None:
    cfg_path = mem_home / "config.toml"
    text = cfg_path.read_text(encoding="utf-8")
    extra = (
        "\n[people]\nread_only = false\nallowed_extra_fields = []\n"
        "\n[digest]\nread_only = false\n"
    )
    cfg_path.write_text(text + extra, encoding="utf-8")


def _setup_two_spaces(tmp_path: Path) -> tuple[Path, Path, Path]:
    mem_home = tmp_path / "MemoryHome"
    ws_alpha = tmp_path / "AlphaRepo"
    ws_beta = tmp_path / "BetaRepo"
    ws_alpha.mkdir()
    ws_beta.mkdir()

    bind_workspace(
        mem_home,
        ws_alpha,
        "alpha",
        memdock_repo=REPO_ROOT,
        read_only=False,
        write_policy="ask_delete_only",
        storage_mode="external",
        client="generic",
    )
    bind_workspace(
        mem_home,
        ws_beta,
        "beta",
        memdock_repo=REPO_ROOT,
        read_only=True,
        write_policy="ask_delete_only",
        storage_mode="in_repo",
        memory_subdir=".memdock",
        client="generic",
    )
    _enable_people_and_digest_writes(mem_home)
    return mem_home, ws_alpha, ws_beta


def test_overview_summary_write_catalog_redaction_and_corrupt_tolerance(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from memdock.overview import build_overview, write_catalog_md

    mem_home, _ws_alpha, ws_beta = _setup_two_spaces(tmp_path)
    cfg = load_config(mem_home)
    idx = ScanIndexBackend(mem_home, config=cfg)
    writer = MemoryWriter(cfg, idx, host_approval_verified=True)

    # Profile exists
    user_dir = mem_home / "user"
    user_dir.mkdir(parents=True, exist_ok=True)
    (user_dir / "profile.md").write_text(
        "---\nid: user_profile\ntitle: User Profile\n---\nPrefers concise updates.\n",
        encoding="utf-8",
    )

    # Space alpha: 2 active L0, 1 closed L0, 1 current L1, 1 historical L1, 1 L2 + 1 corrupt file
    alpha_root = cfg.resolve_space_root("alpha")
    fake_secret = "ghp_" + "A1" * 18
    (alpha_root / "L0" / "m_10000001.md").write_text(
        "---\n"
        "id: m_10000001\n"
        "title: Alpha Older Active\n"
        "layer: L0\n"
        "lifecycle: active\n"
        "business_fact_as_of: 2026-12-01\n"
        "updated: 2026-12-10\n"
        "---\n"
        "Working on milestone 1.\n",
        encoding="utf-8",
    )
    (alpha_root / "L0" / "m_10000002.md").write_text(
        "---\n"
        "id: m_10000002\n"
        f"title: Alpha Latest <private>TOP_SECRET_TITLE_NOTE</private> {fake_secret}\n"
        "layer: L0\n"
        "lifecycle: active\n"
        "business_fact_as_of: 2026-12-20\n"
        "updated: 2026-12-22\n"
        "---\n"
        "Active focus.\n",
        encoding="utf-8",
    )
    (alpha_root / "L0" / "m_10000003.md").write_text(
        "---\n"
        "id: m_10000003\n"
        "title: Alpha Closed Task\n"
        "layer: L0\n"
        "lifecycle: closed\n"
        "updated: 2026-11-01\n"
        "---\n"
        "Done.\n",
        encoding="utf-8",
    )
    writer.write_card(
        "alpha",
        "create",
        layer="L1",
        changes={"title": "Alpha Current Spec", "validity": "current", "body": "Current spec."},
        summary="create L1 current",
        evidence="test",
    )
    (alpha_root / "L1" / "m_10000005.md").write_text(
        "---\n"
        "id: m_10000005\n"
        "title: Alpha Historical Spec\n"
        "layer: L1\n"
        "validity: historical\n"
        "updated: 2026-06-01\n"
        "---\n"
        "Old spec.\n",
        encoding="utf-8",
    )
    writer.write_card(
        "alpha",
        "create",
        layer="L2",
        changes={"title": "Alpha Raw Log", "body": "Raw detail."},
        summary="create L2",
        evidence="test",
    )
    # Plant a corrupt non-UTF-8 file in alpha/L1
    (alpha_root / "L1" / "corrupt_card.md").write_bytes(b"\xff\xfe\x00broken")

    # Space beta (in_repo): 1 active L0
    beta_root = ws_beta / ".memdock"
    (beta_root / "L0" / "m_20000001.md").write_text(
        "---\n"
        "id: m_20000001\n"
        "title: Beta Active Goal\n"
        "layer: L0\n"
        "lifecycle: active\n"
        "updated: 2026-12-18\n"
        "---\n"
        "Beta body.\n",
        encoding="utf-8",
    )

    # People: 1 verified, 1 unverified, 1 inactive
    people_store = PeopleStore(cfg, host_approval_verified=True)
    people_store.write_person(
        "create",
        changes={"name": "Alice Lin", "org": "Acme", "role": "CTO", "status": "verified"},
        summary="add verified",
        evidence="test",
    )
    people_store.write_person(
        "create",
        changes={"name": "Bob Wu", "org": "PartnerCo", "status": "unverified"},
        summary="add unverified",
        evidence="test",
    )
    people_store.write_person(
        "create",
        changes={"name": "Carol Zhou", "status": "inactive"},
        summary="add inactive",
        evidence="test",
    )

    # Digests: 1 periodic + 1 active (with private block and fake secret directly on disk for redaction test)
    digest_dir = mem_home / "user" / "digest"
    digest_dir.mkdir(parents=True, exist_ok=True)
    (digest_dir / "d_11111111.md").write_text(
        "---\n"
        "id: d_11111111\n"
        "title: Weekly Review W50\n"
        "digest_kind: periodic\n"
        "updated: 2026-12-14\n"
        "---\n"
        "Periodic summary.\n",
        encoding="utf-8",
    )
    (digest_dir / "d_22222222.md").write_text(
        "---\n"
        "id: d_22222222\n"
        "title: Global Active Digest\n"
        "digest_kind: active\n"
        "updated: 2026-12-24\n"
        "---\n"
        f"Public summary. <private>PRIVATE_DIGEST_SECRET</private> token={fake_secret}\n",
        encoding="utf-8",
    )

    report = build_overview(mem_home)
    assert report["memory_home"] == str(mem_home.resolve())
    assert report["global_read_only"] is False
    assert report["profile_exists"] is True
    assert report["profile_read_only"] is True
    assert report["people_read_only"] is False
    assert report["digest_read_only"] is False
    assert len(report["warnings"]) >= 1
    assert any("corrupt_card.md" in w for w in report["warnings"])

    assert report["people"] == {"total": 3, "verified": 1, "unverified": 1, "inactive": 1}
    assert report["digest"]["total"] == 2
    assert report["digest"]["latest_active"] is not None
    assert report["digest"]["latest_active"]["id"] == "d_22222222"
    assert set(report["digest"]["latest_active"].keys()) == {
        "id",
        "layer",
        "title",
        "status_summary",
        "business_fact_as_of",
        "updated",
        "version",
        "snippet",
    }

    by_space = {s["space_id"]: s for s in report["spaces"]}
    assert set(by_space.keys()) == {"alpha", "beta"}
    assert by_space["alpha"]["storage_mode"] == "external"
    assert by_space["alpha"]["read_only"] is False
    assert by_space["alpha"]["counts"] == {
        "L0_active": 2,
        "L0_closed": 1,
        "L1_current": 1,
        "L1_other": 1,
        "L2": 1,
    }
    assert [c["id"] for c in by_space["alpha"]["active_l0"]] == ["m_10000002", "m_10000001"]
    assert by_space["beta"]["storage_mode"] == "in_repo"
    assert by_space["beta"]["read_only"] is True
    assert by_space["beta"]["counts"]["L0_active"] == 1

    # Filtered space & unknown space error
    filtered = build_overview(mem_home, spaces=["beta"])
    assert [s["space_id"] for s in filtered["spaces"]] == ["beta"]
    with pytest.raises(MemDockError) as exc_unknown:
        build_overview(mem_home, spaces=["nonexistent"])
    assert exc_unknown.value.code == ErrorCode.SPACE_UNBOUND

    # Write catalog via CLI and verify UTF-8 no BOM, header, and full sanitization
    code, cli_out = _run_cli_json(
        ["overview", "--memory-home", str(mem_home), "--write-catalog", "--json"],
        capsys,
    )
    assert code == 0
    assert cli_out["people"]["total"] == 3

    catalog_path = mem_home / "user" / "catalog.md"
    assert catalog_path.is_file()
    raw_catalog = catalog_path.read_bytes()
    assert not raw_catalog.startswith(b"\xef\xbb\xbf")
    catalog_text = raw_catalog.decode("utf-8")
    assert "Generated by memdock overview — read-only derived view, safe to regenerate" in catalog_text
    assert "TOP_SECRET_TITLE_NOTE" not in catalog_text
    assert "PRIVATE_DIGEST_SECRET" not in catalog_text
    assert fake_secret not in catalog_text

    # Direct write_catalog_md call also returns path
    direct_path = write_catalog_md(mem_home, report)
    assert direct_path == catalog_path

    # Human-readable non-JSON CLI output works cleanly
    text_code = cli.main(["overview", "--memory-home", str(mem_home)])
    assert text_code == 0
    text_out = capsys.readouterr().out
    assert "OVERVIEW:" in text_out
    assert "alpha" in text_out


def test_dream_audit_detects_all_six_categories_and_is_strictly_readonly(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from memdock.overview import run_dream_audit

    mem_home, _ws_alpha, _ws_beta = _setup_two_spaces(tmp_path)
    cfg = load_config(mem_home)
    alpha_root = cfg.resolve_space_root("alpha")

    today = date.today()
    recent_date = (today - timedelta(days=2)).isoformat()
    since_date = (today - timedelta(days=7)).isoformat()
    old_date = (today - timedelta(days=60)).isoformat()
    overdue_date = (today - timedelta(days=5)).isoformat()
    old_epoch = time.time() - 60 * 86400

    # People: 1 verified, 1 unverified, 1 normalized duplicate name, 1 broken person wikilink
    people_dir = mem_home / "people"
    people_dir.mkdir(parents=True, exist_ok=True)
    (people_dir / "p_aaaa0001.md").write_text(
        "---\n"
        "id: p_aaaa0001\n"
        "name: Alex Chen\n"
        "org: Acme\n"
        "role: Lead\n"
        "status: verified\n"
        f"updated: {old_date}\n"
        "---\n"
        "Knows [[p_dead0005]] and valid [[p_aaaa0002]].\n"
        "```markdown\n"
        "[[p_beef0099]]\n"
        "```\n",
        encoding="utf-8",
    )
    (people_dir / "p_aaaa0002.md").write_text(
        "---\n"
        "id: p_aaaa0002\n"
        "name:   alex   chen \n"
        "org: BetaLab\n"
        "role: Advisor\n"
        "status: unverified\n"
        f"updated: {recent_date}\n"
        "---\n"
        "Unverified contact.\n",
        encoding="utf-8",
    )

    # 1) Recent active L0 + overdue review + broken links + fenced links to ignore
    c_recent = alpha_root / "L0" / "m_a0000001.md"
    c_recent.write_text(
        "---\n"
        "id: m_a0000001\n"
        "title: Release Plan\n"
        "layer: L0\n"
        "lifecycle: active\n"
        f"review_due: {overdue_date}\n"
        "parent_id: m_dead0001\n"
        "people:\n"
        "  - p_aaaa0001\n"
        "  - p_dead0002\n"
        f"updated: {recent_date}\n"
        "---\n"
        "Links to [[m_a0000002]], broken [[m_dead0003]], broken [[p_dead0004|Alias]].\n"
        "```\n"
        "Fenced [[m_beef0001]] and [[p_beef0002]] must be ignored.\n"
        "```\n"
        "~~~\n"
        "Tilde fenced [[m_beef0003]] and [[p_beef0004]] must be ignored.\n"
        "~~~\n",
        encoding="utf-8",
    )

    # 2) Stale active L0 (old updated, old business_fact_as_of, old mtime) + duplicate title
    c_stale = alpha_root / "L0" / "m_a0000002.md"
    c_stale.write_text(
        "---\n"
        "id: m_a0000002\n"
        "title:   release   plan \n"
        "layer: L0\n"
        "lifecycle: active\n"
        f"business_fact_as_of: {old_date}\n"
        f"updated: {old_date}\n"
        "---\n"
        "Stale L0 card.\n",
        encoding="utf-8",
    )
    os.utime(c_stale, (old_epoch, old_epoch))

    # 3) Closed L0 with old date and overdue review_due -> MUST NOT appear in stale_active_l0 or overdue_reviews
    c_closed = alpha_root / "L0" / "m_a0000003.md"
    c_closed.write_text(
        "---\n"
        "id: m_a0000003\n"
        "title: Closed Old L0\n"
        "layer: L0\n"
        "lifecycle: closed\n"
        f"review_due: {overdue_date}\n"
        f"updated: {old_date}\n"
        "---\n"
        "Closed.\n",
        encoding="utf-8",
    )
    os.utime(c_closed, (old_epoch, old_epoch))

    # 4) Card with old `updated` frontmatter but recent file mtime -> MUST appear in recent_changes
    c_mtime = alpha_root / "L1" / "m_a0000004.md"
    c_mtime.write_text(
        "---\n"
        "id: m_a0000004\n"
        "title: Touched By Mtime\n"
        "layer: L1\n"
        "validity: current\n"
        f"updated: {old_date}\n"
        "---\n"
        "Recently modified on disk.\n",
        encoding="utf-8",
    )

    before_snap = _snapshot_tree(mem_home)

    audit = run_dream_audit(mem_home, since=since_date, stale_days=30, spaces=["alpha"])
    assert audit["since"] == since_date
    assert audit["stale_days"] == 30
    assert audit["spaces_checked"] == ["alpha"]

    # 1. recent_changes
    recent_ids = {item["id"] for item in audit["recent_changes"]["alpha"]}
    assert "m_a0000001" in recent_ids
    assert "m_a0000004" in recent_ids
    assert "m_a0000002" not in recent_ids

    # 2. overdue_reviews (active only)
    overdue_ids = {item["id"] for item in audit["overdue_reviews"]}
    assert overdue_ids == {"m_a0000001"}

    # 3. stale_active_l0 (active L0 only)
    stale_ids = {item["id"] for item in audit["stale_active_l0"]}
    assert stale_ids == {"m_a0000002"}

    # 4. unverified_people
    assert [p["id"] for p in audit["unverified_people"]] == ["p_aaaa0002"]
    assert audit["unverified_people"][0]["org"] == "BetaLab"

    # 5. broken_links (all 5 real broken targets detected, 0 fenced targets)
    broken_targets = {item["target"] for item in audit["broken_links"]}
    assert broken_targets == {
        "m_dead0001",
        "p_dead0002",
        "m_dead0003",
        "p_dead0004",
        "p_dead0005",
    }
    for fenced_target in ("m_beef0001", "p_beef0002", "m_beef0003", "p_beef0004", "p_beef0099"):
        assert fenced_target not in broken_targets

    # 6. duplicate_titles (both space and people)
    dup_norm_titles = {item["normalized_title"] for item in audit["duplicate_titles"]}
    assert "release plan" in dup_norm_titles
    assert "alex chen" in dup_norm_titles

    # CLI execution (JSON and text)
    code, cli_audit = _run_cli_json(
        [
            "dream-audit",
            "--memory-home",
            str(mem_home),
            "--since",
            since_date,
            "--stale-days",
            "30",
            "--spaces",
            "alpha",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    assert cli_audit == audit

    text_code = cli.main(
        [
            "dream-audit",
            "--memory-home",
            str(mem_home),
            "--since",
            since_date,
            "--stale-days",
            "30",
            "--spaces",
            "alpha",
        ]
    )
    assert text_code == 0
    assert "DREAM_AUDIT:" in capsys.readouterr().out

    # Strictly read-only verification: zero files created, modified, or locked
    after_snap = _snapshot_tree(mem_home)
    assert after_snap == before_snap

    # Input validation
    with pytest.raises(MemDockError) as exc_since:
        run_dream_audit(mem_home, since="2026-13-40")
    assert exc_since.value.code == ErrorCode.INVALID_ARGUMENT

    with pytest.raises(MemDockError) as exc_stale:
        run_dream_audit(mem_home, stale_days=0)
    assert exc_stale.value.code == ErrorCode.INVALID_ARGUMENT


def test_admin_doctor_people_digest_and_trash_backup_recovery(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mem_home, _ws_alpha, _ws_beta = _setup_two_spaces(tmp_path)
    cfg = load_config(mem_home)
    idx = ScanIndexBackend(mem_home, config=cfg)
    writer = MemoryWriter(cfg, idx, host_approval_verified=True)
    people_store = PeopleStore(cfg, host_approval_verified=True)
    digest_store = DigestStore(cfg, host_approval_verified=True)

    # Create person & digest cards
    p_created = people_store.write_person(
        "create",
        changes={"name": "Dana Li", "org": "CoreOrg", "role": "VP", "body": "Initial person bio."},
        summary="create person",
        evidence="test",
    )
    d_created = digest_store.write_digest(
        "create",
        changes={"title": "Q4 Active Digest", "digest_kind": "active", "body": "Initial digest v1."},
        summary="create digest",
        evidence="test",
    )
    p_id = p_created["id"]
    d_id = d_created["id"]
    p_path = mem_home / "people" / f"{p_id}.md"
    d_path = mem_home / "user" / "digest" / f"{d_id}.md"
    p_v1_bytes = p_path.read_bytes()
    d_v1_bytes = d_path.read_bytes()

    # Doctor healthy with people & digest stats
    doc = doctor(mem_home)
    assert doc["healthy"] is True
    assert doc["people_read_only"] is False
    assert doc["digest_read_only"] is False
    assert doc["people_count"] == 1
    assert doc["digest_count"] == 1
    assert doc["people_duplicate_ids"] == []
    assert doc["digest_duplicate_ids"] == []

    # Duplicate person ID makes doctor unhealthy
    dup_person = mem_home / "people" / "p_ffffffff.md"
    dup_person.write_bytes(p_v1_bytes)
    doc_pdup = doctor(mem_home)
    assert doc_pdup["healthy"] is False
    assert doc_pdup["people_duplicate_ids"] == [p_id]
    dup_person.unlink()

    # Duplicate digest ID makes doctor unhealthy
    dup_digest = mem_home / "user" / "digest" / "d_ffffffff.md"
    dup_digest.write_bytes(d_v1_bytes)
    doc_ddup = doctor(mem_home)
    assert doc_ddup["healthy"] is False
    assert doc_ddup["digest_duplicate_ids"] == [d_id]
    dup_digest.unlink()
    assert doctor(mem_home)["healthy"] is True

    # Update person & digest -> creates backups of v1
    p_updated = people_store.write_person(
        "update",
        person_id=p_id,
        base_version=p_created["version"],
        changes={"body": "Updated person bio v2."},
        summary="update person",
        evidence="test",
    )
    d_updated = digest_store.write_digest(
        "update",
        digest_id=d_id,
        base_version=d_created["version"],
        changes={"body": "Updated digest v2."},
        summary="update digest",
        evidence="test",
    )
    p_v2_bytes = p_path.read_bytes()
    d_v2_bytes = d_path.read_bytes()

    backups_before_delete = list_backups(mem_home)
    p_v1_bkp = next(b["filename"] for b in backups_before_delete if f"people_{p_id}" in b["filename"])
    d_v1_bkp = next(b["filename"] for b in backups_before_delete if f"digest_{d_id}" in b["filename"])

    # Soft-delete person & digest -> moves to private/trash with entity_kind sidecar
    people_store.write_person(
        "delete",
        person_id=p_id,
        base_version=p_updated["version"],
        summary="delete person",
        evidence="test",
    )
    time.sleep(0.02)
    digest_store.write_digest(
        "delete",
        digest_id=d_id,
        base_version=d_updated["version"],
        summary="delete digest",
        evidence="test",
    )
    assert not p_path.exists()
    assert not d_path.exists()

    # Also test legacy space trash sidecar WITHOUT entity_kind (backward compatibility)
    space_card = writer.write_card(
        "alpha",
        "create",
        layer="L1",
        changes={"title": "Legacy Space Card", "body": "Legacy body."},
        summary="create legacy",
        evidence="test",
    )
    writer.write_card(
        "alpha",
        "delete",
        card_id=space_card["id"],
        base_version=space_card["version"],
        summary="delete legacy",
        evidence="test",
    )
    trash_items = list_trash(mem_home)
    space_trash = next(item for item in trash_items if item["card_id"] == space_card["id"])
    # Strip entity_kind from space sidecar to simulate pre-V1.7 sidecar
    space_meta_path = (mem_home / "private" / "trash" / space_trash["filename"]).with_suffix(".meta.json")
    space_meta = json.loads(space_meta_path.read_text(encoding="utf-8"))
    space_meta.pop("entity_kind", None)
    space_meta_path.write_text(json.dumps(space_meta), encoding="utf-8")

    trash_items = list_trash(mem_home)
    by_id = {item["card_id"]: item for item in trash_items}
    assert by_id[p_id]["entity_kind"] == "people"
    assert by_id[d_id]["entity_kind"] == "digest"
    assert by_id[space_card["id"]]["entity_kind"] == "space"

    # Restore legacy space card from trash
    res_space = restore_trash(mem_home, by_id[space_card["id"]]["filename"])
    assert res_space["status"] == "restored"
    assert (mem_home / "spaces" / "alpha" / "L1" / f"{space_card['id']}.md").is_file()

    # Restore person & digest from trash
    res_p = restore_trash(mem_home, by_id[p_id]["filename"])
    assert res_p["status"] == "restored"
    assert res_p["entity_kind"] == "people"
    assert res_p["space_id"] is None
    assert res_p["layer"] == "people"
    assert res_p["card_id"] == p_id
    assert p_path.read_bytes() == p_v2_bytes

    res_d = restore_trash(mem_home, by_id[d_id]["filename"])
    assert res_d["status"] == "restored"
    assert res_d["entity_kind"] == "digest"
    assert res_d["space_id"] is None
    assert res_d["layer"] == "digest"
    assert res_d["card_id"] == d_id
    assert d_path.read_bytes() == d_v2_bytes

    # Reject traversal / bad rel_path in people/digest trash sidecar
    bad_trash = mem_home / "private" / "trash" / "20261225T000000_000000Z_bad_p.md"
    bad_trash.write_bytes(p_v1_bytes)
    bad_trash.with_suffix(".meta.json").write_text(
        json.dumps({"entity_kind": "people", "card_id": p_id, "rel_path": "../escape.md"}),
        encoding="utf-8",
    )
    with pytest.raises(MemDockError) as exc_bad_trash:
        restore_trash(mem_home, bad_trash.name)
    assert exc_bad_trash.value.code == ErrorCode.INVALID_ARGUMENT
    bad_trash.unlink()
    bad_trash.with_suffix(".meta.json").unlink()

    # Restore backup for people & digest via CLI (--target-kind without --space-id)
    with pytest.raises(MemDockError) as exc_exists:
        restore_backup(mem_home, p_v1_bkp, rel_path=f"{p_id}.md", target_kind="people", force=False)
    assert exc_exists.value.code == ErrorCode.GUARD_FAILED

    code_p, bkp_p_res = _run_cli_json(
        [
            "backups",
            "restore",
            "--memory-home",
            str(mem_home),
            "--file",
            p_v1_bkp,
            "--target-kind",
            "people",
            "--rel-path",
            f"{p_id}.md",
            "--force",
            "--json",
        ],
        capsys,
    )
    assert code_p == 0
    assert bkp_p_res["status"] == "restored"
    assert bkp_p_res["layer"] == "people"
    assert bkp_p_res["space_id"] is None
    assert p_path.read_bytes() == p_v1_bytes

    code_d, bkp_d_res = _run_cli_json(
        [
            "backups",
            "restore",
            "--memory-home",
            str(mem_home),
            "--file",
            d_v1_bkp,
            "--target-kind",
            "digest",
            "--rel-path",
            f"{d_id}.md",
            "--force",
            "--json",
        ],
        capsys,
    )
    assert code_d == 0
    assert bkp_d_res["status"] == "restored"
    assert bkp_d_res["layer"] == "digest"
    assert bkp_d_res["space_id"] is None
    assert d_path.read_bytes() == d_v1_bytes

    # Traversal and wrong-prefix rejection for restore_backup people/digest
    for bad_rel in ("../evil.md", "sub/p_1234abcd.md", "d_1234abcd.md", ".hidden.md", "p_1234.txt"):
        with pytest.raises(MemDockError) as exc_p_bad:
            restore_backup(mem_home, p_v1_bkp, rel_path=bad_rel, target_kind="people", force=True)
        assert exc_p_bad.value.code == ErrorCode.INVALID_ARGUMENT

    for bad_rel in ("../evil.md", "sub/d_1234abcd.md", "p_1234abcd.md", ".hidden.md", "d_1234.txt"):
        with pytest.raises(MemDockError) as exc_d_bad:
            restore_backup(mem_home, d_v1_bkp, rel_path=bad_rel, target_kind="digest", force=True)
        assert exc_d_bad.value.code == ErrorCode.INVALID_ARGUMENT

    # Corrupt backup fails verification and rolls back existing people card
    corrupt_bkp = mem_home / "private" / "backups" / "corrupt_person.md"
    corrupt_bkp.write_text("---\nid: not_a_person\n---\nbad\n", encoding="utf-8")
    with pytest.raises(MemDockError):
        restore_backup(mem_home, "corrupt_person.md", rel_path=f"{p_id}.md", target_kind="people", force=True)
    assert p_path.read_bytes() == p_v1_bytes

    # Space restore without --space-id fails cleanly via CLI
    missing_space_code = cli.main(
        [
            "backups",
            "restore",
            "--memory-home",
            str(mem_home),
            "--file",
            p_v1_bkp,
            "--target-kind",
            "space",
            "--rel-path",
            "L1/m_12345678.md",
        ]
    )
    assert missing_space_code == 1
    assert "[ERROR]" in capsys.readouterr().err


def test_write_catalog_md_rejects_symlink_and_protects_profile(tmp_path: Path) -> None:
    from memdock.overview import build_overview, write_catalog_md

    mem_home, _ws_alpha, _ws_beta = _setup_two_spaces(tmp_path)
    user_dir = mem_home / "user"
    user_dir.mkdir(parents=True, exist_ok=True)
    profile_path = user_dir / "profile.md"
    profile_content = "---\nid: user_profile\ntitle: User Profile\n---\nKeep intact.\n"
    profile_path.write_text(profile_content, encoding="utf-8")

    catalog_link = user_dir / "catalog.md"
    try:
        catalog_link.symlink_to(profile_path)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation unavailable on this platform: {exc}")

    report = build_overview(mem_home)
    with pytest.raises(MemDockError) as exc_info:
        write_catalog_md(mem_home, report)
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT
    assert profile_path.read_text(encoding="utf-8") == profile_content


def test_build_overview_handles_out_of_root_digest_dir_gracefully(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from memdock.overview import build_overview

    mem_home, _ws_alpha, _ws_beta = _setup_two_spaces(tmp_path)
    outside_digest = tmp_path / "OutsideDigest"
    outside_digest.mkdir()
    (outside_digest / "d_11111111.md").write_text(
        "---\nid: d_11111111\ntitle: Outside\ndigest_kind: active\nupdated: 2026-12-24\n---\nOut.\n",
        encoding="utf-8",
    )

    user_dir = mem_home / "user"
    user_dir.mkdir(parents=True, exist_ok=True)
    digest_dir = user_dir / "digest"

    symlink_created = False
    try:
        digest_dir.symlink_to(outside_digest, target_is_directory=True)
        symlink_created = True
    except (OSError, NotImplementedError):
        # Fallback if OS disallows directory symlinks: simulate out-of-root assert_within_root failure
        digest_dir.mkdir(parents=True, exist_ok=True)
        import memdock.digest as digest_mod
        import memdock.overview as overview_mod

        orig_assert = overview_mod.assert_within_root

        def _fake_assert(target: Path, allowed_root: Path, *, allow_private: bool = False) -> Path:
            if target.name == "digest":
                raise MemDockError(ErrorCode.NOT_FOUND, "Resource not found.")
            return orig_assert(target, allowed_root, allow_private=allow_private)

        monkeypatch.setattr(overview_mod, "assert_within_root", _fake_assert)
        monkeypatch.setattr(digest_mod, "assert_within_root", _fake_assert)

    report = build_overview(mem_home)
    assert report["digest"]["total"] == 0
    assert report["digest"]["latest_active"] is None
    assert any("digest" in w.lower() for w in report["warnings"])
    if symlink_created:
        assert digest_dir.is_symlink()

