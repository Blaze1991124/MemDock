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
