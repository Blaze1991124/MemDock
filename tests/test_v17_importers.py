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


# ---------------------------------------------------------------------------
# Task 3: People Multi-Source Importers (people-markdown & people-csv)
# ---------------------------------------------------------------------------


def test_import_people_markdown_dir_and_single_file_parsing_skips_and_dedup(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from memdock.importers import import_people_source
    from memdock.people import load_person_card

    src = tmp_path / "people_notes"
    (src / "sub").mkdir(parents=True)

    # Skipped files: templates, routing index, hidden
    (src / "__模板.md").write_text("# 人物卡模板\n\n- **所属组织**：待确认\n", encoding="utf-8")
    (src / "person_template.md").write_text("# Template\n", encoding="utf-8")
    (src / "custom_tpl.md").write_text(
        "---\nstatus: 模板\nname: 空白人物\n---\nBody\n",
        encoding="utf-8",
    )
    (src / "人脉索引.md").write_text(
        "# 人脉索引\n\n| 姓名 | 组织 |\n|---|---|\n| 示例人物甲 | 示例科技 |\n",
        encoding="utf-8",
    )
    (src / ".hidden.md").write_text("# Hidden\n", encoding="utf-8")

    # Person 1: ZH bullets, no frontmatter, H1 name, full body preserved
    person_a_text = (
        "# 示例人物甲\n\n"
        "- **所属组织**：示例科技\n"
        "- **职务/项目角色**：技术负责人\n"
        "- **称呼/别名**：阿甲、甲工；DemoA\n"
        "- **消歧**：研发中心基础设施\n"
        "- **关系**：核心合作方\n"
        "- **标签**：架构, 基础设施\n"
        "- **状态**：已确认\n"
        "- **身份依据与确认日期**：会议纪要确认 2026-11-15\n\n"
        "## 协作记录\n\n"
        "2026-11-15 共同评审了核心架构方案。\n"
    )
    (src / "01_person_a.md").write_text(person_a_text, encoding="utf-8", newline="\n")

    # Person 2: Frontmatter + EN bullets + placeholders ignored + shareable visibility
    person_b_text = (
        "---\n"
        "title: Demo Contact Beta\n"
        "visibility: shareable\n"
        "updated: 2026-12-01\n"
        "---\n\n"
        "- **org**: Beta Labs\n"
        "- role: Product Lead\n"
        "- aliases: Beta, 小乙; 待确认\n"
        "- disambiguation: TBD\n"
        "- relationship: -\n"
        "- identity_verified_as_of: N/A\n"
        "- last_contact_at: 2026-12-10\n\n"
        "Follow-up notes preserved intact.\n"
    )
    (src / "sub" / "02_person_b.md").write_text(
        person_b_text, encoding="utf-8", newline="\n"
    )

    # Person 3: Exact (name, org) duplicate of Person 1 -> skipped as duplicate
    (src / "03_person_a_dup.md").write_text(
        "# 示例人物甲\n\n- **所属组织**：示例科技\n- **职务/项目角色**：顾问\n",
        encoding="utf-8",
        newline="\n",
    )

    # Person 4: Same name as Person 1, DIFFERENT org -> imported + disambiguation + potential_duplicates
    (src / "04_person_a_other_org.md").write_text(
        "# 示例人物甲\n\n- **所属组织**：星河创新\n- **职务/项目角色**：产品总监\n",
        encoding="utf-8",
        newline="\n",
    )

    home = tmp_path / "memory_home"

    # Dry-run creates zero files and zero lock directories
    dry = import_people_source(
        fmt="people-markdown",
        source_path=src,
        memory_home=home,
        dry_run=True,
    )
    assert dry["format"] == "people-markdown"
    assert dry["dry_run"] is True
    assert dry["imported_count"] == 3
    assert len(dry["planned_files"]) == 3
    assert dry["updated_count"] == 0
    assert dry["planned_updates"] == []
    assert dry["skipped_count"] >= 5
    assert dry["skipped_duplicates"] == 1
    assert len(dry["potential_duplicates"]) == 1
    assert not (home / "people").exists()
    assert not (home / "private" / "locks").exists()

    # Apply directory import
    res = import_people_source(
        fmt="people-markdown",
        source_path=src,
        memory_home=home,
        dry_run=False,
    )
    err = capsys.readouterr().err
    assert res["format"] == "people-markdown"
    assert res["dry_run"] is False
    assert res["target_dir"] == str((home / "people").resolve())
    assert res["imported_count"] == 3
    assert len(res["imported_files"]) == 3
    assert res["updated_count"] == 0
    assert res["updated_files"] == []
    assert res["skipped_count"] >= 5
    assert res["skipped_unchanged"] == 0
    assert res["skipped_duplicates"] == 1
    assert res["changed_sources"] == []
    assert res["skipped_secrets"] == 0
    assert res["warning_count"] >= 5
    assert "[WARN]" in err

    people_dir = home / "people"
    loaded = [load_person_card(people_dir, p) for p in sorted(people_dir.glob("*.md"))]
    assert len(loaded) == 3
    by_src = {c.frontmatter["imported_from"]: c for c in loaded}
    assert set(by_src.keys()) == {
        "01_person_a.md",
        "sub/02_person_b.md",
        "04_person_a_other_org.md",
    }

    card_a = by_src["01_person_a.md"]
    assert card_a.id.startswith("p_")
    assert card_a.file_path.name == f"{card_a.id}.md"
    assert card_a.name == "示例人物甲"
    assert card_a.org == "示例科技"
    assert card_a.role == "技术负责人"
    assert card_a.aliases == ("阿甲", "甲工", "DemoA")
    assert card_a.disambiguation == "研发中心基础设施"
    assert card_a.relationship == "核心合作方"
    assert card_a.tags == ("架构", "基础设施")
    assert card_a.status == "verified"
    assert card_a.identity_verified_as_of == "2026-11-15"
    assert card_a.visibility == "private"
    assert card_a.frontmatter["imported_source_hash"] == compute_source_hash(
        person_a_text
    )
    assert "2026-11-15 共同评审了核心架构方案。" in card_a.body

    card_b = by_src["sub/02_person_b.md"]
    assert card_b.name == "Demo Contact Beta"
    assert card_b.org == "Beta Labs"
    assert card_b.role == "Product Lead"
    assert card_b.aliases == ("Beta", "小乙")
    assert card_b.disambiguation is None
    assert card_b.relationship is None
    assert card_b.identity_verified_as_of is None
    assert card_b.last_contact_at == "2026-12-10"
    assert card_b.status == "unverified"
    assert card_b.visibility == "shareable"
    assert card_b.updated == "2026-12-01"
    assert "Follow-up notes preserved intact." in card_b.body

    card_a_other = by_src["04_person_a_other_org.md"]
    assert card_a_other.name == "示例人物甲"
    assert card_a_other.org == "星河创新"
    assert card_a_other.disambiguation is not None
    assert "星河创新" in card_a_other.disambiguation
    assert res["potential_duplicates"] == [
        {
            "source": "04_person_a_other_org.md",
            "name": "示例人物甲",
            "org": "星河创新",
            "existing_ids": [card_a.id],
        }
    ]

    # Single-file people-markdown import uses source_path.name as source_key
    single_md = tmp_path / "solo_contact.md"
    single_md.write_text(
        "# Solo Contact\n\n- org: Solo Inc\n- status: 停用\n",
        encoding="utf-8",
        newline="\n",
    )
    single_res = import_people_source(
        fmt="people-markdown",
        source_path=single_md,
        memory_home=home,
    )
    assert single_res["imported_count"] == 1
    solo_card = load_person_card(people_dir, people_dir / single_res["imported_files"][0])
    assert solo_card.frontmatter["imported_from"] == "solo_contact.md"
    assert solo_card.name == "Solo Contact"
    assert solo_card.org == "Solo Inc"
    assert solo_card.status == "inactive"


def test_import_people_csv_utf8_sig_gb18030_unknown_cols_and_secrets(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from memdock.importers import import_people_source
    from memdock.people import load_person_card

    fake_token = "ghp_" + "D4" * 18
    home = tmp_path / "memory_home"

    # 1. UTF-8-SIG CSV with EN+ZH headers, empty name row, unknown columns, secret row
    utf8_csv = tmp_path / "contacts_utf8.csv"
    csv_text = (
        "Name, 别名, Company, Role, 关系, Tags, Status, 核验日期, Notes, WeChat, Region\r\n"
        "Demo Alice, 阿丽; AliceA, Acme Corp, Architect, Partner, \"core, arch\", verified, 2026-10-01, Met at summit., wx_demo_a, North\r\n"
        "  , , EmptyOrg, , , , , , Should skip empty name, , \r\n"
        f"Secret Person, , LeakOrg, Dev, , , , , token={fake_token}, , South\r\n"
    )
    utf8_csv.write_bytes(b"\xef\xbb\xbf" + csv_text.encode("utf-8"))

    res = import_people_source(
        fmt="people-csv",
        source_path=utf8_csv,
        memory_home=home,
    )
    err = capsys.readouterr().err
    assert res["format"] == "people-csv"
    assert res["imported_count"] == 1
    assert res["skipped_secrets"] == 1
    assert res["skipped_count"] == 2  # empty name + secret row
    assert len(res["secret_findings"]) == 1
    assert res["allowed_secret_files"] == []
    assert fake_token not in err
    assert fake_token not in str(res)

    people_dir = home / "people"
    alice_card = load_person_card(people_dir, people_dir / res["imported_files"][0])
    assert alice_card.frontmatter["imported_from"] == "contacts_utf8.csv#row-1"
    assert alice_card.name == "Demo Alice"
    assert alice_card.aliases == ("阿丽", "AliceA")
    assert alice_card.org == "Acme Corp"
    assert alice_card.role == "Architect"
    assert alice_card.relationship == "Partner"
    assert alice_card.tags == ("core", "arch")
    assert alice_card.status == "verified"
    assert alice_card.identity_verified_as_of == "2026-10-01"
    assert "Met at summit." in alice_card.body
    assert "- **WeChat**: wx_demo_a" in alice_card.body
    assert "- **Region**: North" in alice_card.body

    # allow_secrets=True imports secret-bearing row with zero secret echo
    allow_home = tmp_path / "memory_home_allow"
    res_allow = import_people_source(
        fmt="people-csv",
        source_path=utf8_csv,
        memory_home=allow_home,
        allow_secrets=True,
    )
    err_allow = capsys.readouterr().err
    assert res_allow["imported_count"] == 2
    assert res_allow["skipped_secrets"] == 0
    assert res_allow["allowed_secret_files"] == ["contacts_utf8.csv#row-3"]
    assert fake_token not in err_allow
    assert fake_token not in str(res_allow)

    # 2. GB18030 Chinese CSV
    gb_csv = tmp_path / "contacts_gb18030.csv"
    gb_text = (
        "姓名,称呼,所属组织,职务,关系,标签,状态,核验日期,最近联系,备注,地区\r\n"
        "示例人物丙,丙哥、老丙,云帆科技,算法专家,客户,AI/模型,已确认,2026-12-05,2026-12-12,技术交流顺畅,华东\r\n"
    )
    gb_csv.write_bytes(gb_text.encode("gb18030"))

    res_gb = import_people_source(
        fmt="people-csv",
        source_path=gb_csv,
        memory_home=home,
    )
    assert res_gb["imported_count"] == 1
    card_c = load_person_card(people_dir, people_dir / res_gb["imported_files"][0])
    assert card_c.frontmatter["imported_from"] == "contacts_gb18030.csv#row-1"
    assert card_c.name == "示例人物丙"
    assert card_c.aliases == ("丙哥", "老丙")
    assert card_c.org == "云帆科技"
    assert card_c.role == "算法专家"
    assert card_c.relationship == "客户"
    assert card_c.tags == ("AI", "模型")
    assert card_c.status == "verified"
    assert card_c.identity_verified_as_of == "2026-12-05"
    assert card_c.last_contact_at == "2026-12-12"
    assert "技术交流顺畅" in card_c.body
    assert "- **地区**: 华东" in card_c.body

    # 3. Input validation & overlap guards
    with pytest.raises(MemDockError) as exc_fmt:
        import_people_source(
            fmt="unknown-people-fmt",
            source_path=utf8_csv,
            memory_home=home,
        )
    assert exc_fmt.value.code == ErrorCode.INVALID_ARGUMENT.value

    with pytest.raises(MemDockError) as exc_dir:
        import_people_source(
            fmt="people-csv",
            source_path=tmp_path,
            memory_home=home,
        )
    assert exc_dir.value.code == ErrorCode.INVALID_ARGUMENT.value

    bad_bytes_csv = tmp_path / "corrupt.csv"
    bad_bytes_csv.write_bytes(b"\xff\xff\xfe\xff")
    with pytest.raises(MemDockError) as exc_decode:
        import_people_source(
            fmt="people-csv",
            source_path=bad_bytes_csv,
            memory_home=home,
        )
    assert exc_decode.value.code == ErrorCode.INVALID_ARGUMENT.value

    with pytest.raises(MemDockError) as exc_overlap:
        import_people_source(
            fmt="people-markdown",
            source_path=people_dir,
            memory_home=home,
        )
    assert exc_overlap.value.code == ErrorCode.GUARD_FAILED.value


def test_import_people_incremental_update_existing_backup_and_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from memdock.importers import import_people_source
    from memdock.people import load_person_card

    src = tmp_path / "people_dir"
    src.mkdir()
    alpha_file = src / "alpha.md"
    alpha_file.write_text(
        "# Demo Alpha\n\n- org: Alpha Org\n- role: Engineer\n",
        encoding="utf-8",
        newline="\n",
    )

    home = tmp_path / "memory_home"
    people_dir = home / "people"

    # Initial import
    first = import_people_source(
        fmt="people-markdown",
        source_path=src,
        memory_home=home,
    )
    assert first["imported_count"] == 1
    orig_card = load_person_card(people_dir, people_dir / first["imported_files"][0])
    orig_id = orig_card.id
    orig_bytes = orig_card.file_path.read_bytes()

    # Re-import unchanged -> skipped_unchanged
    second = import_people_source(
        fmt="people-markdown",
        source_path=src,
        memory_home=home,
    )
    assert second["imported_count"] == 0
    assert second["updated_count"] == 0
    assert second["skipped_unchanged"] == 1
    assert second["changed_sources"] == []
    assert orig_card.file_path.read_bytes() == orig_bytes

    # Modify source without update_existing -> changed_sources, disk untouched
    alpha_v2 = "# Demo Alpha\n\n- org: Alpha Org\n- role: Principal Engineer\n"
    alpha_file.write_text(alpha_v2, encoding="utf-8", newline="\n")

    third = import_people_source(
        fmt="people-markdown",
        source_path=src,
        memory_home=home,
        update_existing=False,
    )
    assert third["imported_count"] == 0
    assert third["updated_count"] == 0
    assert third["changed_sources"] == ["alpha.md"]
    assert orig_card.file_path.read_bytes() == orig_bytes
    assert not (home / "private" / "backups").exists()

    # Dry-run with update_existing=True previews update without mutating disk
    dry_upd = import_people_source(
        fmt="people-markdown",
        source_path=src,
        memory_home=home,
        dry_run=True,
        update_existing=True,
    )
    assert dry_upd["dry_run"] is True
    assert dry_upd["updated_count"] == 1
    assert dry_upd["planned_updates"] == [orig_card.rel_path]
    assert orig_card.file_path.read_bytes() == orig_bytes
    assert not (home / "private" / "backups").exists()

    # Apply update_existing=True -> preserves original p_xxxx ID + writes backup
    applied = import_people_source(
        fmt="people-markdown",
        source_path=src,
        memory_home=home,
        update_existing=True,
    )
    assert applied["updated_count"] == 1
    assert applied["updated_files"] == [orig_card.rel_path]
    assert applied["imported_count"] == 0

    updated_card = load_person_card(people_dir, orig_card.file_path)
    assert updated_card.id == orig_id
    assert updated_card.role == "Principal Engineer"
    assert updated_card.frontmatter["imported_source_hash"] == compute_source_hash(
        alpha_v2
    )

    backups = list((home / "private" / "backups").glob(f"*_people_{orig_id}.md"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == orig_bytes

    # Mid-batch rollback: modify alpha again AND add beta, fail post-write verify
    pre_rollback_bytes = orig_card.file_path.read_bytes()
    alpha_file.write_text(
        "# Demo Alpha\n\n- org: Alpha Org\n- role: Staff Engineer\n",
        encoding="utf-8",
        newline="\n",
    )
    (src / "beta.md").write_text(
        "# Demo Beta\n\n- org: Beta Org\n",
        encoding="utf-8",
        newline="\n",
    )

    real_load_person = importers.load_person_card
    verify_calls = 0

    def _flaky_load_person(pdir: Path, file_path: Path) -> Any:
        nonlocal verify_calls
        verify_calls += 1
        if verify_calls >= 2:
            raise MemDockError(
                ErrorCode.GUARD_FAILED, "injected people post-write verify error"
            )
        return real_load_person(pdir, file_path)

    monkeypatch.setattr(importers, "load_person_card", _flaky_load_person)

    with pytest.raises(MemDockError) as exc_rb:
        import_people_source(
            fmt="people-markdown",
            source_path=src,
            memory_home=home,
            update_existing=True,
        )
    assert exc_rb.value.code == ErrorCode.GUARD_FAILED.value

    # Newly created beta card MUST be deleted, modified alpha card MUST be restored
    remaining = sorted(p.name for p in people_dir.glob("*.md"))
    assert remaining == [orig_card.file_path.name]
    assert orig_card.file_path.read_bytes() == pre_rollback_bytes

    # Also verify CSV incremental re-import & update_existing preserves ID and writes backup
    monkeypatch.setattr(importers, "load_person_card", real_load_person)
    csv_file = tmp_path / "team.csv"
    csv_file.write_text(
        "name,org,role,notes\r\nDemo CSV Person,CSV Corp,Analyst,Initial note\r\n",
        encoding="utf-8",
        newline="",
    )
    csv_first = import_people_source(
        fmt="people-csv",
        source_path=csv_file,
        memory_home=home,
    )
    assert csv_first["imported_count"] == 1
    csv_card = load_person_card(people_dir, people_dir / csv_first["imported_files"][0])
    csv_orig_bytes = csv_card.file_path.read_bytes()

    # Re-import with LF line endings -> identical canonical row hash -> skipped_unchanged
    csv_file.write_text(
        "name,org,role,notes\nDemo CSV Person,CSV Corp,Analyst,Initial note\n",
        encoding="utf-8",
        newline="",
    )
    csv_second = import_people_source(
        fmt="people-csv",
        source_path=csv_file,
        memory_home=home,
    )
    assert csv_second["imported_count"] == 0
    assert csv_second["skipped_unchanged"] == 1

    # Modify row and update_existing=True
    csv_file.write_text(
        "name,org,role,notes\nDemo CSV Person,CSV Corp,Lead Analyst,Updated note\n",
        encoding="utf-8",
        newline="",
    )
    csv_upd = import_people_source(
        fmt="people-csv",
        source_path=csv_file,
        memory_home=home,
        update_existing=True,
    )
    assert csv_upd["updated_count"] == 1
    csv_after = load_person_card(people_dir, csv_card.file_path)
    assert csv_after.id == csv_card.id
    assert csv_after.role == "Lead Analyst"
    assert "Updated note" in csv_after.body
    csv_backups = list((home / "private" / "backups").glob(f"*_people_{csv_card.id}.md"))
    assert len(csv_backups) == 1
    assert csv_backups[0].read_bytes() == csv_orig_bytes


def test_import_people_csv_multiline_pem_in_unknown_column_and_nul_csv_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import csv as _csv
    import io as _io
    from memdock.importers import import_people_source

    pem_begin = "-----" + "BEGIN RSA PRIVATE KEY" + "-----"
    pem_body = "ABCD" * 12
    pem_end = "-----" + "END RSA PRIVATE KEY" + "-----"
    fake_pem = f"{pem_begin}\n{pem_body}\n{pem_end}"

    buf = _io.StringIO(newline="")
    writer = _csv.writer(buf)
    writer.writerow(["name", "org", "SSHKey"])
    writer.writerow(["Demo PEM Person", "SecOrg", fake_pem])

    pem_csv = tmp_path / "pem_contacts.csv"
    pem_csv.write_text(buf.getvalue(), encoding="utf-8", newline="")

    # Default fail-closed: multiline PEM in unknown CSV column MUST be caught and skipped
    home_skip = tmp_path / "home_skip"
    res_skip = import_people_source(
        fmt="people-csv",
        source_path=pem_csv,
        memory_home=home_skip,
        allow_secrets=False,
    )
    err_skip = capsys.readouterr().err
    assert res_skip["imported_count"] == 0
    assert res_skip["skipped_secrets"] == 1
    assert res_skip["skipped_count"] == 1
    assert len(res_skip["secret_findings"]) == 1
    assert any(
        f["rule"] == "private_key_block"
        for f in res_skip["secret_findings"][0]["findings"]
    )
    assert pem_body not in err_skip
    assert pem_begin not in err_skip
    assert pem_body not in str(res_skip)
    assert pem_begin not in str(res_skip)

    # Escape hatch: allow_secrets=True imports row with zero secret echo
    home_allow = tmp_path / "home_allow"
    res_allow = import_people_source(
        fmt="people-csv",
        source_path=pem_csv,
        memory_home=home_allow,
        allow_secrets=True,
    )
    err_allow = capsys.readouterr().err
    assert res_allow["imported_count"] == 1
    assert res_allow["skipped_secrets"] == 0
    assert res_allow["allowed_secret_files"] == ["pem_contacts.csv#row-1"]
    assert pem_body not in err_allow
    assert pem_begin not in err_allow
    assert pem_body not in str(res_allow)
    assert pem_begin not in str(res_allow)

    # Malformed CSV containing NUL byte MUST raise MemDockError(INVALID_ARGUMENT), not csv.Error
    nul_csv = tmp_path / "nul_corrupt.csv"
    nul_csv.write_bytes(b"name,org\nDemo\x00Person,Org\n")
    with pytest.raises(MemDockError) as exc_nul:
        import_people_source(
            fmt="people-csv",
            source_path=nul_csv,
            memory_home=home_skip,
        )
    assert exc_nul.value.code == ErrorCode.INVALID_ARGUMENT.value

    # Genuine csv.Error (e.g. field exceeding csv.field_size_limit) MUST also map to INVALID_ARGUMENT
    oversize_csv = tmp_path / "oversize.csv"
    oversize_csv.write_text(
        "name,notes\nDemo," + ("a" * (_csv.field_size_limit() + 16)) + "\n",
        encoding="utf-8",
        newline="",
    )
    with pytest.raises(MemDockError) as exc_csv_err:
        import_people_source(
            fmt="people-csv",
            source_path=oversize_csv,
            memory_home=home_skip,
        )
    assert exc_csv_err.value.code == ErrorCode.INVALID_ARGUMENT.value


# ---------------------------------------------------------------------------
# Task 4: Unified `memdock import` CLI Wiring & Strict Format Guards
# ---------------------------------------------------------------------------


def _run_cli_json_v17(
    argv: list[str],
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, dict[str, Any]]:
    import json
    from memdock import cli

    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


def test_cli_import_people_csv_and_people_markdown_json_and_text(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from memdock import cli
    from memdock.config import HubConfig, ProfileConfig
    from memdock.people import PeopleStore

    home = tmp_path / "memory_home"

    # 1. people-csv --json
    csv_file = tmp_path / "contacts.csv"
    csv_file.write_text(
        "name,org,role,notes\n"
        "Alice CSV,Acme,Engineer,Met at summit\n"
        "Bob CSV,Beta,PM,Follow up\n",
        encoding="utf-8",
        newline="",
    )
    code_csv, res_csv = _run_cli_json_v17(
        [
            "import",
            "--from",
            "people-csv",
            "--source",
            str(csv_file),
            "--memory-home",
            str(home),
            "--json",
        ],
        capsys,
    )
    assert code_csv == 0
    assert res_csv["format"] == "people-csv"
    assert res_csv["imported_count"] == 2
    assert res_csv["updated_count"] == 0

    # Re-import CSV in text mode (without --json): verify concise key counts on stdout
    code_csv_txt = cli.main(
        [
            "import",
            "--from",
            "people-csv",
            "--source",
            str(csv_file),
            "--memory-home",
            str(home),
        ]
    )
    out_csv_txt = capsys.readouterr().out
    assert code_csv_txt == 0
    for token in (
        "imported=0",
        "updated=0",
        "skipped_unchanged=2",
        "changed_sources=0",
        "secrets_skipped=0",
        "skipped_duplicates=0",
        "potential_duplicates=0",
    ):
        assert token in out_csv_txt

    # 2. people-markdown (with potential duplicate & duplicate skip) in --json & text
    md_dir = tmp_path / "people_md"
    md_dir.mkdir()
    (md_dir / "alice_other.md").write_text(
        "# Alice CSV\n\n- org: Gamma\n- role: Advisor\n",
        encoding="utf-8",
    )
    (md_dir / "bob_dup.md").write_text(
        "# Bob CSV\n\n- org: Beta\n",
        encoding="utf-8",
    )
    code_md, res_md = _run_cli_json_v17(
        [
            "import",
            "--from",
            "people-markdown",
            "--source",
            str(md_dir),
            "--memory-home",
            str(home),
            "--json",
        ],
        capsys,
    )
    assert code_md == 0
    assert res_md["format"] == "people-markdown"
    assert res_md["imported_count"] == 1
    assert res_md["skipped_duplicates"] == 1
    assert len(res_md["potential_duplicates"]) == 1

    # Modify alice_other.md and run --update-existing in text mode
    (md_dir / "alice_other.md").write_text(
        "# Alice CSV\n\n- org: Gamma\n- role: Lead Advisor\n",
        encoding="utf-8",
    )
    code_md_upd = cli.main(
        [
            "import",
            "--from",
            "people-markdown",
            "--source",
            str(md_dir),
            "--memory-home",
            str(home),
            "--update-existing",
        ]
    )
    out_md_upd = capsys.readouterr().out
    assert code_md_upd == 0
    for token in (
        "imported=0",
        "updated=1",
        "skipped_unchanged=0",
        "changed_sources=0",
        "secrets_skipped=0",
        "skipped_duplicates=1",
        "potential_duplicates=0",
    ):
        assert token in out_md_upd

    cfg = HubConfig(
        memory_home=home,
        read_only=True,
        profile=ProfileConfig(read_only=True),
        bindings=(),
    )
    people = PeopleStore(cfg).list_all_people()
    assert len(people) == 3


def test_cli_import_business_formats_notion_json_memory_file_and_obsidian_flags(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json
    from memdock import cli

    home = tmp_path / "memory_home"
    _write_person_card(
        home, person_id="p_11111111", name="Alice Zhang", aliases=["Alice"]
    )
    _write_person_card(home, person_id="p_33333333", name="Wang One", aliases=["老王"])
    _write_person_card(home, person_id="p_44444444", name="Wang Two", aliases=["老王"])

    # Initialize spaces via CLI
    for sid in ("notion_sp", "json_sp", "mem_sp", "obs_sp"):
        ws = tmp_path / f"ws_{sid}"
        ws.mkdir()
        init_code, _ = _run_cli_json_v17(
            [
                "init",
                "--workspace",
                str(ws),
                "--space-id",
                sid,
                "--memory-home",
                str(home),
                "--json",
            ],
            capsys,
        )
        assert init_code == 0

    # 1. notion --json and text
    notion_dir = tmp_path / "notion_src"
    notion_dir.mkdir()
    nid = "11112222333344445555666677778888"
    (notion_dir / f"Design Doc {nid}.md").write_text(
        f"# Design Doc {nid}\n\nOwner: [[Alice Zhang]].\n",
        encoding="utf-8",
    )
    code_n, res_n = _run_cli_json_v17(
        [
            "import",
            "--from",
            "notion",
            "--source",
            str(notion_dir),
            "--memory-home",
            str(home),
            "--space-id",
            "notion_sp",
            "--link-people",
            "--json",
        ],
        capsys,
    )
    assert code_n == 0
    assert res_n["imported_count"] == 1
    assert res_n["linked_people_count"] == 1
    assert res_n["imported_files"] == ["L1/Design Doc.md"]

    # 2. json --json
    json_file = tmp_path / "records.json"
    json_file.write_text(
        json.dumps([{"title": "JSON Fact", "content": "Stored via CLI."}]),
        encoding="utf-8",
    )
    code_j, res_j = _run_cli_json_v17(
        [
            "import",
            "--from",
            "json",
            "--source",
            str(json_file),
            "--memory-home",
            str(home),
            "--space-id",
            "json_sp",
            "--json",
        ],
        capsys,
    )
    assert code_j == 0
    assert res_j["imported_count"] == 1

    # 3. memory-file --split-level 2 --json and text
    mem_file = tmp_path / "MEMORY.md"
    mem_file.write_text(
        "# Main Memory\n\n"
        "## Section Alpha\n\nAlpha details.\n\n"
        "## Section Beta\n\nBeta details.\n",
        encoding="utf-8",
    )
    code_m, res_m = _run_cli_json_v17(
        [
            "import",
            "--from",
            "memory-file",
            "--source",
            str(mem_file),
            "--memory-home",
            str(home),
            "--space-id",
            "mem_sp",
            "--split-level",
            "2",
            "--json",
        ],
        capsys,
    )
    assert code_m == 0
    assert res_m["imported_count"] == 2

    # 4. obsidian --link-people --update-existing (initial + modified text output)
    obs_dir = tmp_path / "obs_vault"
    obs_dir.mkdir()
    obs_note = obs_dir / "meeting.md"
    obs_note.write_text(
        "# Meeting v1\n\nTalked with [[Alice]] and [[老王]].\n",
        encoding="utf-8",
    )
    code_o1, res_o1 = _run_cli_json_v17(
        [
            "import",
            "--from",
            "obsidian",
            "--source",
            str(obs_dir),
            "--memory-home",
            str(home),
            "--space-id",
            "obs_sp",
            "--link-people",
            "--json",
        ],
        capsys,
    )
    assert code_o1 == 0
    assert res_o1["imported_count"] == 1
    assert res_o1["linked_people_count"] == 1
    assert len(res_o1["ambiguous_people_links"]) == 1

    # Modify obsidian note and run with --link-people --update-existing without --json
    obs_note.write_text(
        "# Meeting v2\n\nUpdated with [[Alice Zhang]] and [[老王]].\n",
        encoding="utf-8",
    )
    code_o2 = cli.main(
        [
            "import",
            "--from",
            "obsidian",
            "--source",
            str(obs_dir),
            "--memory-home",
            str(home),
            "--space-id",
            "obs_sp",
            "--link-people",
            "--update-existing",
        ]
    )
    out_o2 = capsys.readouterr().out
    assert code_o2 == 0
    for token in (
        "imported=0",
        "updated=1",
        "skipped_unchanged=0",
        "changed_sources=0",
        "secrets_skipped=0",
        "linked_people=1",
        "ambiguous_people=1",
    ):
        assert token in out_o2


@pytest.mark.parametrize(
    "extra_args",
    [
        ["--from", "legacy", "--link-people"],
        ["--from", "legacy", "--update-existing"],
        ["--from", "legacy", "--split-level", "1"],
        ["--from", "people-csv", "--space-id", "work"],
        ["--from", "people-markdown", "--target", "placeholder_target"],
        ["--from", "people-markdown", "--link-people"],
        ["--from", "people-csv", "--split-level", "2"],
        ["--from", "markdown", "--space-id", "work", "--split-level", "2"],
        ["--from", "notion"],
    ],
)
def test_cli_import_strict_format_guards_reject_invalid_combinations(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    extra_args: list[str],
) -> None:
    from memdock import cli

    home = tmp_path / "memory_home"
    src = tmp_path / "src"
    src.mkdir()
    resolved_args = [
        str(tmp_path / "x") if arg == "placeholder_target" else arg
        for arg in extra_args
    ]
    code = cli.main(
        [
            "import",
            "--source",
            str(src),
            "--memory-home",
            str(home),
            *resolved_args,
        ]
    )
    err = capsys.readouterr().err
    assert code == 1
    assert ErrorCode.INVALID_ARGUMENT.value in err


def test_people_pipe_split_aliases_tags_and_link_people(tmp_path: Path) -> None:
    from memdock.importers import (
        _parse_people_multi_value,
        import_memory_file,
        import_people_source,
    )
    from memdock.people import load_person_card

    assert _parse_people_multi_value("老张|Zhang San") == ["老张", "Zhang San"]
    assert _parse_people_multi_value("老张｜Zhang San") == ["老张", "Zhang San"]

    home = tmp_path / "memory_home"
    pdir = home / "people"

    csv_path = tmp_path / "pipe_people.csv"
    csv_path.write_text(
        "name,aliases,tags,identity_verified_as_of\r\n"
        "张三,老张|Zhang San,核心｜架构,2026-12-26\r\n",
        encoding="utf-8",
    )
    csv_res = import_people_source(
        fmt="people-csv",
        source_path=csv_path,
        memory_home=home,
    )
    zhang = load_person_card(pdir, pdir / csv_res["imported_files"][0])
    assert zhang.aliases == ("老张", "Zhang San")
    assert zhang.tags == ("核心", "架构")
    assert zhang.status == "verified"
    assert zhang.identity_verified_as_of == "2026-12-26"

    md_path = tmp_path / "li_si.md"
    md_path.write_text(
        "# 李四\n\n"
        "- aliases: 老李｜Li Si\n"
        "- tags: 产品|战略\n"
        "- identity_verified_as_of: 2026-12-20\n",
        encoding="utf-8",
        newline="\n",
    )
    md_res = import_people_source(
        fmt="people-markdown",
        source_path=md_path,
        memory_home=home,
    )
    li = load_person_card(pdir, pdir / md_res["imported_files"][0])
    assert li.aliases == ("老李", "Li Si")
    assert li.tags == ("产品", "战略")
    assert li.status == "verified"
    assert li.identity_verified_as_of == "2026-12-20"

    # Both pipe-split aliases resolve independently via --link-people
    mem_file = tmp_path / "MEMORY.md"
    mem_file.write_text(
        "# Meeting One\n\nSynced with [[老张]].\n\n"
        "# Meeting Two\n\nReviewed with [[Zhang San]].\n",
        encoding="utf-8",
        newline="\n",
    )
    space_root = home / "spaces" / "work"
    imp_res = import_memory_file(
        source_path=mem_file,
        target_space_root=space_root,
        memory_home=home,
        space_id="work",
        target_layer="L1",
        link_people=True,
    )
    assert imp_res["imported_count"] == 2
    assert imp_res["linked_people_count"] == 2
    assert imp_res["ambiguous_people_links"] == []
    for rel in imp_res["imported_files"]:
        card_text = (space_root / rel).read_text(encoding="utf-8")
        assert zhang.id in card_text


def test_people_import_status_inference_respects_placeholders_and_prose_dates(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from memdock.importers import import_people_source
    from memdock.overview import build_overview, run_dream_audit
    from memdock.people import load_person_card

    home = tmp_path / "memory_home"
    home.mkdir()
    (home / "config.toml").write_text(
        "read_only = true\nbindings = []\n\n[profile]\nread_only = true\n",
        encoding="utf-8",
    )
    pdir = home / "people"

    csv_path = tmp_path / "status_cases.csv"
    csv_path.write_text(
        "name,status,identity_verified_as_of\r\n"
        "VerifiedAuto,,2026-12-26\r\n"
        "PlaceholderKeep,待确认,2026-12-26\r\n"
        "InactiveKeep,inactive,2026-12-26\r\n",
        encoding="utf-8",
    )
    csv_res = import_people_source(
        fmt="people-csv",
        source_path=csv_path,
        memory_home=home,
    )
    assert csv_res["imported_count"] == 3
    by_name = {
        c.name: c
        for c in (load_person_card(pdir, pdir / f) for f in csv_res["imported_files"])
    }
    assert by_name["VerifiedAuto"].status == "verified"
    assert by_name["PlaceholderKeep"].status == "unverified"
    assert by_name["InactiveKeep"].status == "inactive"

    md_dir = tmp_path / "md_cases"
    md_dir.mkdir()
    (md_dir / "fm_placeholder.md").write_text(
        "---\nname: FmPlaceholder\nstatus: 待核验\nidentity_verified_as_of: 2026-12-26\n---\nBody\n",
        encoding="utf-8",
    )
    (md_dir / "bullet_placeholder.md").write_text(
        "# BulletPlaceholder\n\n- 状态：待确认\n- 身份核验日期：2026-12-26\n",
        encoding="utf-8",
    )
    (md_dir / "prose_date.md").write_text(
        "# ProseDate\n\n- 身份依据与确认日期：似乎是 2026-11-15，待确认\n",
        encoding="utf-8",
    )
    (md_dir / "fm_verified.md").write_text(
        "---\nname: FmVerified\nidentity_verified_as_of: 2026-11-15\n---\nBody\n",
        encoding="utf-8",
    )
    md_res = import_people_source(
        fmt="people-markdown",
        source_path=md_dir,
        memory_home=home,
    )
    err = capsys.readouterr().err
    assert md_res["imported_count"] == 4
    assert any("prose_date.md" in w and "free text" in w for w in md_res["warnings"])
    assert "[WARN]" in err

    md_by_name = {
        c.name: c
        for c in (load_person_card(pdir, pdir / f) for f in md_res["imported_files"])
    }
    assert md_by_name["FmPlaceholder"].status == "unverified"
    assert md_by_name["BulletPlaceholder"].status == "unverified"
    assert md_by_name["ProseDate"].status == "unverified"
    assert md_by_name["ProseDate"].identity_verified_as_of == "2026-11-15"
    assert md_by_name["FmVerified"].status == "verified"

    ov = build_overview(home)
    assert ov["people"] == {"total": 7, "verified": 2, "unverified": 4, "inactive": 1}
    audit = run_dream_audit(home, since="2026-11-01")
    assert sorted(p["name"] for p in audit["unverified_people"]) == [
        "BulletPlaceholder",
        "FmPlaceholder",
        "PlaceholderKeep",
        "ProseDate",
    ]




