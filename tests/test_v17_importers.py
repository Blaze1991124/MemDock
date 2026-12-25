"""TDD tests for V1.7 M2 Task 1: incremental source-fingerprint engine & --link-people."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from memdock import importers
from memdock.cards import load_card, scan_space_cards
from memdock.errors import ErrorCode, MemDockError
from memdock.frontmatter import parse_document
from memdock.importers import (
    ImportSourceItem,
    build_people_lookup,
    compute_source_hash,
    import_business_items,
    resolve_people_links,
)
from memdock.migrate import import_markdown_directory


def _write_person_card(
    memory_home: Path,
    *,
    person_id: str,
    name: str,
    aliases: list[str] | None = None,
    org: str | None = None,
    status: str = "verified",
) -> Path:
    people_dir = memory_home / "people"
    people_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"id: {person_id}",
        f"name: {name}",
    ]
    if aliases:
        alias_list = ", ".join(aliases)
        lines.append(f"aliases: [{alias_list}]")
    if org:
        lines.append(f"org: {org}")
    lines.extend(
        [
            f"status: {status}",
            "visibility: private",
            "updated: 2026-12-20",
            "---",
            f"# {name}\n",
        ]
    )
    card_path = people_dir / f"{person_id}.md"
    card_path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return card_path


def test_compute_source_hash_normalizes_line_endings() -> None:
    lf_text = "# Title\n\nLine 1\nLine 2\n"
    crlf_text = "# Title\r\n\r\nLine 1\r\nLine 2\r\n"
    cr_text = "# Title\r\rLine 1\rLine 2\r"

    expected = hashlib.sha256(lf_text.encode("utf-8")).hexdigest()[:16]
    assert compute_source_hash(lf_text) == expected
    assert compute_source_hash(crlf_text) == expected
    assert compute_source_hash(cr_text) == expected
    assert len(expected) == 16


def test_idempotent_reimport_skips_unchanged_and_records_relative_posix_provenance(
    tmp_path: Path,
) -> None:
    src = tmp_path / "vault"
    (src / "sub" / "nested").mkdir(parents=True)
    root_note = "# Root Note\n\nStable body.\n"
    nested_note = "# Nested Note\r\n\r\nWindows CRLF body.\r\n"
    (src / "root.md").write_text(root_note, encoding="utf-8", newline="")
    (src / "sub" / "nested" / "deep.md").write_bytes(nested_note.encode("utf-8"))

    home = tmp_path / "memory_home"
    target = home / "spaces" / "demo"

    first = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="demo",
        target_layer="L1",
    )
    assert first["dry_run"] is False
    assert first["imported_count"] == 2
    assert first["updated_count"] == 0
    assert first["updated_files"] == []
    assert first["skipped_unchanged"] == 0
    assert first["changed_sources"] == []
    assert first["linked_people_count"] == 0
    assert first["ambiguous_people_links"] == []

    cards = scan_space_cards(home, "demo", space_root=target)
    assert len(cards) == 2
    by_from = {c.frontmatter.get("imported_from"): c for c in cards}
    assert set(by_from.keys()) == {"root.md", "sub/nested/deep.md"}

    for key, card in by_from.items():
        assert isinstance(key, str)
        assert not Path(key).is_absolute()
        assert "\\" not in key
        assert str(tmp_path) not in key
        expected_hash = compute_source_hash(
            root_note if key == "root.md" else nested_note
        )
        assert card.frontmatter.get("imported_source_hash") == expected_hash

    before_bytes = {c.file_path: c.file_path.read_bytes() for c in cards}

    # Re-importing the exact same directory is completely idempotent
    second = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="demo",
        target_layer="L1",
    )
    assert second["imported_count"] == 0
    assert second["imported_files"] == []
    assert second["updated_count"] == 0
    assert second["updated_files"] == []
    assert second["skipped_unchanged"] == 2
    assert second["changed_sources"] == []

    after_bytes = {p: p.read_bytes() for p in before_bytes}
    assert after_bytes == before_bytes


def test_modified_source_without_update_existing_leaves_card_untouched_and_reports_changed(
    tmp_path: Path,
) -> None:
    src = tmp_path / "notes"
    (src / "docs").mkdir(parents=True)
    (src / "keep.md").write_text("# Keep\n\nUnchanged.\n", encoding="utf-8")
    mod_file = src / "docs" / "arch.md"
    mod_file.write_text("# Arch v1\n\nOriginal details.\n", encoding="utf-8")

    home = tmp_path / "memory_home"
    target = home / "spaces" / "work"

    first = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="work",
    )
    assert first["imported_count"] == 2

    cards = scan_space_cards(home, "work", space_root=target)
    arch_card = next(
        c for c in cards if c.frontmatter.get("imported_from") == "docs/arch.md"
    )
    orig_bytes = arch_card.file_path.read_bytes()

    # Modify source note
    mod_file.write_text("# Arch v2\n\nUpdated details.\n", encoding="utf-8")

    second = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="work",
        update_existing=False,
    )
    assert second["imported_count"] == 0
    assert second["updated_count"] == 0
    assert second["skipped_unchanged"] == 1
    assert second["changed_sources"] == ["docs/arch.md"]
    assert second["warning_count"] >= 1
    assert any("docs/arch.md" in w for w in second["warnings"])

    # Existing card on disk must be byte-for-byte untouched
    assert arch_card.file_path.read_bytes() == orig_bytes
    assert not (home / "private" / "backups").exists() or list(
        (home / "private" / "backups").glob("*.md")
    ) == []


def test_cross_layer_update_existing_updates_in_place_preserves_id_and_writes_backup(
    tmp_path: Path,
) -> None:
    src = tmp_path / "notes"
    src.mkdir()
    note_file = src / "policy.md"
    note_file.write_text(
        "---\ntitle: Policy v1\n---\n\nInitial version.\n",
        encoding="utf-8",
        newline="\n",
    )

    home = tmp_path / "memory_home"
    target = home / "spaces" / "work"

    first = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="work",
        target_layer="L1",
    )
    assert first["imported_count"] == 1

    cards_before = scan_space_cards(home, "work", space_root=target)
    assert len(cards_before) == 1
    orig_card = cards_before[0]
    assert orig_card.layer == "L1"
    orig_id = orig_card.id
    assert orig_id is not None
    orig_bytes = orig_card.file_path.read_bytes()

    # Update source content with a different title and even a conflicting id/layer
    new_src_text = (
        "---\n"
        "id: m_foreign99\n"
        "layer: L2\n"
        "title: Policy v2\n"
        "---\n\n"
        "Revised version.\n"
    )
    note_file.write_text(new_src_text, encoding="utf-8", newline="\n")

    # Dry-run with target_layer="L2" and update_existing=True previews L1 in-place update
    dry = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="work",
        target_layer="L2",
        dry_run=True,
        update_existing=True,
    )
    assert dry["dry_run"] is True
    assert dry["imported_count"] == 0
    assert dry["planned_files"] == []
    assert dry["updated_count"] == 1
    assert dry["planned_updates"] == [orig_card.rel_path]
    assert orig_card.file_path.read_bytes() == orig_bytes
    assert not (target / "L2").exists()
    assert not (home / "private" / "backups").exists()

    # Apply with target_layer="L2" and update_existing=True
    applied = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="work",
        target_layer="L2",
        dry_run=False,
        update_existing=True,
    )
    assert applied["dry_run"] is False
    assert applied["imported_count"] == 0
    assert applied["imported_files"] == []
    assert applied["updated_count"] == 1
    assert applied["updated_files"] == [orig_card.rel_path]
    assert applied["skipped_unchanged"] == 0
    assert applied["changed_sources"] == []

    # Card must remain in L1/ with zero duplicates and preserved original ID
    cards_after = scan_space_cards(home, "work", space_root=target)
    assert len(cards_after) == 1
    assert not (target / "L2").exists()
    updated_card = cards_after[0]
    assert updated_card.file_path == orig_card.file_path
    assert updated_card.layer == "L1"
    assert updated_card.id == orig_id
    assert updated_card.title == "Policy v2"
    assert "Revised version." in updated_card.body
    assert updated_card.frontmatter.get("imported_from") == "policy.md"
    assert updated_card.frontmatter.get("imported_source_hash") == compute_source_hash(
        new_src_text
    )
    assert updated_card.frontmatter.get("imported_id") == "m_foreign99"
    assert updated_card.frontmatter.get("imported_layer") == "L2"

    # Pre-update backup must exist in <memory_home>/private/backups/ with exact original bytes
    backup_files = list((home / "private" / "backups").glob(f"*work*{orig_id}*.md"))
    assert len(backup_files) == 1
    assert backup_files[0].read_bytes() == orig_bytes

    # Re-importing again is now idempotent
    third = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="work",
        target_layer="L2",
        update_existing=True,
    )
    assert third["imported_count"] == 0
    assert third["updated_count"] == 0
    assert third["skipped_unchanged"] == 1


def test_link_people_mounts_unique_names_aliases_ignores_fences_and_reports_ambiguous(
    tmp_path: Path,
) -> None:
    home = tmp_path / "memory_home"
    # Note: deliberately NO config.toml to verify build_people_lookup works standalone
    _write_person_card(
        home,
        person_id="p_11111111",
        name="Alice Zhang",
        aliases=["阿丽", "Alice"],
        org="Acme",
    )
    _write_person_card(
        home,
        person_id="p_22222222",
        name="Bob Li",
        aliases=["小李"],
        org="Beta",
    )
    _write_person_card(
        home,
        person_id="p_33333333",
        name="Wang One",
        aliases=["老王"],
        org="OrgA",
    )
    _write_person_card(
        home,
        person_id="p_44444444",
        name="Wang Two",
        aliases=["老王"],
        org="OrgB",
    )

    lookup = build_people_lookup(home)
    assert lookup["alice zhang"] == ["p_11111111"]
    assert lookup["阿丽"] == ["p_11111111"]
    assert lookup["小李"] == ["p_22222222"]
    assert lookup["老王"] == ["p_33333333", "p_44444444"]

    body = (
        "Discussed architecture with [[Alice Zhang]] and [[阿丽|Alice display]] "
        "plus [[小李#notes]].\n"
        "Also asked [[老王]] for review, referenced [[Unknown Topic]], "
        "[[m_deadbeef]], and [[p_22222222]].\n"
        "\n"
        "```markdown\n"
        "Inside backtick fence: [[Wang One]]\n"
        "```\n"
        "\n"
        "~~~\n"
        "Inside tilde fence: [[Wang Two]]\n"
        "~~~\n"
    )
    unique_ids, ambiguous = resolve_people_links(body, lookup)
    assert unique_ids == ["p_11111111", "p_22222222"]
    assert ambiguous == [
        {"mention": "老王", "candidates": ["p_33333333", "p_44444444"]}
    ]

    # End-to-end import with --link-people preserves prose & merges existing frontmatter people
    src = tmp_path / "vault"
    src.mkdir()
    note_text = (
        "---\n"
        "title: Weekly Sync\n"
        "people: [p_99999999, p_11111111]\n"
        "---\n"
        + body
    )
    (src / "sync.md").write_text(note_text, encoding="utf-8", newline="\n")

    target = home / "spaces" / "proj"
    res = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="proj",
        link_people=True,
    )
    assert res["imported_count"] == 1
    assert res["linked_people_count"] == 2
    assert res["ambiguous_people_links"] == [
        {
            "source": "sync.md",
            "mention": "老王",
            "candidates": ["p_33333333", "p_44444444"],
        }
    ]

    cards = scan_space_cards(home, "proj", space_root=target)
    assert len(cards) == 1
    card = cards[0]
    assert card.frontmatter["people"] == ["p_99999999", "p_11111111", "p_22222222"]
    # Neither homonym candidate was guessed
    assert "p_33333333" not in card.frontmatter["people"]
    assert "p_44444444" not in card.frontmatter["people"]
    # Original prose wikilinks preserved verbatim
    assert "[[Alice Zhang]]" in card.body
    assert "[[阿丽|Alice display]]" in card.body
    assert "[[老王]]" in card.body


def test_mid_batch_failure_during_update_existing_rolls_back_creates_and_updates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = tmp_path / "notes"
    src.mkdir()
    existing_src = src / "alpha.md"
    existing_src.write_text("# Alpha v1\n\nOriginal alpha.\n", encoding="utf-8")

    home = tmp_path / "memory_home"
    target = home / "spaces" / "work"

    first = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="work",
    )
    assert first["imported_count"] == 1

    orig_card = scan_space_cards(home, "work", space_root=target)[0]
    orig_bytes = orig_card.file_path.read_bytes()

    # Now modify alpha.md AND add a brand-new beta.md
    existing_src.write_text("# Alpha v2\n\nModified alpha.\n", encoding="utf-8")
    (src / "beta.md").write_text("# Beta\n\nNew card.\n", encoding="utf-8")

    # Inject a post-write verification failure after both update and create have been written
    real_load_card = importers.load_card
    call_count = 0

    def _flaky_load_card(space_id: str, space_root: Path, file_path: Path) -> Any:
        nonlocal call_count
        call_count += 1
        if call_count >= 2:
            raise MemDockError(ErrorCode.GUARD_FAILED, "injected post-write verify error")
        return real_load_card(space_id, space_root, file_path)

    monkeypatch.setattr(importers, "load_card", _flaky_load_card)

    with pytest.raises(MemDockError) as exc_info:
        import_markdown_directory(
            source_dir=src,
            target_space_root=target,
            memory_home=home,
            space_id="work",
            update_existing=True,
        )
    assert exc_info.value.code == ErrorCode.GUARD_FAILED.value

    # Newly created beta.md MUST be rolled back (deleted)
    l1_files = sorted(p.name for p in (target / "L1").glob("*.md"))
    assert l1_files == [orig_card.file_path.name]
    # Modified alpha.md MUST be restored to exact original bytes
    assert orig_card.file_path.read_bytes() == orig_bytes


def test_update_existing_skips_secret_without_overwriting_clean_card(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_token = "ghp_" + "A1" * 18
    src = tmp_path / "notes"
    src.mkdir()
    note_file = src / "service.md"
    note_file.write_text("# Service\n\nClean content.\n", encoding="utf-8")

    home = tmp_path / "memory_home"
    target = home / "spaces" / "work"

    first = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="work",
    )
    assert first["imported_count"] == 1
    orig_card = scan_space_cards(home, "work", space_root=target)[0]
    orig_bytes = orig_card.file_path.read_bytes()

    # Introduce credential in modified source
    note_file.write_text(f"# Service\n\ntoken={fake_token}\n", encoding="utf-8")

    second = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="work",
        update_existing=True,
    )
    err = capsys.readouterr().err
    assert second["updated_count"] == 0
    assert second["skipped_secrets"] == 1
    assert fake_token not in err
    assert orig_card.file_path.read_bytes() == orig_bytes


def test_import_business_items_extra_updates_and_missing_people_dir(
    tmp_path: Path,
) -> None:
    home = tmp_path / "memory_home"
    target = home / "spaces" / "demo"

    # Missing people/ directory is tolerated cleanly
    assert build_people_lookup(home) == {}

    item = ImportSourceItem(
        source_key="feed.json#item-1",
        raw_text="Plain body without frontmatter.\n",
        suggested_rel=Path("feed_item_1.md"),
        title_fallback="Fallback Title",
        extra_updates={
            "title": "Custom Title",
            "tags": ["imported", "json"],
            "imported_from": "/abs/path/should_be_ignored.md",
        },
    )
    res = import_business_items(
        items=[item],
        target_space_root=target,
        memory_home=home,
        space_id="demo",
        target_layer="L2",
        link_people=True,
    )
    assert res["imported_count"] == 1
    assert res["target_layer"] == "L2"

    cards = scan_space_cards(home, "demo", space_root=target)
    assert len(cards) == 1
    card = cards[0]
    assert card.title == "Custom Title"
    assert card.tags == ("imported", "json")
    assert card.layer == "L2"
    assert card.frontmatter["imported_from"] == "feed.json#item-1"
    assert card.frontmatter["imported_source_hash"] == compute_source_hash(
        "Plain body without frontmatter.\n"
    )
    # Verify parsed document also round-trips cleanly
    parsed = parse_document(card.file_path.read_text(encoding="utf-8"))
    assert parsed.frontmatter["id"] == card.id


def test_rendered_output_secret_scan_catches_extra_updates_and_title_fallback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_token = "ghp_" + "B2" * 18
    home = tmp_path / "memory_home"
    _write_person_card(home, person_id="p_11111111", name="Alice Zhang")
    _write_person_card(home, person_id="p_33333333", name="Wang One", aliases=["老王"])
    _write_person_card(home, person_id="p_44444444", name="Wang Two", aliases=["老王"])

    clean_body = "Clean body mentioning [[Alice Zhang]] and [[老王]].\n"
    secret_via_extra = ImportSourceItem(
        source_key="feed.json#item-secret",
        raw_text="---\nid: m_cafe0001\n---\n" + clean_body,
        suggested_rel=Path("secret_item.md"),
        title_fallback="Clean Fallback",
        extra_updates={
            "title": f"Leaked {fake_token}",
            "tags": ["import"],
        },
    )
    secret_via_fallback = ImportSourceItem(
        source_key="notes/fallback_secret.md",
        raw_text=clean_body,
        suggested_rel=Path("fallback_secret.md"),
        title_fallback=f"Token {fake_token}",
    )
    clean_after_skipped = ImportSourceItem(
        source_key="notes/clean_after.md",
        raw_text="---\nid: m_cafe0001\ntitle: Clean After\n---\nAll clean.\n",
        suggested_rel=Path("clean_after.md"),
        title_fallback="Clean After",
    )

    target_skip = home / "spaces" / "skip_demo"
    res_skip = import_business_items(
        items=[secret_via_extra, secret_via_fallback, clean_after_skipped],
        target_space_root=target_skip,
        memory_home=home,
        space_id="skip_demo",
        link_people=True,
        allow_secrets=False,
    )
    err_skip = capsys.readouterr().err
    assert res_skip["imported_count"] == 1
    assert res_skip["skipped_secrets"] == 2
    assert res_skip["skipped_count"] == 2
    assert res_skip["linked_people_count"] == 0
    assert res_skip["ambiguous_people_links"] == []
    assert len(res_skip["secret_findings"]) == 2
    assert fake_token not in err_skip
    assert fake_token not in str(res_skip)
    skip_cards = scan_space_cards(home, "skip_demo", space_root=target_skip)
    assert len(skip_cards) == 1
    # Skipped secret item must NOT have polluted used_ids
    assert skip_cards[0].id == "m_cafe0001"
    assert "imported_id" not in skip_cards[0].frontmatter

    # With allow_secrets=True, secret items import with warnings and zero secret echo
    target_allow = home / "spaces" / "allow_demo"
    res_allow = import_business_items(
        items=[secret_via_extra, secret_via_fallback],
        target_space_root=target_allow,
        memory_home=home,
        space_id="allow_demo",
        link_people=True,
        allow_secrets=True,
    )
    err_allow = capsys.readouterr().err
    assert res_allow["imported_count"] == 2
    assert res_allow["skipped_secrets"] == 0
    assert res_allow["allowed_secret_files"] == [
        "feed.json#item-secret",
        "notes/fallback_secret.md",
    ]
    assert len(res_allow["secret_findings"]) == 2
    assert res_allow["linked_people_count"] == 2
    assert len(res_allow["ambiguous_people_links"]) == 2
    assert fake_token not in err_allow
    assert fake_token not in str(res_allow)
    assert len(scan_space_cards(home, "allow_demo", space_root=target_allow)) == 2


# ---------------------------------------------------------------------------
# Task 2: Business Multi-Source Adapters (notion, json, memory-file)
# ---------------------------------------------------------------------------


def test_import_notion_directory_strips_32hex_links_incremental_and_link_people(
    tmp_path: Path,
) -> None:
    from memdock.importers import import_notion_directory

    home = tmp_path / "memory_home"
    _write_person_card(
        home,
        person_id="p_11111111",
        name="Alice Zhang",
        aliases=["Alice"],
    )

    notion_dir = tmp_path / "notion_export"
    sub_dir = notion_dir / "Sub Folder 11111111222233334444555566667777"
    sub_dir.mkdir(parents=True)
    hidden_dir = notion_dir / ".notion_meta"
    hidden_dir.mkdir()
    (hidden_dir / "ignored.md").write_text("# Hidden\n", encoding="utf-8")
    (notion_dir / ".DS_Store").write_text("junk", encoding="utf-8")

    spec_id = "4a8f1234567890abcdef1234567890ab"
    sub_id = "aaaa1111bbbb2222cccc3333dddd4444"
    spec_file = notion_dir / f"Project Spec {spec_id}.md"
    spec_raw = (
        f"# Project Spec {spec_id}\n\n"
        "Owner: [[Alice Zhang]].\n"
        f"See [Sub Page](Sub%20Folder%2011111111222233334444555566667777/Sub%20Page%20{sub_id}.md#details) "
        f"and [Ext](https://example.com/Note%20{spec_id}.md).\n\n"
        "```markdown\n"
        f"# Code Heading {spec_id}\n"
        f"[Code Link](Other%20{sub_id}.md)\n"
        "```\n"
    )
    spec_file.write_text(spec_raw, encoding="utf-8", newline="\n")

    sub_file = sub_dir / f"Sub Page {sub_id}.md"
    sub_raw = (
        "---\n"
        f"title: Sub Page {sub_id}\n"
        "---\n\n"
        "Detailed design notes.\n"
    )
    sub_file.write_text(sub_raw, encoding="utf-8", newline="\n")

    target = home / "spaces" / "notion_proj"
    res = import_notion_directory(
        source_dir=notion_dir,
        target_space_root=target,
        memory_home=home,
        space_id="notion_proj",
        target_layer="L1",
        link_people=True,
    )
    assert res["dry_run"] is False
    assert res["imported_count"] == 2
    assert sorted(res["imported_files"]) == ["L1/Project Spec.md", "L1/Sub Page.md"]
    assert res["skipped_hidden"] >= 2
    assert res["linked_people_count"] == 1

    cards = {c.title: c for c in scan_space_cards(home, "notion_proj", space_root=target)}
    assert set(cards.keys()) == {"Project Spec", "Sub Page"}

    spec_card = cards["Project Spec"]
    assert spec_card.frontmatter["imported_from"] == f"Project Spec {spec_id}.md"
    assert spec_card.frontmatter["imported_source_hash"] == compute_source_hash(spec_raw)
    assert spec_card.frontmatter["people"] == ["p_11111111"]
    assert f"# Project Spec {spec_id}" not in spec_card.body
    assert "# Project Spec\n" in spec_card.body
    assert "(Sub%20Folder/Sub%20Page.md#details)" in spec_card.body
    assert f"(https://example.com/Note%20{spec_id}.md)" in spec_card.body
    assert f"# Code Heading {spec_id}" in spec_card.body
    assert f"[Code Link](Other%20{sub_id}.md)" in spec_card.body

    sub_card = cards["Sub Page"]
    assert sub_card.frontmatter["imported_from"] == (
        f"Sub Folder 11111111222233334444555566667777/Sub Page {sub_id}.md"
    )
    assert sub_card.frontmatter["imported_source_hash"] == compute_source_hash(sub_raw)

    # Idempotent re-import
    second = import_notion_directory(
        source_dir=notion_dir,
        target_space_root=target,
        memory_home=home,
        space_id="notion_proj",
        link_people=True,
    )
    assert second["imported_count"] == 0
    assert second["skipped_unchanged"] == 2

    # Modify source and verify changed_sources + update_existing
    spec_file.write_text(spec_raw + "\nUpdated note.\n", encoding="utf-8", newline="\n")
    third = import_notion_directory(
        source_dir=notion_dir,
        target_space_root=target,
        memory_home=home,
        space_id="notion_proj",
        update_existing=False,
    )
    assert third["changed_sources"] == [f"Project Spec {spec_id}.md"]
    assert third["updated_count"] == 0

    fourth = import_notion_directory(
        source_dir=notion_dir,
        target_space_root=target,
        memory_home=home,
        space_id="notion_proj",
        update_existing=True,
    )
    assert fourth["updated_count"] == 1
    assert fourth["skipped_unchanged"] == 1
    updated_spec = load_card("notion_proj", target, spec_card.file_path)
    assert updated_spec.id == spec_card.id
    assert "Updated note." in updated_spec.body


def test_import_json_source_formats_dates_tags_secrets_and_incremental(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json
    from memdock.importers import import_json_source

    home = tmp_path / "memory_home"
    _write_person_card(home, person_id="p_11111111", name="Alice Zhang")
    fake_token = "ghp_" + "C3" * 18

    # 1. JSON with {"memories": [...]} + empty item + secret item + date normalization
    mem_json = tmp_path / "memories.json"
    mem_payload = {
        "memories": [
            {
                "title": "API Decision",
                "content": "Use stdio MCP with [[Alice Zhang]].",
                "tags": ["arch", "mcp"],
                "created_at": "2026-11-01T09:30:00Z",
                "updated_at": "2026-12-01T10:15:30+08:00",
            },
            {
                "text": "First sentence is derived when title is omitted and it is quite long so truncation happens cleanly.",
                "date": "2026-10-15",
                "tags": "ops, release",
            },
            {
                "title": "Empty",
                "content": "   ",
            },
            {
                "summary": "Leaked Cred",
                "memory": f"token={fake_token}",
            },
        ]
    }
    mem_json.write_text(json.dumps(mem_payload, ensure_ascii=False), encoding="utf-8")

    target = home / "spaces" / "json_proj"
    res = import_json_source(
        source_path=mem_json,
        target_space_root=target,
        memory_home=home,
        space_id="json_proj",
        target_layer="L1",
        link_people=True,
    )
    err = capsys.readouterr().err
    assert res["imported_count"] == 2
    assert res["skipped_secrets"] == 1
    assert res["skipped_count"] >= 2
    assert res["linked_people_count"] == 1
    assert fake_token not in err
    assert fake_token not in str(res)

    cards = {
        c.frontmatter["imported_from"]: c
        for c in scan_space_cards(home, "json_proj", space_root=target)
    }
    assert set(cards.keys()) == {"memories.json#item-1", "memories.json#item-2"}

    c1 = cards["memories.json#item-1"]
    assert c1.title == "API Decision"
    assert c1.tags == ("arch", "mcp")
    assert c1.business_fact_as_of == "2026-11-01"
    assert c1.updated == "2026-12-01"
    assert c1.frontmatter["people"] == ["p_11111111"]

    c2 = cards["memories.json#item-2"]
    assert len(c2.title) <= 60
    assert c2.title.startswith("First sentence is derived")
    assert c2.business_fact_as_of == "2026-10-15"
    assert c2.tags == ("ops", "release")

    # allow_secrets=True imports the secret item
    allow_target = home / "spaces" / "json_allow"
    res_allow = import_json_source(
        source_path=mem_json,
        target_space_root=allow_target,
        memory_home=home,
        space_id="json_allow",
        allow_secrets=True,
    )
    err_allow = capsys.readouterr().err
    assert res_allow["imported_count"] == 3
    assert res_allow["skipped_secrets"] == 0
    assert len(res_allow["allowed_secret_files"]) == 1
    assert fake_token not in err_allow

    # 2. Directory containing top-level JSON list + JSONL + hidden/non-json ignored
    dir_src = tmp_path / "json_dir"
    dir_src.mkdir()
    (dir_src / ".hidden.json").write_text("[]", encoding="utf-8")
    (dir_src / "readme.txt").write_text("ignore", encoding="utf-8")
    (dir_src / "list.json").write_text(
        json.dumps([{"name": "List Item", "body": "From list."}]),
        encoding="utf-8",
    )
    (dir_src / "stream.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"title": "Line 1", "note": "First JSONL note."}),
                "",
                json.dumps({"title": "Line 2", "content": "Second JSONL note."}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    dir_target = home / "spaces" / "json_dir_proj"
    res_dir = import_json_source(
        source_path=dir_src,
        target_space_root=dir_target,
        memory_home=home,
        space_id="json_dir_proj",
        target_layer="L2",
    )
    assert res_dir["imported_count"] == 3
    dir_cards = {
        c.frontmatter["imported_from"]: c
        for c in scan_space_cards(home, "json_dir_proj", space_root=dir_target)
    }
    assert set(dir_cards.keys()) == {
        "list.json#item-1",
        "stream.jsonl#item-1",
        "stream.jsonl#item-2",
    }

    # Incremental re-import & update_existing on single-object JSON
    single_json = tmp_path / "single.json"
    single_json.write_text(
        json.dumps({"title": "Single", "content": "v1"}),
        encoding="utf-8",
    )
    single_target = home / "spaces" / "json_single"
    assert (
        import_json_source(
            source_path=single_json,
            target_space_root=single_target,
            memory_home=home,
            space_id="json_single",
        )["imported_count"]
        == 1
    )
    assert (
        import_json_source(
            source_path=single_json,
            target_space_root=single_target,
            memory_home=home,
            space_id="json_single",
        )["skipped_unchanged"]
        == 1
    )
    single_json.write_text(
        json.dumps({"title": "Single", "content": "v2"}),
        encoding="utf-8",
    )
    upd = import_json_source(
        source_path=single_json,
        target_space_root=single_target,
        memory_home=home,
        space_id="json_single",
        update_existing=True,
    )
    assert upd["updated_count"] == 1
    assert "v2" in scan_space_cards(home, "json_single", space_root=single_target)[0].body

    # Invalid JSON / unsupported root type rejected with INVALID_ARGUMENT
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(MemDockError) as exc_bad:
        import_json_source(
            source_path=bad_json,
            target_space_root=single_target,
            memory_home=home,
            space_id="json_single",
        )
    assert exc_bad.value.code == ErrorCode.INVALID_ARGUMENT.value

    scalar_json = tmp_path / "scalar.json"
    scalar_json.write_text('"just a string"', encoding="utf-8")
    with pytest.raises(MemDockError) as exc_scalar:
        import_json_source(
            source_path=scalar_json,
            target_space_root=single_target,
            memory_home=home,
            space_id="json_single",
        )
    assert exc_scalar.value.code == ErrorCode.INVALID_ARGUMENT.value


def test_import_memory_file_auto_split_levels_fences_and_incremental(
    tmp_path: Path,
) -> None:
    from memdock.importers import import_memory_file

    home = tmp_path / "memory_home"
    _write_person_card(home, person_id="p_11111111", name="Alice Zhang")

    # Case 1: Single # title + multiple ## sections + fenced headings ignored
    mem_md = tmp_path / "MEMORY.md"
    mem_md.write_text(
        "# Project Memory\n\n"
        "## Architecture\n"
        "Core runtime uses stdio MCP.\n\n"
        "```bash\n"
        "# bash comment should not split\n"
        "## another fenced heading\n"
        "```\n\n"
        "~~~\n"
        "## tilde fenced heading\n"
        "~~~\n\n"
        "## Team Notes\n"
        "Reviewed with [[Alice Zhang]].\n",
        encoding="utf-8",
        newline="\n",
    )

    target = home / "spaces" / "mem_proj"
    res = import_memory_file(
        source_path=mem_md,
        target_space_root=target,
        memory_home=home,
        space_id="mem_proj",
        link_people=True,
    )
    assert res["imported_count"] == 2
    assert res["linked_people_count"] == 1

    cards = {
        c.frontmatter["imported_from"]: c
        for c in scan_space_cards(home, "mem_proj", space_root=target)
    }
    assert set(cards.keys()) == {"MEMORY.md#sec-1", "MEMORY.md#sec-2"}
    assert cards["MEMORY.md#sec-1"].title == "Architecture"
    assert "# bash comment should not split" in cards["MEMORY.md#sec-1"].body
    assert "## tilde fenced heading" in cards["MEMORY.md#sec-1"].body
    assert cards["MEMORY.md#sec-2"].title == "Team Notes"
    assert cards["MEMORY.md#sec-2"].frontmatter["people"] == ["p_11111111"]

    # Idempotent re-import
    assert (
        import_memory_file(
            source_path=mem_md,
            target_space_root=target,
            memory_home=home,
            space_id="mem_proj",
        )["skipped_unchanged"]
        == 2
    )

    # Modify only section 2 and re-import with --update-existing
    mem_md.write_text(
        mem_md.read_text(encoding="utf-8") + "Added follow-up.\n",
        encoding="utf-8",
        newline="\n",
    )
    upd = import_memory_file(
        source_path=mem_md,
        target_space_root=target,
        memory_home=home,
        space_id="mem_proj",
        update_existing=True,
    )
    assert upd["updated_count"] == 1
    assert upd["skipped_unchanged"] == 1
    sec2_after = load_card(
        "mem_proj", target, cards["MEMORY.md#sec-2"].file_path
    )
    assert sec2_after.id == cards["MEMORY.md#sec-2"].id
    assert "Added follow-up." in sec2_after.body

    # Case 2: Preamble prose + multiple H1 sections (auto-detect level 1) + explicit split_level=2
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text(
        "General guidance preamble.\n\n"
        "# Build\n"
        "Use uv run pytest.\n\n"
        "## Build Detail\n"
        "Run offline tests.\n\n"
        "# Style\n"
        "Keep functions small.\n",
        encoding="utf-8",
        newline="\n",
    )
    target_h1 = home / "spaces" / "claude_h1"
    res_h1 = import_memory_file(
        source_path=claude_md,
        target_space_root=target_h1,
        memory_home=home,
        space_id="claude_h1",
    )
    assert res_h1["imported_count"] == 3
    h1_cards = {
        c.frontmatter["imported_from"]: c
        for c in scan_space_cards(home, "claude_h1", space_root=target_h1)
    }
    assert set(h1_cards.keys()) == {
        "CLAUDE.md#sec-0",
        "CLAUDE.md#sec-1",
        "CLAUDE.md#sec-2",
    }
    assert h1_cards["CLAUDE.md#sec-0"].title == "CLAUDE"
    assert "General guidance preamble." in h1_cards["CLAUDE.md#sec-0"].body
    assert "## Build Detail" in h1_cards["CLAUDE.md#sec-1"].body

    # Explicit split_level=2
    target_h2 = home / "spaces" / "claude_h2"
    res_h2 = import_memory_file(
        source_path=claude_md,
        target_space_root=target_h2,
        memory_home=home,
        space_id="claude_h2",
        split_level=2,
    )
    assert res_h2["imported_count"] == 2
    h2_cards = {
        c.frontmatter["imported_from"]: c
        for c in scan_space_cards(home, "claude_h2", space_root=target_h2)
    }
    assert set(h2_cards.keys()) == {"CLAUDE.md#sec-0", "CLAUDE.md#sec-1"}
    assert h2_cards["CLAUDE.md#sec-1"].title == "Build Detail"

    # Invalid split_level rejected
    with pytest.raises(MemDockError) as exc_level:
        import_memory_file(
            source_path=claude_md,
            target_space_root=target_h2,
            memory_home=home,
            space_id="claude_h2",
            split_level=3,
        )
    assert exc_level.value.code == ErrorCode.INVALID_ARGUMENT.value
