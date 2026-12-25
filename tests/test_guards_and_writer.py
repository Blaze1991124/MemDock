"""Tests for core/external guards, FileLock, rollback/freeze, and MemoryWriter (Stage 2)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

import pytest

from conftest import SandboxEnv
from memdock.config import HubConfig, SpaceBinding, load_config
from memdock.errors import ErrorCode, MemDockError
from memdock.frontmatter import compute_version
from memdock.guards import run_core_guard, run_external_guard
from memdock.index import ScanIndexBackend
from memdock.writer import (
    CORE_WRITABLE_FIELDS,
    FORBIDDEN_SYSTEM_FIELDS,
    FileLock,
    MemoryWriter,
    assert_not_frozen,
    atomic_write_with_backup,
    write_frozen_sentinel,
)


def _enable_writes(
    sandbox_home: SandboxEnv,
    *,
    work_extra_fields: list[str] | None = None,
    work_guard_command: list[str] | None = None,
    work_guard_timeout: int | None = None,
    global_read_only: bool = False,
    work_read_only: bool = False,
) -> None:
    bindings = sandbox_home.default_bindings(
        work_read_only=work_read_only,
        family_read_only=True,
        investing_read_only=True,
    )
    work_binding = bindings[0]
    if work_extra_fields is not None:
        work_binding["allowed_extra_fields"] = work_extra_fields
    if work_guard_command is not None:
        work_binding["guard_command"] = work_guard_command
    if work_guard_timeout is not None:
        work_binding["guard_timeout_seconds"] = work_guard_timeout
    sandbox_home.write_config(
        bindings,
        read_only=global_read_only,
        profile_read_only=True,
    )


def _make_writer(
    sandbox_home: SandboxEnv,
    *,
    host_approval_verified: bool = True,
    lock_timeout_seconds: float = 5.0,
) -> tuple[MemoryWriter, ScanIndexBackend]:
    config = load_config(sandbox_home.memory_home)
    index = ScanIndexBackend(sandbox_home.memory_home)
    writer = MemoryWriter(
        config,
        index,
        host_approval_verified=host_approval_verified,
        lock_timeout_seconds=lock_timeout_seconds,
    )
    return writer, index


def _write_guard_script(tmp_path: Path, name: str, source: str) -> list[str]:
    script_path = tmp_path / name
    script_path.write_text(source, encoding="utf-8", newline="\n")
    return [sys.executable, str(script_path)]


def _assert_no_private_or_physical_paths(
    payload: Any,
    sandbox_home: SandboxEnv,
) -> None:
    text = str(payload)
    assert str(sandbox_home.memory_home) not in text
    assert "private" not in text.lower()
    assert "backups" not in text.lower()
    assert "trash" not in text.lower()
    assert "locks" not in text.lower()
    assert "L0_Active" not in text
    assert "L0_Closed" not in text


def test_write_blocked_when_read_only_or_approval_unverified(
    sandbox_home: SandboxEnv,
) -> None:
    # Default config: global read_only=true, space read_only=true
    writer_ro, _ = _make_writer(sandbox_home, host_approval_verified=True)
    with pytest.raises(MemDockError) as exc:
        writer_ro.write_card(
            "work",
            "create",
            layer="L0",
            changes={"title": "Blocked Card"},
            summary="attempt create",
            evidence="user asked",
        )
    assert exc.value.code == ErrorCode.READ_ONLY.value

    # Global writable, space still read_only
    _enable_writes(sandbox_home, global_read_only=False, work_read_only=True)
    writer_space_ro, _ = _make_writer(sandbox_home, host_approval_verified=True)
    with pytest.raises(MemDockError) as exc:
        writer_space_ro.write_card(
            "work",
            "create",
            layer="L0",
            changes={"title": "Blocked Space Card"},
            summary="attempt create",
            evidence="user asked",
        )
    assert exc.value.code == ErrorCode.READ_ONLY.value

    # Global read_only=true, space writable
    _enable_writes(sandbox_home, global_read_only=True, work_read_only=False)
    writer_global_ro, _ = _make_writer(sandbox_home, host_approval_verified=True)
    with pytest.raises(MemDockError) as exc:
        writer_global_ro.write_card(
            "work",
            "create",
            layer="L0",
            changes={"title": "Blocked Global Card"},
            summary="attempt create",
            evidence="user asked",
        )
    assert exc.value.code == ErrorCode.READ_ONLY.value

    # Both writable, host approval NOT verified
    _enable_writes(sandbox_home, global_read_only=False, work_read_only=False)
    writer_unapproved, _ = _make_writer(sandbox_home, host_approval_verified=False)
    with pytest.raises(MemDockError) as exc:
        writer_unapproved.write_card(
            "work",
            "create",
            layer="L0",
            changes={"title": "Unapproved Card"},
            summary="attempt create",
            evidence="user asked",
        )
    assert exc.value.code == ErrorCode.APPROVAL_UNVERIFIED.value

    # Other space (family) remains read-only even when work is writable
    writer_ok, _ = _make_writer(sandbox_home, host_approval_verified=True)
    with pytest.raises(MemDockError) as exc:
        writer_ok.write_card(
            "family",
            "create",
            layer="L0",
            changes={"title": "Blocked Family Card"},
            summary="attempt create",
            evidence="user asked",
        )
    assert exc.value.code == ErrorCode.READ_ONLY.value

    # Missing summary / evidence rejected as INVALID_ARGUMENT
    for bad_summary, bad_evidence in (("", "ok"), ("   ", "ok"), ("ok", ""), ("ok", "  ")):
        with pytest.raises(MemDockError) as exc:
            writer_ok.write_card(
                "work",
                "create",
                layer="L0",
                changes={"title": "Missing Audit"},
                summary=bad_summary,
                evidence=bad_evidence,
            )
        assert exc.value.code == ErrorCode.INVALID_ARGUMENT.value


def test_create_update_replace_unchanged_and_delete_to_trash(
    sandbox_home: SandboxEnv,
) -> None:
    _enable_writes(sandbox_home)
    writer, index = _make_writer(sandbox_home)

    # Seed a family card to verify identical NOT_FOUND across cross-space / nonexistent / trashed
    sandbox_home.write_card(
        "family",
        "L0/family_card.md",
        {"id": "m_fam00001", "title": "Family Private", "layer": "L0", "lifecycle": "active"},
        "family body",
    )

    # 1. Create card
    created = writer.write_card(
        "work",
        "create",
        layer="L0",
        changes={"title": "API Migration", "tags": ["backend"], "body": "Line A\nLine B\n"},
        summary="create migration card",
        evidence="confirmed by user",
    )
    assert created["status"] == "created"
    assert created["layer"] == "L0"
    card_id = created["id"]
    assert card_id.startswith("m_") and len(card_id) == 10
    _assert_no_private_or_physical_paths(created, sandbox_home)

    resolved = index.resolve("work", card_id)
    assert resolved is not None
    assert resolved.version == created["version"]

    backups_dir = sandbox_home.private_dir / "backups"
    trash_dir = sandbox_home.private_dir / "trash"

    # 2. Unchanged update writes nothing and creates no backup
    unchanged = writer.write_card(
        "work",
        "update",
        card_id=card_id,
        base_version=created["version"],
        changes={"title": "API Migration"},
        summary="no-op title update",
        evidence="check unchanged",
    )
    assert unchanged == {
        "status": "unchanged",
        "id": card_id,
        "layer": "L0",
        "version": created["version"],
    }
    assert list(backups_dir.iterdir()) == []

    # 3. Replace against a CRLF card using LF `before`
    crlf_path = sandbox_home.write_card(
        "work",
        "L1/crlf_rule.md",
        {
            "id": "m_crlf0001",
            "title": "CRLF Rule",
            "layer": "L1",
            "validity": "current",
            "updated": "2026-01-01",
        },
        "Alpha line\nBeta line\nGamma line\nBeta line\n",
        newline="\r\n",
    )
    crlf_raw_before = crlf_path.read_bytes()
    assert b"\r\n" in crlf_raw_before
    crlf_ver = compute_version(crlf_raw_before)

    # 0-match -> REPLACE_NOT_UNIQUE
    with pytest.raises(MemDockError) as exc_zero:
        writer.write_card(
            "work",
            "update",
            card_id="m_crlf0001",
            base_version=crlf_ver,
            changes={"replace": {"before": "Nonexistent\nLine", "after": "X"}},
            summary="bad replace 0",
            evidence="test",
        )
    assert exc_zero.value.code == ErrorCode.REPLACE_NOT_UNIQUE.value

    # 2-match -> REPLACE_NOT_UNIQUE
    with pytest.raises(MemDockError) as exc_two:
        writer.write_card(
            "work",
            "update",
            card_id="m_crlf0001",
            base_version=crlf_ver,
            changes={"replace": {"before": "Beta line", "after": "Delta line"}},
            summary="bad replace 2",
            evidence="test",
        )
    assert exc_two.value.code == ErrorCode.REPLACE_NOT_UNIQUE.value

    # body + replace together -> INVALID_ARGUMENT
    with pytest.raises(MemDockError) as exc_both:
        writer.write_card(
            "work",
            "update",
            card_id="m_crlf0001",
            base_version=crlf_ver,
            changes={"body": "new", "replace": {"before": "Alpha", "after": "A"}},
            summary="both body and replace",
            evidence="test",
        )
    assert exc_both.value.code == ErrorCode.INVALID_ARGUMENT.value

    # Unique multi-line LF `before` matches CRLF file cleanly
    replaced = writer.write_card(
        "work",
        "update",
        card_id="m_crlf0001",
        base_version=crlf_ver,
        changes={
            "replace": {
                "before": "Alpha line\nBeta line",
                "after": "Alpha updated\nBeta unique",
            }
        },
        summary="unique replace on CRLF",
        evidence="test",
    )
    assert replaced["status"] == "updated"
    assert replaced["version"] != crlf_ver
    crlf_raw_after = crlf_path.read_bytes()
    assert not crlf_raw_after.startswith(b"\xef\xbb\xbf")
    assert "Alpha updated\nBeta unique".replace("\n", "\r\n") in crlf_raw_after.decode("utf-8")
    assert len(list(backups_dir.iterdir())) == 1

    # No-op replace with LF on CRLF file returns unchanged without adding backup
    unchanged_rep = writer.write_card(
        "work",
        "update",
        card_id="m_crlf0001",
        base_version=replaced["version"],
        changes={
            "replace": {
                "before": "Alpha updated\nBeta unique",
                "after": "Alpha updated\nBeta unique",
            }
        },
        summary="noop replace",
        evidence="test",
    )
    assert unchanged_rep["status"] == "unchanged"
    assert len(list(backups_dir.iterdir())) == 1

    # 4. Delete moves card to private/trash, backs up original, zero path leak
    deleted = writer.write_card(
        "work",
        "delete",
        card_id=card_id,
        base_version=created["version"],
        summary="remove obsolete card",
        evidence="user confirmed",
    )
    assert deleted == {
        "status": "deleted",
        "id": card_id,
        "layer": "L0",
        "recoverable": True,
    }
    _assert_no_private_or_physical_paths(deleted, sandbox_home)
    assert index.resolve("work", card_id) is None
    assert index.search("work", query="API Migration").items == []
    trash_md_files = list(trash_dir.glob("*.md"))
    trash_meta_files = list(trash_dir.glob("*.meta.json"))
    assert len(trash_md_files) == 1
    assert len(trash_meta_files) == 1
    meta = json.loads(trash_meta_files[0].read_text(encoding="utf-8"))
    assert meta["space_id"] == "work"
    assert meta["card_id"] == card_id
    assert meta["rel_path"] == f"L0/{card_id}.md"
    assert meta["layer"] == "L0"
    assert meta["managed_dir"] == "L0"
    assert meta["version"] == created["version"]
    assert meta["deleted_at"]
    assert len(list(backups_dir.iterdir())) == 2

    # 5. Cross-space, nonexistent, and trashed IDs return IDENTICAL NOT_FOUND payload
    payloads: list[dict[str, Any]] = []
    for probe_id in ("m_fam00001", "m_missing99", card_id):
        with pytest.raises(MemDockError) as exc:
            writer.write_card(
                "work",
                "delete",
                card_id=probe_id,
                base_version="v_000000000000",
                summary="probe",
                evidence="test",
            )
        payloads.append(exc.value.to_dict())
    assert payloads[0] == payloads[1] == payloads[2]
    assert payloads[0]["error"]["code"] == ErrorCode.NOT_FOUND.value


def test_optimistic_version_conflict_two_readers(sandbox_home: SandboxEnv) -> None:
    _enable_writes(sandbox_home)
    writer, index = _make_writer(sandbox_home)

    created = writer.write_card(
        "work",
        "create",
        layer="L0",
        changes={"title": "Shared Plan", "body": "initial"},
        summary="seed plan",
        evidence="test",
    )
    card_id = created["id"]

    reader_a = index.resolve("work", card_id)
    reader_b = index.resolve("work", card_id)
    assert reader_a is not None and reader_b is not None
    assert reader_a.version == reader_b.version

    first_update = writer.write_card(
        "work",
        "update",
        card_id=card_id,
        base_version=reader_a.version,
        changes={"body": "updated by reader A"},
        summary="reader A update",
        evidence="test",
    )
    assert first_update["status"] == "updated"

    with pytest.raises(MemDockError) as exc:
        writer.write_card(
            "work",
            "update",
            card_id=card_id,
            base_version=reader_b.version,
            changes={"body": "stale write by reader B"},
            summary="reader B stale update",
            evidence="test",
        )
    assert exc.value.code == ErrorCode.VERSION_CONFLICT.value

    final_card = index.resolve("work", card_id)
    assert final_card is not None
    assert final_card.body.strip() == "updated by reader A"


def test_allowed_extra_fields_and_forbidden_system_fields(
    sandbox_home: SandboxEnv,
) -> None:
    _enable_writes(sandbox_home, work_extra_fields=["project", "scope_id"])
    writer, index = _make_writer(sandbox_home)

    # Configured extra fields allowed
    created = writer.write_card(
        "work",
        "create",
        layer="L1",
        changes={
            "title": "Extra Field Card",
            "project": "memdock",
            "scope_id": "core",
            "body": "ok",
        },
        summary="create with extras",
        evidence="test",
    )
    card = index.resolve("work", created["id"])
    assert card is not None
    assert card.frontmatter["project"] == "memdock"
    assert card.frontmatter["scope_id"] == "core"

    # Unconfigured extra field rejected
    with pytest.raises(MemDockError) as exc:
        writer.write_card(
            "work",
            "update",
            card_id=created["id"],
            base_version=created["version"],
            changes={"undeclared_field": "nope"},
            summary="try undeclared field",
            evidence="test",
        )
    assert exc.value.code == ErrorCode.INVALID_ARGUMENT.value

    # Every forbidden system field rejected on create and update
    expected_forbidden = {
        "id",
        "space_id",
        "layer",
        "version",
        "path",
        "file_path",
        "workspace",
        "updated",
        "approved",
        "scope",
        "related_cards",
        "imported_from",
        "imported_source_hash",
    }
    assert FORBIDDEN_SYSTEM_FIELDS == expected_forbidden
    assert "profile_hint" in CORE_WRITABLE_FIELDS
    assert "people" in CORE_WRITABLE_FIELDS

    for field in sorted(FORBIDDEN_SYSTEM_FIELDS):
        with pytest.raises(MemDockError) as exc:
            writer.write_card(
                "work",
                "update",
                card_id=created["id"],
                base_version=created["version"],
                changes={field: "tampered"},
                summary=f"try tamper {field}",
                evidence="test",
            )
        assert exc.value.code == ErrorCode.INVALID_ARGUMENT.value

    # Even if a forbidden field is mistakenly placed in allowed_extra_fields, it stays blocked
    _enable_writes(sandbox_home, work_extra_fields=["id", "approved"])
    writer_misconf, _ = _make_writer(sandbox_home)
    with pytest.raises(MemDockError) as exc:
        writer_misconf.write_card(
            "work",
            "update",
            card_id=created["id"],
            base_version=created["version"],
            changes={"id": "m_hacked"},
            summary="try override id",
            evidence="test",
        )
    assert exc.value.code == ErrorCode.INVALID_ARGUMENT.value

    # Setting profile_hint="" removes key cleanly
    _enable_writes(sandbox_home, work_extra_fields=["project", "scope_id"])
    writer2, index2 = _make_writer(sandbox_home)
    hinted = writer2.write_card(
        "work",
        "update",
        card_id=created["id"],
        base_version=created["version"],
        changes={"profile_hint": "prefer concise answers"},
        summary="add hint",
        evidence="test",
    )
    cleared = writer2.write_card(
        "work",
        "update",
        card_id=created["id"],
        base_version=hinted["version"],
        changes={"profile_hint": ""},
        summary="clear hint",
        evidence="test",
    )
    cleared_card = index2.resolve("work", created["id"])
    assert cleared_card is not None
    assert "profile_hint" not in cleared_card.frontmatter
    assert cleared["status"] == "updated"


def test_l0_active_closed_atomic_move_and_reopen(sandbox_home: SandboxEnv) -> None:
    work_root = sandbox_home.spaces["work"]
    (work_root / "L0_Active").mkdir(parents=True, exist_ok=True)
    _enable_writes(sandbox_home)
    writer, index = _make_writer(sandbox_home)

    created = writer.write_card(
        "work",
        "create",
        layer="L0",
        changes={"title": "Release Checklist", "body": "step 1"},
        summary="create active L0",
        evidence="test",
    )
    card_id = created["id"]
    active_file = work_root / "L0_Active" / f"{card_id}.md"
    closed_file = work_root / "L0_Closed" / f"{card_id}.md"
    assert active_file.is_file()
    assert not closed_file.exists()

    # Close -> moves to L0_Closed/
    closed = writer.write_card(
        "work",
        "update",
        card_id=card_id,
        base_version=created["version"],
        changes={"lifecycle": "closed"},
        summary="close task",
        evidence="done",
    )
    assert closed["status"] == "updated"
    assert not active_file.exists()
    assert closed_file.is_file()
    assert index.search("work", query="Release Checklist").items == []

    # Reopen -> moves back to L0_Active/
    reopened = writer.write_card(
        "work",
        "update",
        card_id=card_id,
        base_version=closed["version"],
        changes={"lifecycle": "active"},
        summary="reopen task",
        evidence="follow-up needed",
    )
    assert reopened["status"] == "updated"
    assert active_file.is_file()
    assert not closed_file.exists()
    assert [e.id for e in index.search("work", query="Release Checklist").items] == [card_id]


def test_external_guard_missing_fail_timeout_and_write_error_rollback(
    sandbox_home: SandboxEnv,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work_root = sandbox_home.spaces["work"]
    (work_root / "L0_Active").mkdir(parents=True, exist_ok=True)
    (work_root / "L0_Closed").mkdir(parents=True, exist_ok=True)

    orig_path = sandbox_home.write_card(
        "work",
        "L0_Active/m_guard001.md",
        {
            "id": "m_guard001",
            "title": "Guarded Card",
            "layer": "L0",
            "lifecycle": "active",
            "updated": "2026-04-01",
        },
        "Secret guard body MUST NOT leak.\n",
    )
    orig_bytes = orig_path.read_bytes()
    orig_ver = compute_version(orig_bytes)
    closed_path = work_root / "L0_Closed" / "m_guard001.md"

    # 1. Missing executable -> GUARD_FAILED + rollback
    missing_cmd = [str(tmp_path / "does_not_exist_guard_exe.exe")]
    _enable_writes(sandbox_home, work_guard_command=missing_cmd)
    writer, _ = _make_writer(sandbox_home)
    with pytest.raises(MemDockError) as exc:
        writer.write_card(
            "work",
            "update",
            card_id="m_guard001",
            base_version=orig_ver,
            changes={"lifecycle": "closed", "body": "mutated"},
            summary="move closed",
            evidence="test",
        )
    assert exc.value.code == ErrorCode.GUARD_FAILED.value
    assert "Secret guard body" not in exc.value.message
    _assert_no_private_or_physical_paths(exc.value.message, sandbox_home)
    assert orig_path.is_file()
    assert orig_path.read_bytes() == orig_bytes
    assert not closed_path.exists()

    # 2. Non-zero exit guard -> GUARD_FAILED + rollback (and no body/path leak)
    fail_script = _write_guard_script(
        tmp_path,
        "guard_fail.py",
        "import sys\nsys.stderr.write('Secret guard body leaked stderr')\nsys.exit(3)\n",
    )
    _enable_writes(sandbox_home, work_guard_command=fail_script)
    writer, _ = _make_writer(sandbox_home)
    with pytest.raises(MemDockError) as exc:
        writer.write_card(
            "work",
            "update",
            card_id="m_guard001",
            base_version=orig_ver,
            changes={"lifecycle": "closed", "body": "mutated"},
            summary="move closed fail",
            evidence="test",
        )
    assert exc.value.code == ErrorCode.GUARD_FAILED.value
    assert "Secret guard body" not in exc.value.message
    assert orig_path.is_file()
    assert orig_path.read_bytes() == orig_bytes
    assert not closed_path.exists()

    # 3. External guard failure on delete restores card from trash back to original location
    with pytest.raises(MemDockError) as exc_del:
        writer.write_card(
            "work",
            "delete",
            card_id="m_guard001",
            base_version=orig_ver,
            summary="delete fail",
            evidence="test",
        )
    assert exc_del.value.code == ErrorCode.GUARD_FAILED.value
    assert orig_path.is_file()
    assert orig_path.read_bytes() == orig_bytes

    # 4. Timeout guard -> GUARD_FAILED + rollback
    slow_script = _write_guard_script(
        tmp_path,
        "guard_slow.py",
        "import time\ntime.sleep(5)\n",
    )
    _enable_writes(sandbox_home, work_guard_command=slow_script, work_guard_timeout=1)
    writer, _ = _make_writer(sandbox_home)
    with pytest.raises(MemDockError) as exc:
        writer.write_card(
            "work",
            "update",
            card_id="m_guard001",
            base_version=orig_ver,
            changes={"lifecycle": "closed", "body": "mutated"},
            summary="move closed timeout",
            evidence="test",
        )
    assert exc.value.code == ErrorCode.GUARD_FAILED.value
    assert orig_path.is_file()
    assert orig_path.read_bytes() == orig_bytes
    assert not closed_path.exists()

    # 5. Direct run_core_guard checks (BOM, invalid L1 validity, missing L2 parent_id, dup ID)
    bom_path = work_root / "L1" / "bom.md"
    bom_path.write_bytes(b"\xef\xbb\xbf---\nid: m_bom0001\nlayer: L1\nvalidity: current\n---\nbody\n")
    with pytest.raises(MemDockError) as exc_bom:
        run_core_guard("work", work_root, bom_path, sandbox_home.memory_home)
    assert exc_bom.value.code == ErrorCode.GUARD_FAILED.value
    bom_path.unlink()

    bad_l1 = sandbox_home.write_card(
        "work",
        "L1/bad_val.md",
        {"id": "m_badl1", "title": "Bad L1", "layer": "L1", "validity": "bogus"},
        "body",
    )
    with pytest.raises(MemDockError) as exc_l1:
        run_core_guard("work", work_root, bad_l1, sandbox_home.memory_home)
    assert exc_l1.value.code == ErrorCode.GUARD_FAILED.value
    bad_l1.unlink()

    bad_l2 = sandbox_home.write_card(
        "work",
        "L2/bad_parent.md",
        {"id": "m_badl2", "title": "Bad L2", "layer": "L2", "parent_id": "m_nope"},
        "body",
    )
    with pytest.raises(MemDockError) as exc_l2:
        run_core_guard("work", work_root, bad_l2, sandbox_home.memory_home)
    assert exc_l2.value.code == ErrorCode.GUARD_FAILED.value
    bad_l2.unlink()

    dup_path = sandbox_home.write_card(
        "work",
        "L2/dup_guard.md",
        {"id": "m_guard001", "title": "Dup", "layer": "L2"},
        "body",
    )
    with pytest.raises(MemDockError) as exc_dup:
        run_core_guard("work", work_root, dup_path, sandbox_home.memory_home)
    assert exc_dup.value.code == ErrorCode.GUARD_FAILED.value
    dup_path.unlink()

    # run_external_guard with guard_command=None returns cleanly
    noop_binding = SpaceBinding(workspace=sandbox_home.ws_work, space_id="work")
    run_external_guard(noop_binding, work_root, orig_path, "update")

    # 6. Simulated rollback failure writes FROZEN sentinel and blocks subsequent writes
    _enable_writes(sandbox_home, work_guard_command=None)
    writer_clean, _ = _make_writer(sandbox_home)

    real_replace = os.replace
    call_count = {"n": 0}

    def fail_on_rollback_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        call_count["n"] += 1
        if call_count["n"] >= 2:
            raise OSError("disk full during rollback")
        real_replace(src, dst)

    def failing_verify(_path: Path) -> None:
        raise MemDockError(ErrorCode.GUARD_FAILED, "verify exploded")

    monkeypatch.setattr("memdock.writer.os.replace", fail_on_rollback_replace)
    with pytest.raises(MemDockError) as exc_freeze:
        atomic_write_with_backup(
            sandbox_home.memory_home,
            closed_path,
            b"---\nid: m_guard001\nlayer: L0\nlifecycle: closed\n---\nnew\n",
            backup_id="work_m_guard001",
            old_path=orig_path,
            post_verify=failing_verify,
        )
    assert exc_freeze.value.code == ErrorCode.FROZEN.value

    monkeypatch.undo()
    sentinel = sandbox_home.private_dir / "locks" / "FROZEN"
    assert sentinel.is_file()

    with pytest.raises(MemDockError) as exc_assert:
        assert_not_frozen(sandbox_home.memory_home)
    assert exc_assert.value.code == ErrorCode.FROZEN.value

    with pytest.raises(MemDockError) as exc_blocked:
        writer_clean.write_card(
            "work",
            "create",
            layer="L0",
            changes={"title": "After Freeze"},
            summary="should fail frozen",
            evidence="test",
        )
    assert exc_blocked.value.code == ErrorCode.FROZEN.value

    # Verify standalone write_frozen_sentinel helper works too
    sentinel.unlink()
    write_frozen_sentinel(sandbox_home.memory_home, "manual test freeze")
    assert sentinel.is_file()
    assert "manual test freeze" in sentinel.read_text(encoding="utf-8")


def test_lock_timeout_when_lock_held(sandbox_home: SandboxEnv) -> None:
    _enable_writes(sandbox_home)
    lock_path = sandbox_home.private_dir / "locks" / "space_work.lock"
    writer, _ = _make_writer(sandbox_home, lock_timeout_seconds=0.15)

    entered = threading.Event()
    release = threading.Event()

    def hold_lock() -> None:
        with FileLock(lock_path, timeout_seconds=2.0):
            entered.set()
            release.wait(timeout=2.0)

    thread = threading.Thread(target=hold_lock)
    thread.start()
    try:
        assert entered.wait(timeout=2.0)
        start = time.monotonic()
        with pytest.raises(MemDockError) as exc:
            writer.write_card(
                "work",
                "create",
                layer="L0",
                changes={"title": "Contended Card"},
                summary="contended write",
                evidence="test",
            )
        elapsed = time.monotonic() - start
        assert exc.value.code == ErrorCode.LOCK_TIMEOUT.value
        assert str(lock_path) not in exc.value.message
        assert elapsed >= 0.1
    finally:
        release.set()
        thread.join(timeout=2.0)

    # Lockfile cleaned up on exit; subsequent write succeeds
    assert not lock_path.exists()
    created = writer.write_card(
        "work",
        "create",
        layer="L0",
        changes={"title": "Uncontended Card"},
        summary="after lock release",
        evidence="test",
    )
    assert created["status"] == "created"


def test_stale_lock_recovery_and_write_failure_cleanup(
    sandbox_home: SandboxEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock_path = sandbox_home.private_dir / "locks" / "stale_test.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    # Spawn a short-lived process and wait for exit to obtain a provably dead PID.
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_pid = proc.pid
    proc.wait(timeout=5.0)

    lock_path.write_text(
        json.dumps({"pid": dead_pid, "created_at": time.time() - 5.0}),
        encoding="utf-8",
    )
    with FileLock(lock_path, timeout_seconds=0.5, stale_grace_seconds=0.5):
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
        assert payload["pid"] == os.getpid()
    assert not lock_path.exists()

    # Unparseable fresh lockfile must NOT be reclaimed and must time out cleanly.
    lock_path.write_text("corrupt", encoding="utf-8")
    with pytest.raises(MemDockError) as exc_corrupt:
        with FileLock(lock_path, timeout_seconds=0.08, stale_grace_seconds=0.0):
            pass
    assert exc_corrupt.value.code == ErrorCode.LOCK_TIMEOUT.value
    lock_path.unlink(missing_ok=True)

    # Failure in os.write after O_CREAT|O_EXCL closes fd and removes orphan lockfile.
    def failing_write(_fd: int, _data: bytes) -> int:
        raise OSError("simulated write failure")

    monkeypatch.setattr("memdock.writer.os.write", failing_write)
    with pytest.raises(OSError, match="simulated write failure"):
        with FileLock(lock_path, timeout_seconds=0.5):
            pass
    assert not lock_path.exists()


def test_toctou_version_conflict_and_guard_containment_before_read(
    sandbox_home: SandboxEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_writes(sandbox_home)
    writer, index = _make_writer(sandbox_home)

    created = writer.write_card(
        "work",
        "create",
        layer="L1",
        changes={"title": "TOCTOU Card", "body": "initial body"},
        summary="seed card",
        evidence="test",
    )
    card_id = created["id"]
    orig_card = index.resolve("work", card_id)
    assert orig_card is not None
    backups_dir = sandbox_home.private_dir / "backups"
    trash_dir = sandbox_home.private_dir / "trash"

    # Simulate external modification between index.resolve() and card_path.read_bytes().
    real_resolve = index.resolve

    def mutating_resolve(bound_space: str, target_id: str) -> Any:
        card = real_resolve(bound_space, target_id)
        if card is not None and card.id == card_id:
            card.file_path.write_text(
                card.file_path.read_text(encoding="utf-8") + "\nexternal edit\n",
                encoding="utf-8",
                newline="\n",
            )
        return card

    monkeypatch.setattr(index, "resolve", mutating_resolve)

    with pytest.raises(MemDockError) as upd_exc:
        writer.write_card(
            "work",
            "update",
            card_id=card_id,
            base_version=created["version"],
            changes={"body": "should conflict"},
            summary="toctou update",
            evidence="test",
        )
    assert upd_exc.value.code == ErrorCode.VERSION_CONFLICT.value
    assert list(backups_dir.iterdir()) == []

    # Refresh version and repeat for delete TOCTOU.
    current_ver = compute_version(orig_card.file_path.read_bytes())
    with pytest.raises(MemDockError) as del_exc:
        writer.write_card(
            "work",
            "delete",
            card_id=card_id,
            base_version=current_ver,
            summary="toctou delete",
            evidence="test",
        )
    assert del_exc.value.code == ErrorCode.VERSION_CONFLICT.value
    assert orig_card.file_path.is_file()
    assert list(backups_dir.iterdir()) == []
    assert list(trash_dir.iterdir()) == []

    # Direct atomic_write_with_backup expected_orig_bytes mismatch raises VERSION_CONFLICT.
    with pytest.raises(MemDockError) as aw_exc:
        atomic_write_with_backup(
            sandbox_home.memory_home,
            orig_card.file_path,
            b"---\nid: x\nlayer: L1\nvalidity: current\n---\nnew\n",
            backup_id=f"work_{card_id}",
            expected_orig_bytes=b"stale bytes",
        )
    assert aw_exc.value.code == ErrorCode.VERSION_CONFLICT.value

    # run_core_guard rejects path outside space_root BEFORE calling Path.read_bytes().
    outside_card = sandbox_home.write_card(
        "family",
        "L1/outside.md",
        {"id": "m_out001", "layer": "L1", "validity": "current"},
        "family secret",
    )
    read_called = {"flag": False}
    real_read_bytes = Path.read_bytes

    def guarded_read_bytes(self: Path) -> bytes:
        if self == outside_card:
            read_called["flag"] = True
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    with pytest.raises(MemDockError) as guard_exc:
        run_core_guard("work", sandbox_home.spaces["work"], outside_card, sandbox_home.memory_home)
    assert guard_exc.value.code == ErrorCode.GUARD_FAILED.value
    assert read_called["flag"] is False


def test_l0_move_collision_fails_closed_without_overwriting(
    sandbox_home: SandboxEnv,
) -> None:
    _enable_writes(sandbox_home)
    writer, _ = _make_writer(sandbox_home)

    active_path = sandbox_home.write_card(
        "work",
        "L0_Active/notes.md",
        {
            "id": "m_act00001",
            "title": "Active Notes",
            "layer": "L0",
            "lifecycle": "active",
            "updated": "2026-04-01",
        },
        "Active card content.\n",
    )
    closed_path = sandbox_home.write_card(
        "work",
        "L0_Closed/notes.md",
        {
            "id": "m_cls00001",
            "title": "Closed Notes",
            "layer": "L0",
            "lifecycle": "closed",
            "updated": "2026-03-01",
        },
        "Closed card content.\n",
    )
    active_bytes = active_path.read_bytes()
    closed_bytes = closed_path.read_bytes()
    active_ver = compute_version(active_bytes)
    backups_dir = sandbox_home.private_dir / "backups"

    with pytest.raises(MemDockError) as exc:
        writer.write_card(
            "work",
            "update",
            card_id="m_act00001",
            base_version=active_ver,
            changes={"lifecycle": "closed"},
            summary="close colliding card",
            evidence="test",
        )
    assert exc.value.code == ErrorCode.GUARD_FAILED.value
    _assert_no_private_or_physical_paths(exc.value.message, sandbox_home)
    assert "Active card content" not in exc.value.message
    assert "Closed card content" not in exc.value.message
    assert active_path.is_file()
    assert closed_path.is_file()
    assert active_path.read_bytes() == active_bytes
    assert closed_path.read_bytes() == closed_bytes
    assert list(backups_dir.iterdir()) == []

    # Direct atomic_write_with_backup move also fails closed on existing destination
    with pytest.raises(MemDockError) as exc_direct:
        atomic_write_with_backup(
            sandbox_home.memory_home,
            closed_path,
            b"---\nid: m_act00001\nlayer: L0\nlifecycle: closed\n---\noverwrite\n",
            backup_id="work_m_act00001",
            old_path=active_path,
        )
    assert exc_direct.value.code == ErrorCode.GUARD_FAILED.value
    _assert_no_private_or_physical_paths(exc_direct.value.message, sandbox_home)
    assert active_path.read_bytes() == active_bytes
    assert closed_path.read_bytes() == closed_bytes
    assert list(backups_dir.iterdir()) == []


def test_delete_and_rollback_handle_cross_device_exdev_and_winerror17(
    sandbox_home: SandboxEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import errno as _errno

    _enable_writes(sandbox_home)
    writer, index = _make_writer(sandbox_home)

    created = writer.write_card(
        "work",
        "create",
        layer="L1",
        changes={"title": "Cross Device Card", "body": "important body"},
        summary="seed",
        evidence="test",
    )
    card_id = created["id"]
    card_path = index.resolve("work", card_id).file_path
    orig_bytes = card_path.read_bytes()

    real_replace = os.replace
    triggered = {"count": 0}

    def fake_exdev_replace(src: Path | str, dst: Path | str) -> None:
        src_p, dst_p = Path(src), Path(dst)
        # Simulate cross-device error when moving between space dir and trash dir
        if ".memdock_tmp_" not in src_p.name and src_p.parent != dst_p.parent:
            triggered["count"] += 1
            if triggered["count"] == 1:
                raise OSError(_errno.EXDEV, "Invalid cross-device link")
            class _FakeWinError17(OSError):
                winerror = 17

            raise _FakeWinError17(0, "Cannot move to a different disk drive")
        real_replace(src, dst)

    # First test: guard fails after EXDEV move -> rollback hits WinError 17 and still restores!
    def failing_guard(_binding: object, _space_root: Path, _card: Path, action: str) -> None:
        if action == "delete":
            raise MemDockError(ErrorCode.GUARD_FAILED, "guard rejected delete")

    monkeypatch.setattr("memdock.writer.os.replace", fake_exdev_replace)
    monkeypatch.setattr("memdock.writer.run_external_guard", failing_guard)
    cfg = load_config(sandbox_home.memory_home)
    cfg_with_guard = HubConfig(
        memory_home=cfg.memory_home,
        read_only=cfg.read_only,
        profile=cfg.profile,
        bindings=tuple(
            SpaceBinding(
                workspace=b.workspace,
                space_id=b.space_id,
                read_only=b.read_only,
                allowed_extra_fields=b.allowed_extra_fields,
                guard_command=("dummy-guard",) if b.space_id == "work" else b.guard_command,
                guard_timeout_seconds=b.guard_timeout_seconds,
                storage_mode=b.storage_mode,
                memory_subdir=b.memory_subdir,
                preset=b.preset,
                client=b.client,
                clients=b.clients,
            )
            for b in cfg.bindings
        ),
    )
    writer_guard = MemoryWriter(cfg_with_guard, index, host_approval_verified=True)

    with pytest.raises(MemDockError) as exc_guard:
        writer_guard.write_card(
            "work",
            "delete",
            card_id=card_id,
            base_version=created["version"],
            summary="delete rejected",
            evidence="test",
        )
    assert exc_guard.value.code == ErrorCode.GUARD_FAILED.value
    assert triggered["count"] == 2
    assert card_path.is_file()
    assert card_path.read_bytes() == orig_bytes
    assert list((sandbox_home.private_dir / "trash").glob("*.md")) == []
    assert not (sandbox_home.private_dir / "locks" / "FROZEN").exists()

    # Second test: unlink failure after EXDEV copy+replace rolls back dst so no duplicate exists
    from memdock.writer import _safe_replace_file

    src_file = sandbox_home.spaces["work"] / "L1" / "exdev_src.md"
    dst_file = sandbox_home.private_dir / "trash" / "exdev_dst.md"
    dst_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_bytes(b"hello exdev")

    real_unlink = Path.unlink

    def fail_src_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == src_file:
            raise OSError("simulated unlink failure")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", fail_src_unlink)
    with pytest.raises(OSError, match="simulated unlink failure"):
        _safe_replace_file(src_file, dst_file)
    assert src_file.is_file()
    assert not dst_file.exists()

    # Third test: normal delete across EXDEV succeeds cleanly
    monkeypatch.setattr(Path, "unlink", real_unlink)
    deleted = writer.write_card(
        "work",
        "delete",
        card_id=card_id,
        base_version=created["version"],
        summary="delete succeeds",
        evidence="test",
    )
    assert deleted["status"] == "deleted"
    assert not card_path.exists()
    trash_files = list((sandbox_home.private_dir / "trash").glob("*.md"))
    assert len(trash_files) == 1
    assert trash_files[0].read_bytes() == orig_bytes


def test_people_field_validation_and_incremental_resolution(
    sandbox_home: SandboxEnv,
) -> None:
    from memdock.config import PeopleConfig
    from memdock.people import PeopleStore

    _enable_writes(sandbox_home)
    cfg = load_config(sandbox_home.memory_home)
    people_cfg = HubConfig(
        memory_home=cfg.memory_home,
        read_only=cfg.read_only,
        profile=cfg.profile,
        people=PeopleConfig(read_only=False),
        digest=cfg.digest,
        bindings=cfg.bindings,
    )
    people_store = PeopleStore(people_cfg, host_approval_verified=True)
    p1 = people_store.write_person(
        "create",
        changes={"name": "Alice Zhang", "org": "Acme"},
        summary="create alice",
        evidence="test",
    )
    p2 = people_store.write_person(
        "create",
        changes={"name": "Bob Li", "org": "Beta"},
        summary="create bob",
        evidence="test",
    )
    p3 = people_store.write_person(
        "create",
        changes={"name": "Carol Wang", "org": "Gamma"},
        summary="create carol",
        evidence="test",
    )
    pid1, pid2, pid3 = p1["id"], p2["id"], p3["id"]

    writer, index = _make_writer(sandbox_home)

    # 1. people_access="none" rejects explicit people on create and update
    with pytest.raises(MemDockError) as exc_create_none:
        writer.write_card(
            "work",
            "create",
            layer="L0",
            changes={"title": "Blocked People Create", "people": [pid1]},
            summary="create with people when disabled",
            evidence="test",
        )
    assert exc_create_none.value.code == ErrorCode.INVALID_ARGUMENT.value
    assert "people_access='none'" in exc_create_none.value.message

    # Pre-existing card with people on disk can still be updated in body/title when people_access="none"
    existing_path = sandbox_home.write_card(
        "work",
        "L0/m_prepeople.md",
        {
            "id": "m_prepeople",
            "title": "Pre-existing People Card",
            "layer": "L0",
            "lifecycle": "active",
            "people": [pid1],
            "updated": "2026-04-01",
        },
        "Original body.\n",
    )
    pre_ver = compute_version(existing_path.read_bytes())

    with pytest.raises(MemDockError) as exc_upd_none:
        writer.write_card(
            "work",
            "update",
            card_id="m_prepeople",
            base_version=pre_ver,
            changes={"people": [pid1, pid2]},
            summary="update people when disabled",
            evidence="test",
            people_access="none",
        )
    assert exc_upd_none.value.code == ErrorCode.INVALID_ARGUMENT.value

    upd_body_none = writer.write_card(
        "work",
        "update",
        card_id="m_prepeople",
        base_version=pre_ver,
        changes={"body": "Updated body while people_access is none.\n"},
        summary="update body without touching people",
        evidence="test",
        people_access="none",
    )
    assert upd_body_none["status"] == "updated"
    reloaded = index.resolve("work", "m_prepeople")
    assert reloaded is not None
    assert reloaded.frontmatter["people"] == [pid1]

    # 2. Invalid people payloads rejected with INVALID_ARGUMENT
    for bad_people in (
        pid1,
        None,
        123,
        [123],
        [""],
        ["m_12345678"],
        ["p_UPPERCASE"],
        ["p_not_hex!"],
    ):
        with pytest.raises(MemDockError) as exc_bad:
            writer.write_card(
                "work",
                "create",
                layer="L0",
                changes={"title": "Bad People Shape", "people": bad_people},
                summary="bad people format",
                evidence="test",
                people_access="read_write",
            )
        assert exc_bad.value.code == ErrorCode.INVALID_ARGUMENT.value

    # 3. people_access="read_only" and "read_write" accept existing p_xxxx (deduplicated) and reject missing
    created_ro = writer.write_card(
        "work",
        "create",
        layer="L0",
        changes={
            "title": "Read-Only People Ref",
            "people": [pid2, pid1, pid2],
            "body": "Discussed architecture.",
        },
        summary="create card referencing people under read_only",
        evidence="test",
        people_access="read_only",
    )
    card_ro = index.resolve("work", created_ro["id"])
    assert card_ro is not None
    assert card_ro.frontmatter["people"] == [pid2, pid1]

    with pytest.raises(MemDockError) as exc_missing:
        writer.write_card(
            "work",
            "create",
            layer="L0",
            changes={"title": "Missing Person Ref", "people": [pid1, "p_deadbeef"]},
            summary="create with missing person",
            evidence="test",
            people_access="read_write",
        )
    assert exc_missing.value.code == ErrorCode.INVALID_ARGUMENT.value
    assert "p_deadbeef" in exc_missing.value.message

    # 4. Stale deleted-person tolerance: soft-delete pid1, then update body, add pid3, remove pid1, or clear []
    del_res = people_store.write_person(
        "delete",
        person_id=pid1,
        base_version=p1["version"],
        summary="soft-delete alice",
        evidence="test",
    )
    assert del_res["status"] == "deleted"

    # Body update without touching people succeeds
    upd_after_del = writer.write_card(
        "work",
        "update",
        card_id=created_ro["id"],
        base_version=created_ro["version"],
        changes={"body": "Updated body after Alice was deleted.\n"},
        summary="update body with stale person ref",
        evidence="test",
        people_access="read_write",
    )
    assert upd_after_del["status"] == "updated"

    # Keeping stale pid1 while adding existing pid3 succeeds; adding non-existent p_deadbeef fails
    with pytest.raises(MemDockError) as exc_add_missing:
        writer.write_card(
            "work",
            "update",
            card_id=created_ro["id"],
            base_version=upd_after_del["version"],
            changes={"people": [pid2, pid1, "p_deadbeef"]},
            summary="add missing person",
            evidence="test",
            people_access="read_write",
        )
    assert exc_add_missing.value.code == ErrorCode.INVALID_ARGUMENT.value

    upd_add_p3 = writer.write_card(
        "work",
        "update",
        card_id=created_ro["id"],
        base_version=upd_after_del["version"],
        changes={"people": [pid2, pid1, pid3, pid1]},
        summary="add carol while keeping stale alice",
        evidence="test",
        people_access="read_write",
    )
    assert upd_add_p3["status"] == "updated"
    card_with_p3 = index.resolve("work", created_ro["id"])
    assert card_with_p3 is not None
    assert card_with_p3.frontmatter["people"] == [pid2, pid1, pid3]

    # Removing stale pid1 succeeds
    upd_remove_stale = writer.write_card(
        "work",
        "update",
        card_id=created_ro["id"],
        base_version=upd_add_p3["version"],
        changes={"people": [pid2, pid3]},
        summary="remove stale alice",
        evidence="test",
        people_access="read_only",
    )
    assert upd_remove_stale["status"] == "updated"
    card_no_stale = index.resolve("work", created_ro["id"])
    assert card_no_stale is not None
    assert card_no_stale.frontmatter["people"] == [pid2, pid3]

    # Empty list [] clears people
    upd_clear = writer.write_card(
        "work",
        "update",
        card_id=created_ro["id"],
        base_version=upd_remove_stale["version"],
        changes={"people": []},
        summary="clear people",
        evidence="test",
        people_access="read_write",
    )
    assert upd_clear["status"] == "updated"
    card_cleared = index.resolve("work", created_ro["id"])
    assert card_cleared is not None
    assert card_cleared.frontmatter["people"] == []


def test_provenance_and_related_cards_forbidden_but_preserved_on_disk(
    sandbox_home: SandboxEnv,
) -> None:
    _enable_writes(sandbox_home)
    writer, index = _make_writer(sandbox_home)

    # Seed an imported card with provenance fields on disk
    imported_path = sandbox_home.write_card(
        "work",
        "L1/m_imp0001.md",
        {
            "id": "m_imp0001",
            "title": "Imported Note",
            "layer": "L1",
            "validity": "current",
            "imported_from": "notes/arch.md",
            "imported_source_hash": "0123456789abcdef",
            "updated": "2026-04-01",
        },
        "Initial imported content.\n",
    )
    orig_ver = compute_version(imported_path.read_bytes())

    # Attempting to write related_cards, imported_from, or imported_source_hash fails on create & update
    for protected_field in ("related_cards", "imported_from", "imported_source_hash"):
        with pytest.raises(MemDockError) as exc_create:
            writer.write_card(
                "work",
                "create",
                layer="L1",
                changes={"title": "Tamper Create", protected_field: "spoofed"},
                summary=f"tamper create {protected_field}",
                evidence="test",
            )
        assert exc_create.value.code == ErrorCode.INVALID_ARGUMENT.value

        with pytest.raises(MemDockError) as exc_update:
            writer.write_card(
                "work",
                "update",
                card_id="m_imp0001",
                base_version=orig_ver,
                changes={protected_field: "spoofed"},
                summary=f"tamper update {protected_field}",
                evidence="test",
            )
        assert exc_update.value.code == ErrorCode.INVALID_ARGUMENT.value

    # Normal body update preserves existing on-disk provenance fields untouched
    updated = writer.write_card(
        "work",
        "update",
        card_id="m_imp0001",
        base_version=orig_ver,
        changes={"body": "Refined imported content.\n"},
        summary="update imported card body",
        evidence="test",
    )
    assert updated["status"] == "updated"
    card = index.resolve("work", "m_imp0001")
    assert card is not None
    assert card.frontmatter["imported_from"] == "notes/arch.md"
    assert card.frontmatter["imported_source_hash"] == "0123456789abcdef"



