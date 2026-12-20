"""TDD tests for Task 8: offline BlazeBrain inspect/stage migration CLI."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

import pytest

from memdock.cards import load_card
from memdock.errors import ErrorCode, MemDockError
from memdock.frontmatter import parse_document
from memdock.index import ScanIndexBackend


def _snapshot_tree(root: Path) -> dict[str, str]:
    """Return relative POSIX path -> SHA-256 hex digest for every file under root."""
    snapshot: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            snapshot[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return snapshot


def _build_synthetic_blazebrain(source_dir: Path) -> dict[str, Any]:
    """Create a synthetic 154-Markdown BlazeBrain-shaped corpus (no private data)."""
    l0_active = source_dir / "L0_Active"
    l0_closed = source_dir / "L0_Closed"
    l1_dir = source_dir / "L1"
    l0_active.mkdir(parents=True, exist_ok=True)
    l0_closed.mkdir(parents=True, exist_ok=True)
    l1_dir.mkdir(parents=True, exist_ok=True)

    # 14 L0_Active cards (no id, mix of business_fact_as_of presence, custom fields)
    for idx in range(14):
        as_of_line = (
            f"business_fact_as_of: 2026-12-{(idx % 20) + 1:02d}\n" if idx < 10 else ""
        )
        content = (
            "---\n"
            f"title: 活跃项目卡 {idx + 1}\n"
            "lifecycle: active\n"
            "project: synth_proj\n"
            "scope_id: synth_scope\n"
            "owner: synth_owner\n"
            "custom_legacy_field: keep_me\n"
            f"tags: [合成, 进度]\n"
            f"{as_of_line}"
            "updated: 2026-12-15\n"
            "---\n"
            f"## 当前状态\n合成活跃项目 {idx + 1} 推进中。\n"
        )
        (l0_active / f"active_{idx:02d}.md").write_text(
            content, encoding="utf-8", newline="\n"
        )

    # 6 L0_Closed cards
    for idx in range(6):
        content = (
            "---\n"
            f"title: 已结项卡 {idx + 1}\n"
            "lifecycle: closed\n"
            "custom_closed_meta: preserved\n"
            "updated: 2026-10-01\n"
            "---\n"
            f"合成已结项内容 {idx + 1}。\n"
        )
        (l0_closed / f"closed_{idx:02d}.md").write_text(
            content, encoding="utf-8", newline="\n"
        )

    # 23 current L1 cards
    for idx in range(23):
        as_of_line = (
            f"business_fact_as_of: 2026-11-{(idx % 20) + 1:02d}\n" if idx < 18 else ""
        )
        content = (
            "---\n"
            f"title: 当前规则 {idx + 1}\n"
            "validity: current\n"
            "authority: confirmed\n"
            "fact_status: active\n"
            "tags: [合成, 规则]\n"
            f"{as_of_line}"
            "updated: 2026-12-01\n"
            "---\n"
            f"合成有效规则正文 {idx + 1}。\n"
        )
        (l1_dir / f"l1_current_{idx:02d}.md").write_text(
            content, encoding="utf-8", newline="\n"
        )

    # 109 non-current L1 cards (historical, superseded, deprecated)
    non_current_validities = ("historical", "superseded", "deprecated")
    expected_breakdown: dict[str, int] = {"current": 23}
    for idx in range(109):
        val = non_current_validities[idx % len(non_current_validities)]
        expected_breakdown[val] = expected_breakdown.get(val, 0) + 1
        content = (
            "---\n"
            f"title: 历史规则 {idx + 1}\n"
            f"validity: {val}\n"
            "tags: [合成, 历史]\n"
            "updated: 2026-05-01\n"
            "---\n"
            f"合成非当前条目 {idx + 1}（状态：{val}）。\n"
        )
        (l1_dir / f"l1_old_{idx:03d}.md").write_text(
            content, encoding="utf-8", newline="\n"
        )

    # 2 top-level index files (never staged as cards)
    (source_dir / "MEMORY_INDEX.md").write_text(
        "# Memory Index\n仅供人工核对，不作为业务事实。\n",
        encoding="utf-8",
        newline="\n",
    )
    (source_dir / "L1_CATALOG.md").write_text(
        "# L1 Catalog\n仅供人工核对，不作为业务事实。\n",
        encoding="utf-8",
        newline="\n",
    )

    return {
        "total_markdown_files": 154,
        "l0_active_count": 14,
        "l0_closed_count": 6,
        "l0_standard_count": 0,
        "l0_total_count": 20,
        "l1_total_count": 132,
        "l1_current_count": 23,
        "l1_non_current_count": 109,
        "l1_validity_breakdown": expected_breakdown,
        "l2_count": 0,
        "index_files": ["L1_CATALOG.md", "MEMORY_INDEX.md"],
        "missing_id_count": 152,
        "missing_business_fact_as_of_count": (14 - 10) + 6 + (23 - 18) + 109,
    }


def _expected_id(space_id: str, rel_posix: str) -> str:
    return f"m_{hashlib.sha256(f'{space_id}:{rel_posix}'.encode('utf-8')).hexdigest()[:8]}"


def _list_all_active(backend: ScanIndexBackend, space_id: str, layer: str) -> list[Any]:
    items: list[Any] = []
    cursor: str | None = None
    while True:
        page = backend.search(space_id, layer=layer, limit=10, cursor=cursor)
        items.extend(page.items)
        if page.next_cursor is None:
            return items
        cursor = page.next_cursor


def _migrate_cmd() -> list[str]:
    exe = shutil.which("memdock-migrate")
    if exe:
        return [exe]
    return [sys.executable, "-m", "memdock.migrate"]


def test_inspect_counts_and_never_modifies_source(tmp_path: Path) -> None:
    """inspect reports exact 154-file BlazeBrain stats without touching source files."""
    from memdock.migrate import INDEX_FILENAMES, inspect_legacy_memory

    assert INDEX_FILENAMES == frozenset({"MEMORY_INDEX.md", "L1_CATALOG.md"})

    source_dir = tmp_path / "blazebrain_memory"
    expected = _build_synthetic_blazebrain(source_dir)
    before = _snapshot_tree(source_dir)

    report = inspect_legacy_memory(source_dir)

    after = _snapshot_tree(source_dir)
    assert after == before

    for key, expected_value in expected.items():
        assert report[key] == expected_value, f"mismatch for {key}"
    assert report["unclassified_files"] == []
    assert report["layer_conflict_files"] == []
    assert report["error_files"] == []
    assert report["duplicate_stems"] == []
    assert report["duplicate_ids"] == []


def test_inspect_detects_anomalies_and_standard_l0_l2(tmp_path: Path) -> None:
    """inspect surfaces duplicate IDs/stems, layer conflicts, unclassified files, L0/L2."""
    from memdock.migrate import inspect_legacy_memory

    with pytest.raises(MemDockError) as exc_info:
        inspect_legacy_memory(tmp_path / "does_not_exist")
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT.value

    source_dir = tmp_path / "legacy_anomalies"
    (source_dir / "L0").mkdir(parents=True)
    (source_dir / "L1").mkdir(parents=True)
    (source_dir / "L2").mkdir(parents=True)
    (source_dir / "Misc").mkdir(parents=True)

    (source_dir / "L0" / "shared.md").write_text(
        "---\nid: m_dup00001\ntitle: L0 卡\n---\n正文\n",
        encoding="utf-8",
        newline="\n",
    )
    (source_dir / "L1" / "shared.md").write_text(
        "---\nid: m_dup00001\nlayer: L0\nvalidity: current\ntitle: 冲突卡\n---\n正文\n",
        encoding="utf-8",
        newline="\n",
    )
    (source_dir / "L2" / "detail.md").write_text(
        "---\ntitle: 细节卡\n---\n明细\n",
        encoding="utf-8",
        newline="\n",
    )
    (source_dir / "Misc" / "note.md").write_text("# 未分类\n", encoding="utf-8")

    report = inspect_legacy_memory(source_dir)
    assert report["total_markdown_files"] == 4
    assert report["l0_standard_count"] == 1
    assert report["l0_total_count"] == 1
    assert report["l1_total_count"] == 1
    assert report["l1_current_count"] == 0  # layer conflict disables active status
    assert report["l1_non_current_count"] == 1
    assert report["l1_validity_breakdown"] == {"current": 1}
    assert report["l2_count"] == 1
    assert report["unclassified_files"] == ["Misc/note.md"]
    assert report["layer_conflict_files"] == ["L1/shared.md"]
    assert report["duplicate_stems"] == ["shared"]
    assert report["duplicate_ids"] == ["m_dup00001"]
    assert report["missing_id_count"] == 1


def test_stage_copies_assigns_ids_preserves_fields_and_loads_in_index(
    tmp_path: Path,
) -> None:
    """stage copies 152 cards, assigns deterministic IDs only in copy, and verifies in index."""
    from memdock.migrate import stage_legacy_memory

    source_dir = tmp_path / "blazebrain_memory"
    _build_synthetic_blazebrain(source_dir)
    before = _snapshot_tree(source_dir)

    memory_home = tmp_path / "memory_home"
    target_space_dir = memory_home / "spaces" / "work"

    result = stage_legacy_memory(source_dir, target_space_dir, space_id="work")

    # Source must remain byte-for-byte untouched.
    assert _snapshot_tree(source_dir) == before

    assert result == {
        "space_id": "work",
        "dry_run": False,
        "staged_card_count": 152,
        "ids_assigned_count": 152,
        "skipped_index_files": ["L1_CATALOG.md", "MEMORY_INDEX.md"],
        "l0_active_count": 14,
        "l0_closed_count": 6,
        "l1_current_count": 23,
        "l1_non_current_count": 109,
        "verified": True,
    }

    # Index files must NOT be copied and empty L2/ must NOT be created.
    assert not (target_space_dir / "MEMORY_INDEX.md").exists()
    assert not (target_space_dir / "L1_CATALOG.md").exists()
    assert not (target_space_dir / "L2").exists()
    assert (target_space_dir / "L0_Active").is_dir()
    assert (target_space_dir / "L0_Closed").is_dir()
    assert (target_space_dir / "L1").is_dir()

    # Check deterministic ID, preserved BlazeBrain fields, body, and no UTF-8 BOM.
    sample_rel = "L0_Active/active_00.md"
    staged_bytes = (target_space_dir / sample_rel).read_bytes()
    assert not staged_bytes.startswith(b"\xef\xbb\xbf")
    parsed_staged = parse_document(staged_bytes.decode("utf-8"))
    parsed_source = parse_document((source_dir / sample_rel).read_text(encoding="utf-8"))
    assert parsed_staged.frontmatter["id"] == _expected_id("work", sample_rel)
    assert "id" not in parsed_source.frontmatter
    for key, value in parsed_source.frontmatter.items():
        assert parsed_staged.frontmatter[key] == value
    assert parsed_staged.body == parsed_source.body

    # ScanIndexBackend returns active L0 (14) and ONLY current L1 (23), 0 of 109 non-current.
    backend = ScanIndexBackend(memory_home)
    active_l0 = _list_all_active(backend, "work", "L0")
    active_l1 = _list_all_active(backend, "work", "L1")
    active_l2 = _list_all_active(backend, "work", "L2")
    assert len(active_l0) == 14
    assert len(active_l1) == 23
    assert len(active_l2) == 0

    non_current_ids = {
        _expected_id("work", f"L1/l1_old_{idx:03d}.md") for idx in range(109)
    }
    returned_l1_ids = {entry.id for entry in active_l1}
    assert returned_l1_ids.isdisjoint(non_current_ids)
    assert all(entry.status_summary == "current" for entry in active_l1)

    # Also verify existing ID preservation + UTF-8 BOM stripping on standalone target.
    source_with_id = tmp_path / "src_existing"
    (source_with_id / "L1").mkdir(parents=True)
    bom_bytes = b"\xef\xbb\xbf---\nid: m_existing1\ntitle: \xe5\xb7\xb2\xe6\x9c\x89ID\nvalidity: current\n---\n\xe6\xad\xa3\xe6\x96\x87\r\n"
    (source_with_id / "L1" / "keep.md").write_bytes(bom_bytes)
    alt_target = tmp_path / "alt_copy"
    alt_result = stage_legacy_memory(source_with_id, alt_target, space_id="proj_a")
    assert alt_result["staged_card_count"] == 1
    assert alt_result["ids_assigned_count"] == 0
    assert alt_result["verified"] is True
    alt_bytes = (alt_target / "L1" / "keep.md").read_bytes()
    assert not alt_bytes.startswith(b"\xef\xbb\xbf")
    assert load_card("proj_a", alt_target, alt_target / "L1" / "keep.md").id == "m_existing1"


def test_stage_dry_run_writes_nothing_and_refuses_non_empty_target(
    tmp_path: Path,
) -> None:
    """dry_run creates no files; non-empty target, nested target, and bad space_id fail closed."""
    from memdock.migrate import stage_legacy_memory

    source_dir = tmp_path / "blazebrain_memory"
    _build_synthetic_blazebrain(source_dir)
    before = _snapshot_tree(source_dir)

    dry_target = tmp_path / "memory_home" / "spaces" / "work"
    dry_result = stage_legacy_memory(
        source_dir, dry_target, space_id="work", dry_run=True
    )
    assert not dry_target.exists()
    assert _snapshot_tree(source_dir) == before
    assert dry_result["dry_run"] is True
    assert dry_result["verified"] is False
    assert dry_result["staged_card_count"] == 152
    assert dry_result["ids_assigned_count"] == 152
    assert dry_result["skipped_index_files"] == ["L1_CATALOG.md", "MEMORY_INDEX.md"]

    non_empty_target = tmp_path / "non_empty"
    non_empty_target.mkdir()
    (non_empty_target / "existing.txt").write_text("do not overwrite", encoding="utf-8")
    with pytest.raises(MemDockError) as exc_info:
        stage_legacy_memory(source_dir, non_empty_target, space_id="work")
    assert exc_info.value.code == ErrorCode.GUARD_FAILED.value
    assert (non_empty_target / "existing.txt").read_text(encoding="utf-8") == "do not overwrite"

    with pytest.raises(MemDockError) as exc_nested:
        stage_legacy_memory(source_dir, source_dir / "nested_target", space_id="work")
    assert exc_nested.value.code == ErrorCode.GUARD_FAILED.value

    with pytest.raises(MemDockError) as exc_id:
        stage_legacy_memory(source_dir, tmp_path / "bad_id_target", space_id="../escape")
    assert exc_id.value.code == ErrorCode.INVALID_ARGUMENT.value


def test_migrate_cli_inspect_and_stage_json_roundtrip(tmp_path: Path) -> None:
    """memdock-migrate inspect/stage --json emits clean JSON on stdout and logs on stderr."""
    source_dir = tmp_path / "blazebrain_memory"
    _build_synthetic_blazebrain(source_dir)
    before = _snapshot_tree(source_dir)

    cmd_base = _migrate_cmd()
    inspect_proc = subprocess.run(
        [*cmd_base, "inspect", "--source", str(source_dir), "--json"],
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    assert inspect_proc.returncode == 0, inspect_proc.stderr
    inspect_data = json.loads(inspect_proc.stdout)
    assert inspect_data["total_markdown_files"] == 154
    assert inspect_data["l0_total_count"] == 20
    assert inspect_data["l1_current_count"] == 23
    assert inspect_data["l1_non_current_count"] == 109
    assert "[INFO]" in inspect_proc.stderr
    assert "[WARN]" in inspect_proc.stderr

    target_dir = tmp_path / "memory_home" / "spaces" / "work"
    stage_proc = subprocess.run(
        [
            *cmd_base,
            "stage",
            "--source",
            str(source_dir),
            "--target",
            str(target_dir),
            "--space-id",
            "work",
            "--json",
        ],
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    assert stage_proc.returncode == 0, stage_proc.stderr
    stage_data = json.loads(stage_proc.stdout)
    assert stage_data["staged_card_count"] == 152
    assert stage_data["ids_assigned_count"] == 152
    assert stage_data["verified"] is True
    assert "[INFO]" in stage_proc.stderr
    assert _snapshot_tree(source_dir) == before


def test_stage_rejects_duplicate_existing_ids_before_writing(tmp_path: Path) -> None:
    """Duplicate existing source IDs fail closed with DUPLICATE_ID before any write."""
    from memdock.migrate import stage_legacy_memory

    source_dir = tmp_path / "dup_source"
    (source_dir / "L0_Active").mkdir(parents=True)
    (source_dir / "L1").mkdir(parents=True)
    (source_dir / "L0_Active" / "first.md").write_text(
        "---\nid: m_dup00001\ntitle: 第一张\n---\n正文 1\n",
        encoding="utf-8",
        newline="\n",
    )
    (source_dir / "L1" / "second.md").write_text(
        "---\nid: m_dup00001\ntitle: 第二张\nvalidity: current\n---\n正文 2\n",
        encoding="utf-8",
        newline="\n",
    )
    before = _snapshot_tree(source_dir)

    nonexistent_target = tmp_path / "memory_home" / "spaces" / "work"
    with pytest.raises(MemDockError) as exc_dry:
        stage_legacy_memory(
            source_dir, nonexistent_target, space_id="work", dry_run=True
        )
    assert exc_dry.value.code == ErrorCode.DUPLICATE_ID.value
    assert not nonexistent_target.exists()

    with pytest.raises(MemDockError) as exc_apply:
        stage_legacy_memory(
            source_dir, nonexistent_target, space_id="work", dry_run=False
        )
    assert exc_apply.value.code == ErrorCode.DUPLICATE_ID.value
    assert not nonexistent_target.exists()

    empty_target = tmp_path / "empty_target"
    empty_target.mkdir()
    with pytest.raises(MemDockError) as exc_empty:
        stage_legacy_memory(source_dir, empty_target, space_id="work", dry_run=False)
    assert exc_empty.value.code == ErrorCode.DUPLICATE_ID.value
    assert list(empty_target.iterdir()) == []
    assert _snapshot_tree(source_dir) == before


def test_inspect_records_non_utf8_file_and_failed_stage_leaves_target_clean(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """inspect reports non-UTF-8 files in error_files; failed stage leaves target absent/clean."""
    from memdock import migrate

    source_dir = tmp_path / "bad_utf8_src"
    (source_dir / "L1").mkdir(parents=True)
    (source_dir / "L1" / "good.md").write_text(
        "---\nid: m_good0001\ntitle: 正常卡\nvalidity: current\n---\n内容\n",
        encoding="utf-8",
    )
    (source_dir / "L1" / "corrupt.md").write_bytes(b"\xff\xfe\x80invalid utf8")

    report = migrate.inspect_legacy_memory(source_dir)
    assert report["total_markdown_files"] == 2
    assert report["l1_current_count"] == 1
    assert len(report["error_files"]) == 1
    assert report["error_files"][0]["path"] == "L1/corrupt.md"

    # Failed stage due to verification failure leaves target absent and cleans temp stage dir.
    clean_src = tmp_path / "clean_src"
    (clean_src / "L1").mkdir(parents=True)
    (clean_src / "L1" / "ok.md").write_text(
        "---\nid: m_ok000001\ntitle: OK\nvalidity: current\n---\n正文\n",
        encoding="utf-8",
    )
    spaces_dir = tmp_path / "memory_home" / "spaces"
    target_dir = spaces_dir / "work"

    def _boom(*args: Any, **kwargs: Any) -> None:
        raise MemDockError(ErrorCode.GUARD_FAILED, "injected verify failure")

    monkeypatch.setattr(migrate, "_verify_staged_space", _boom)
    with pytest.raises(MemDockError) as exc_info:
        migrate.stage_legacy_memory(clean_src, target_dir, space_id="work")
    assert exc_info.value.code == ErrorCode.GUARD_FAILED.value
    assert not target_dir.exists()
    assert list(spaces_dir.glob(".memdock_stage_*")) == []
