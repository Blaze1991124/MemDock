"""Tests for the offline human admin CLI (`memdock-admin` / `memdock.admin`)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import pytest

from conftest import SandboxEnv
from memdock.admin import (
    doctor,
    list_backups,
    list_trash,
    restore_backup,
    restore_trash,
    unfreeze,
    unlock_stale,
)
from memdock.bind import bind_workspace
from memdock.config import load_config
from memdock.errors import ErrorCode, MemDockError
from memdock.index import ScanIndexBackend
from memdock.writer import MemoryWriter, write_frozen_sentinel

REPO_ROOT = Path(__file__).resolve().parents[1]


def _dead_pid() -> int:
    """Spawn a trivial subprocess, wait for exit, and return its provably dead PID."""
    proc = subprocess.Popen(
        [sys.executable, "-c", "pass"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    proc.wait(timeout=10)
    return proc.pid


def _run_admin(*args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-m", "memdock.admin", *args],
        capture_output=True,
        check=False,
        timeout=15,
    )


def _setup_bound_writable_space(tmp_path: Path) -> tuple[Path, Path]:
    mem_home = tmp_path / "MemoryHome"
    ws = tmp_path / "WorkSpace"
    ws.mkdir()
    bind_workspace(
        mem_home,
        ws,
        "work",
        memdock_repo=REPO_ROOT,
        read_only=False,
        write_policy="ask_delete_only",
    )
    return mem_home, ws


def _make_writer(mem_home: Path) -> tuple[MemoryWriter, ScanIndexBackend]:
    cfg = load_config(mem_home)
    idx = ScanIndexBackend(mem_home)
    return MemoryWriter(cfg, idx, host_approval_verified=True), idx


def test_doctor_healthy_and_unhealthy_states(tmp_path: Path) -> None:
    # Missing config.toml -> unhealthy, config_valid=False
    empty_home = tmp_path / "EmptyHome"
    empty_home.mkdir()
    missing_report = doctor(empty_home)
    assert missing_report["healthy"] is False
    assert missing_report["config_valid"] is False
    assert missing_report["config_error"] is not None
    assert missing_report["alignment"]["aligned"] is False

    # Bound healthy hub -> healthy=True
    mem_home, ws = _setup_bound_writable_space(tmp_path)
    report = doctor(mem_home)
    assert report["healthy"] is True
    assert report["config_valid"] is True
    assert report["global_read_only"] is False
    assert report["profile_read_only"] is True
    assert report["spaces"] == {"work": False}
    assert report["frozen"] is False
    assert report["frozen_reason"] is None
    assert report["locks"] == []
    assert report["trash_count"] == 0
    assert report["backup_count"] == 0
    assert report["alignment"]["aligned"] is True

    # Live-PID lock does NOT mark doctor unhealthy due to dead stale locks
    locks_dir = mem_home / "private" / "locks"
    live_lock = locks_dir / "space_live.lock"
    live_lock.write_text(
        json.dumps({"pid": os.getpid(), "created_at": time.time()}),
        encoding="utf-8",
    )
    live_report = doctor(mem_home)
    assert live_report["healthy"] is True
    assert len(live_report["locks"]) == 1
    assert live_report["locks"][0]["pid"] == os.getpid()
    assert live_report["locks"][0]["alive"] is True
    assert live_report["locks"][0]["stale"] is False

    # Dead-PID lock -> unhealthy
    dead = _dead_pid()
    dead_lock = locks_dir / "space_dead.lock"
    dead_lock.write_text(
        json.dumps({"pid": dead, "created_at": time.time() - 60}),
        encoding="utf-8",
    )
    dead_report = doctor(mem_home)
    assert dead_report["healthy"] is False
    dead_entry = next(item for item in dead_report["locks"] if item["file"] == "space_dead.lock")
    assert dead_entry["pid"] == dead
    assert dead_entry["alive"] is False
    assert dead_entry["stale"] is True
    dead_lock.unlink()
    live_lock.unlink()

    # Frozen sentinel -> unhealthy with frozen_reason
    write_frozen_sentinel(mem_home, "rollback_failed: OSError")
    frozen_report = doctor(mem_home)
    assert frozen_report["healthy"] is False
    assert frozen_report["frozen"] is True
    assert "rollback_failed: OSError" in (frozen_report["frozen_reason"] or "")
    assert unfreeze(mem_home) == {"was_frozen": True}
    assert unfreeze(mem_home) == {"was_frozen": False}

    # Alignment drift -> unhealthy
    mcp_path = ws / ".agents" / "plugins" / "memory-hub-work" / "mcp_config.json"
    mcp_data = json.loads(mcp_path.read_text(encoding="utf-8"))
    ws_idx = mcp_data["mcpServers"]["work"]["args"].index("--workspace")
    mcp_data["mcpServers"]["work"]["args"][ws_idx + 1] = str(tmp_path)
    mcp_path.write_text(json.dumps(mcp_data), encoding="utf-8")
    drift_report = doctor(mem_home)
    assert drift_report["healthy"] is False
    assert drift_report["alignment"]["aligned"] is False

    # Corrupt config.toml -> unhealthy cleanly
    (mem_home / "config.toml").write_text("read_only = [broken", encoding="utf-8")
    corrupt_report = doctor(mem_home)
    assert corrupt_report["healthy"] is False
    assert corrupt_report["config_valid"] is False
    assert corrupt_report["config_error"] is not None


def test_trash_list_and_restore_round_trip(tmp_path: Path) -> None:
    mem_home, _ws = _setup_bound_writable_space(tmp_path)
    writer, _idx = _make_writer(mem_home)

    c1 = writer.write_card(
        "work",
        "create",
        layer="L0",
        changes={"title": "First Card", "body": "First body 中文"},
        summary="create first",
        evidence="test",
    )
    c2 = writer.write_card(
        "work",
        "create",
        layer="L1",
        changes={"title": "Second Card", "body": "Second body"},
        summary="create second",
        evidence="test",
    )

    orig_path = mem_home / "spaces" / "work" / "L0" / f"{c1['id']}.md"
    orig_bytes = orig_path.read_bytes()

    writer.write_card(
        "work",
        "delete",
        card_id=c1["id"],
        base_version=c1["version"],
        summary="delete first",
        evidence="test",
    )
    time.sleep(0.02)
    writer.write_card(
        "work",
        "delete",
        card_id=c2["id"],
        base_version=c2["version"],
        summary="delete second",
        evidence="test",
    )

    assert not orig_path.exists()
    items = list_trash(mem_home)
    assert len(items) == 2
    # Newest-first
    assert items[0]["card_id"] == c2["id"]
    assert items[1]["card_id"] == c1["id"]
    assert items[1]["space_id"] == "work"
    assert items[1]["layer"] == "L0"
    assert items[1]["rel_path"] == f"L0/{c1['id']}.md"
    assert items[1]["has_meta"] is True
    assert items[1]["size_bytes"] == len(orig_bytes)

    # Restore exact original bytes; trash .md and .meta.json removed
    c1_trash = items[1]["filename"]
    res = restore_trash(mem_home, c1_trash)
    assert res["status"] == "restored"
    assert res["card_id"] == c1["id"]
    assert res["overwrote"] is False
    assert orig_path.read_bytes() == orig_bytes
    assert not (mem_home / "private" / "trash" / c1_trash).exists()
    assert not (
        mem_home / "private" / "trash" / Path(c1_trash).with_suffix(".meta.json").name
    ).exists()

    # Refuse overwrite without --force; succeed with --force and save pre-restore backup
    c2_trash = items[0]["filename"]
    c2_path = mem_home / "spaces" / "work" / "L1" / f"{c2['id']}.md"
    c2_trash_bytes = (mem_home / "private" / "trash" / c2_trash).read_bytes()
    c2_path.write_text(
        f"---\nid: {c2['id']}\ntitle: Conflict\nlayer: L1\nvalidity: current\n---\nconflict\n",
        encoding="utf-8",
    )
    with pytest.raises(MemDockError) as exc:
        restore_trash(mem_home, c2_trash, force=False)
    assert exc.value.code == ErrorCode.GUARD_FAILED
    assert (mem_home / "private" / "trash" / c2_trash).exists()
    assert "conflict" in c2_path.read_text(encoding="utf-8")

    forced = restore_trash(mem_home, c2_trash, force=True)
    assert forced["overwrote"] is True
    assert forced["backup_file"] is not None
    assert (mem_home / "private" / "backups" / forced["backup_file"]).is_file()
    assert c2_path.read_bytes() == c2_trash_bytes

    # Missing .meta.json sidecar rejected
    orphan = mem_home / "private" / "trash" / "orphan.md"
    orphan.write_text("no sidecar", encoding="utf-8")
    with pytest.raises(MemDockError) as exc_meta:
        restore_trash(mem_home, "orphan.md")
    assert exc_meta.value.code == ErrorCode.INVALID_ARGUMENT

    # Traversal / unsafe filename rejected
    for bad_name in ("../evil.md", "sub/evil.md", "sub\\evil.md", ".hidden.md", "not_md.txt"):
        with pytest.raises(MemDockError) as exc_bad:
            restore_trash(mem_home, bad_name)
        assert exc_bad.value.code == ErrorCode.INVALID_ARGUMENT


def test_backups_list_restore_and_rollback(tmp_path: Path) -> None:
    mem_home, _ws = _setup_bound_writable_space(tmp_path)
    writer, _idx = _make_writer(mem_home)

    created = writer.write_card(
        "work",
        "create",
        layer="L1",
        changes={"title": "Policy", "body": "v1 content"},
        summary="create",
        evidence="test",
    )
    card_path = mem_home / "spaces" / "work" / "L1" / f"{created['id']}.md"
    v1_bytes = card_path.read_bytes()

    writer.write_card(
        "work",
        "update",
        card_id=created["id"],
        base_version=created["version"],
        changes={"body": "v2 content"},
        summary="update",
        evidence="test",
    )
    v2_bytes = card_path.read_bytes()
    assert v2_bytes != v1_bytes

    # Add a .md file inside private/backups/config/ to confirm listing includes it
    cfg_bkp_dir = mem_home / "private" / "backups" / "config"
    cfg_bkp_dir.mkdir(parents=True, exist_ok=True)
    time.sleep(0.02)
    extra_cfg_md = cfg_bkp_dir / "note.md"
    extra_cfg_md.write_text("config note\n", encoding="utf-8")

    backups = list_backups(mem_home)
    assert len(backups) == 2
    assert backups[0]["filename"] == "config/note.md"
    v1_backup = backups[1]["filename"]
    assert backups[1]["size_bytes"] == len(v1_bytes)
    assert backups[1]["mtime"]

    # Refuse overwrite without force
    with pytest.raises(MemDockError) as exc_exists:
        restore_backup(mem_home, v1_backup, "work", f"L1/{created['id']}.md", force=False)
    assert exc_exists.value.code == ErrorCode.GUARD_FAILED
    assert card_path.read_bytes() == v2_bytes

    # Force overwrite backs up v2 first and restores v1 bytes
    res = restore_backup(mem_home, v1_backup, "work", f"L1/{created['id']}.md", force=True)
    assert res["overwrote"] is True
    assert res["pre_restore_backup"] is not None
    assert (mem_home / "private" / "backups" / res["pre_restore_backup"]).read_bytes() == v2_bytes
    assert card_path.read_bytes() == v1_bytes
    # Original backup file remains intact
    assert (mem_home / "private" / "backups" / v1_backup).is_file()

    # Path traversal blocked for backup_filename and rel_path
    for bad_bkp in ("../secret.md", "config/note.md", "a\\b.md", "bad.txt", ".dot.md"):
        with pytest.raises(MemDockError) as exc_b:
            restore_backup(mem_home, bad_bkp, "work", f"L1/{created['id']}.md", force=True)
        assert exc_b.value.code == ErrorCode.INVALID_ARGUMENT

    for bad_rel in ("../escape.md", "L1/../../escape.md", str(tmp_path / "abs.md"), "misc/a.md", "L1/a.txt"):
        with pytest.raises(MemDockError) as exc_r:
            restore_backup(mem_home, v1_backup, "work", bad_rel, force=True)
        assert exc_r.value.code == ErrorCode.INVALID_ARGUMENT

    # Corrupt backup fails load_card and rolls back target to previous bytes
    bad_bkp = mem_home / "private" / "backups" / "bad_utf8.md"
    bad_bkp.write_bytes(b"\xff\xfe\x00invalid")
    with pytest.raises(MemDockError):
        restore_backup(mem_home, "bad_utf8.md", "work", f"L1/{created['id']}.md", force=True)
    assert card_path.read_bytes() == v1_bytes


def test_unlock_stale_preserves_live_unless_force(sandbox_home: SandboxEnv) -> None:
    locks_dir = sandbox_home.private_dir / "locks"
    dead_lock = locks_dir / "space_dead.lock"
    live_lock = locks_dir / "space_live.lock"
    corrupt_lock = locks_dir / "space_corrupt.lock"

    dead_lock.write_text(
        json.dumps({"pid": _dead_pid(), "created_at": time.time() - 60}),
        encoding="utf-8",
    )
    live_lock.write_text(
        json.dumps({"pid": os.getpid(), "created_at": time.time()}),
        encoding="utf-8",
    )
    corrupt_lock.write_text("{not-json", encoding="utf-8")

    res = unlock_stale(sandbox_home.memory_home, force=False)
    assert res["removed"] == ["space_dead.lock"]
    assert sorted(res["skipped_live"]) == ["space_corrupt.lock", "space_live.lock"]
    assert not dead_lock.exists()
    assert live_lock.exists()
    assert corrupt_lock.exists()

    res_force = unlock_stale(sandbox_home.memory_home, force=True)
    assert sorted(res_force["removed"]) == ["space_corrupt.lock", "space_live.lock"]
    assert res_force["skipped_live"] == []
    assert not live_lock.exists()
    assert not corrupt_lock.exists()


def test_admin_cli_subprocess_json(tmp_path: Path) -> None:
    mem_home, _ws = _setup_bound_writable_space(tmp_path)

    # Healthy doctor exits 0
    proc_ok = _run_admin("doctor", "--memory-home", str(mem_home), "--json")
    assert proc_ok.returncode == 0, proc_ok.stderr.decode("utf-8", errors="replace")
    doc_ok = json.loads(proc_ok.stdout.decode("utf-8"))
    assert doc_ok["healthy"] is True

    # Freeze -> doctor exits 2
    write_frozen_sentinel(mem_home, "manual_test")
    proc_bad = _run_admin("doctor", "--memory-home", str(mem_home), "--json")
    assert proc_bad.returncode == 2
    assert json.loads(proc_bad.stdout.decode("utf-8"))["frozen"] is True

    # Unfreeze -> exits 0
    proc_unfreeze = _run_admin("unfreeze", "--memory-home", str(mem_home), "--json")
    assert proc_unfreeze.returncode == 0
    assert json.loads(proc_unfreeze.stdout.decode("utf-8")) == {"was_frozen": True}

    # Create -> update -> delete, then exercise trash/backups/unlock CLI commands
    writer, _idx = _make_writer(mem_home)
    c = writer.write_card(
        "work",
        "create",
        layer="L0",
        changes={"title": "CLI Card", "body": "initial"},
        summary="create",
        evidence="test",
    )
    u = writer.write_card(
        "work",
        "update",
        card_id=c["id"],
        base_version=c["version"],
        changes={"body": "updated"},
        summary="update",
        evidence="test",
    )
    writer.write_card(
        "work",
        "delete",
        card_id=c["id"],
        base_version=u["version"],
        summary="delete",
        evidence="test",
    )

    p_tl = _run_admin("trash", "list", "--memory-home", str(mem_home), "--json")
    assert p_tl.returncode == 0
    t_items = json.loads(p_tl.stdout.decode("utf-8"))
    assert len(t_items) == 1

    p_tr = _run_admin(
        "trash", "restore", "--memory-home", str(mem_home), "--file", t_items[0]["filename"], "--json"
    )
    assert p_tr.returncode == 0, p_tr.stderr.decode("utf-8", errors="replace")
    assert json.loads(p_tr.stdout.decode("utf-8"))["status"] == "restored"

    p_bl = _run_admin("backups", "list", "--memory-home", str(mem_home), "--json")
    assert p_bl.returncode == 0
    b_items = json.loads(p_bl.stdout.decode("utf-8"))
    assert len(b_items) >= 1

    p_br = _run_admin(
        "backups",
        "restore",
        "--memory-home",
        str(mem_home),
        "--file",
        b_items[-1]["filename"],
        "--space-id",
        "work",
        "--rel-path",
        f"L0/{c['id']}.md",
        "--force",
        "--json",
    )
    assert p_br.returncode == 0, p_br.stderr.decode("utf-8", errors="replace")
    assert json.loads(p_br.stdout.decode("utf-8"))["status"] == "restored"
    restored_text = (mem_home / "spaces" / "work" / "L0" / f"{c['id']}.md").read_text(encoding="utf-8")
    assert "initial" in restored_text

    # Dead lock unlock CLI
    dead_lock = mem_home / "private" / "locks" / "stale.lock"
    dead_lock.write_text(json.dumps({"pid": _dead_pid(), "created_at": 1}), encoding="utf-8")
    p_ul = _run_admin("unlock", "--memory-home", str(mem_home), "--json")
    assert p_ul.returncode == 0
    assert json.loads(p_ul.stdout.decode("utf-8"))["removed"] == ["stale.lock"]

    # Invalid filename exits 1 with [ERROR] on stderr
    p_err = _run_admin("trash", "restore", "--memory-home", str(mem_home), "--file", "../bad.md")
    assert p_err.returncode == 1
    assert b"[ERROR]" in p_err.stderr


def test_list_backups_includes_config_toml_and_matches_doctor_count(tmp_path: Path) -> None:
    mem_home, _ws = _setup_bound_writable_space(tmp_path)
    writer, _idx = _make_writer(mem_home)
    created = writer.write_card(
        "work",
        "create",
        layer="L1",
        changes={"title": "Cfg Backup Test", "body": "v1"},
        summary="create",
        evidence="test",
    )
    writer.write_card(
        "work",
        "update",
        card_id=created["id"],
        base_version=created["version"],
        changes={"body": "v2"},
        summary="update",
        evidence="test",
    )

    cfg_bkp_dir = mem_home / "private" / "backups" / "config"
    cfg_bkp_dir.mkdir(parents=True, exist_ok=True)
    time.sleep(0.02)
    toml_backup = cfg_bkp_dir / "20261223T000000_000000Z_config.toml"
    toml_backup.write_text("read_only = true\n", encoding="utf-8")

    backups = list_backups(mem_home)
    names = [item["filename"] for item in backups]
    assert names[0] == f"config/{toml_backup.name}"
    assert any(name.endswith(".md") and not name.startswith("config/") for name in names)

    doc = doctor(mem_home)
    assert doc["backup_count"] == len(backups)

    # .toml backups are listed read-only; restore_backup rejects them cleanly
    with pytest.raises(MemDockError) as exc_toml:
        restore_backup(
            mem_home,
            f"config/{toml_backup.name}",
            "work",
            f"L1/{created['id']}.md",
            force=True,
        )
    assert exc_toml.value.code == ErrorCode.INVALID_ARGUMENT

