"""Tests for unified `memdock` CLI and generic Markdown/Obsidian importer (Task 4)."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest

from memdock import __version__, cli
from memdock.cards import scan_space_cards
from memdock.config import load_config

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _run_cli_json(
    argv: list[str],
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, Any]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    return code, payload


def test_memdock_init_defaults_generic_writable_and_external(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    home = tmp_path / "memory_home"

    code, res = _run_cli_json(
        [
            "init",
            "--workspace",
            str(ws),
            "--space-id",
            "demo",
            "--memory-home",
            str(home),
            "--json",
        ],
        capsys,
    )
    assert code == 0
    assert res["client"] == "generic"
    assert res["read_only"] is False
    assert res["write_policy"] == "ask_delete_only"
    assert res["storage_mode"] == "external"
    assert res["files_written"] == []
    assert list(ws.iterdir()) == []

    cfg = load_config(home)
    binding = cfg.get_space_binding("demo")
    assert binding.client == "generic"
    assert binding.read_only is False
    assert cfg.read_only is False

    doc_code, doc = _run_cli_json(
        ["doctor", "--memory-home", str(home), "--json"],
        capsys,
    )
    assert doc_code == 0
    assert doc["healthy"] is True


def test_memdock_init_in_repo_and_codex_client(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = tmp_path / "notes_repo"
    ws.mkdir()
    home = tmp_path / "memory_home"

    code, res = _run_cli_json(
        [
            "init",
            "--workspace",
            str(ws),
            "--space-id",
            "my-notes",
            "--memory-home",
            str(home),
            "--storage",
            "in-repo",
            "--memory-subdir",
            ".memdock",
            "--preset",
            "personal-life",
            "--client",
            "codex",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    assert res["storage_mode"] == "in_repo"
    assert res["client"] == "codex"
    assert (ws / ".memdock").is_dir()
    assert (ws / ".memdock" / "L1").is_dir()
    assert (ws / ".codex" / "config.toml").is_file()

    ver_code, ver = _run_cli_json(
        ["verify", "--memory-home", str(home), "--json"],
        capsys,
    )
    assert ver_code == 0
    assert ver["aligned"] is True


def test_memdock_import_obsidian_into_existing_initialized_space(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    home = tmp_path / "memory_home"

    init_code, _ = _run_cli_json(
        [
            "init",
            "--workspace",
            str(ws),
            "--space-id",
            "demo",
            "--memory-home",
            str(home),
            "--json",
        ],
        capsys,
    )
    assert init_code == 0

    space_root = load_config(home).resolve_space_root("demo")
    existing_card_path = space_root / "L1" / "existing.md"
    existing_card_content = (
        "---\n"
        "id: m_aaaaaaaa\n"
        "title: Existing Card\n"
        "layer: L1\n"
        "validity: current\n"
        "visibility: private\n"
        "updated: 2026-01-01\n"
        "---\n"
        "# Existing\n\nKeep me intact.\n"
    )
    existing_card_path.write_text(existing_card_content, encoding="utf-8")

    # Build fake Obsidian vault
    vault = tmp_path / "obsidian_vault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / ".obsidian" / "app.json").write_text('{"vimMode": true}\n', encoding="utf-8")
    (vault / ".git").mkdir(parents=True)
    (vault / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (vault / ".hidden.md").write_text("# Hidden note\n", encoding="utf-8")

    (vault / "a").mkdir(parents=True)
    (vault / "b").mkdir(parents=True)
    note_a_content = "# Note A\n\nBody from folder A.\n"
    note_b_content = "# Note B\n\nBody from folder B.\n"
    conflict_content = (
        "---\n"
        "id: m_aaaaaaaa\n"
        "layer: L0\n"
        "validity: draft\n"
        "title: Conflicting Note\n"
        "---\n"
        "# Conflict Body\n\nOriginal details preserved.\n"
    )
    (vault / "a" / "note.md").write_text(note_a_content, encoding="utf-8")
    (vault / "b" / "note.md").write_text(note_b_content, encoding="utf-8")
    (vault / "conflict.md").write_text(conflict_content, encoding="utf-8")

    imp_code, imp = _run_cli_json(
        [
            "import",
            "--from",
            "obsidian",
            "--source",
            str(vault),
            "--memory-home",
            str(home),
            "--space-id",
            "demo",
            "--json",
        ],
        capsys,
    )
    assert imp_code == 0
    assert imp["dry_run"] is False
    assert imp["imported_count"] == 3
    assert imp["warning_count"] >= 3
    assert imp["target_layer"] == "L1"
    assert imp["space_id"] == "demo"

    # Source vault untouched
    assert (vault / "a" / "note.md").read_text(encoding="utf-8") == note_a_content
    assert (vault / "b" / "note.md").read_text(encoding="utf-8") == note_b_content
    assert (vault / "conflict.md").read_text(encoding="utf-8") == conflict_content

    # Existing L1 card untouched
    assert existing_card_path.read_text(encoding="utf-8") == existing_card_content

    # Scan all cards in space: 1 existing + 3 imported = 4 cards, zero duplicate IDs
    cards = scan_space_cards(home, "demo", space_root=space_root)
    assert len(cards) == 4
    ids = [c.id for c in cards]
    assert all(cid is not None for cid in ids)
    assert len(set(ids)) == 4

    # Both a/note.md and b/note.md imported with deduplicated filenames
    l1_files = sorted(p.name for p in (space_root / "L1").glob("*.md"))
    assert len(l1_files) == 4
    assert "existing.md" in l1_files

    # Conflicting card normalized while preserving original values
    conflict_cards = [c for c in cards if c.title == "Conflicting Note"]
    assert len(conflict_cards) == 1
    cc = conflict_cards[0]
    assert cc.id != "m_aaaaaaaa"
    assert cc.layer == "L1"
    assert cc.validity == "current"
    assert cc.visibility == "private"
    assert cc.frontmatter.get("imported_id") == "m_aaaaaaaa"
    assert cc.frontmatter.get("imported_layer") == "L0"
    assert cc.frontmatter.get("imported_validity") == "draft"
    assert "Original details preserved." in cc.body


def test_memdock_import_dry_run_writes_nothing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    home = tmp_path / "memory_home"

    code, _ = _run_cli_json(
        [
            "init",
            "--workspace",
            str(ws),
            "--space-id",
            "drydemo",
            "--memory-home",
            str(home),
            "--json",
        ],
        capsys,
    )
    assert code == 0

    vault = tmp_path / "md_notes"
    vault.mkdir()
    (vault / "one.md").write_text("# One\n", encoding="utf-8")
    (vault / "two.md").write_text("# Two\n", encoding="utf-8")

    imp_code, imp = _run_cli_json(
        [
            "import",
            "--from",
            "markdown",
            "--source",
            str(vault),
            "--memory-home",
            str(home),
            "--space-id",
            "drydemo",
            "--dry-run",
            "--json",
        ],
        capsys,
    )
    assert imp_code == 0
    assert imp["dry_run"] is True
    assert imp["imported_count"] == 2
    assert len(imp["planned_files"]) == 2

    space_root = load_config(home).resolve_space_root("drydemo")
    assert list((space_root / "L1").glob("*.md")) == []


def test_memdock_cli_delegates_admin_and_legacy_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    home = tmp_path / "memory_home"

    init_code, _ = _run_cli_json(
        [
            "init",
            "--workspace",
            str(ws),
            "--space-id",
            "work",
            "--memory-home",
            str(home),
            "--json",
        ],
        capsys,
    )
    assert init_code == 0

    # Delegate doctor, trash list, backups list
    doc_code, doc = _run_cli_json(["doctor", "--memory-home", str(home), "--json"], capsys)
    assert doc_code == 0
    assert doc["healthy"] is True

    trash_code, trash_items = _run_cli_json(
        ["trash", "list", "--memory-home", str(home), "--json"],
        capsys,
    )
    assert trash_code == 0
    assert trash_items == []

    bkp_code, bkp_items = _run_cli_json(
        ["backups", "list", "--memory-home", str(home), "--json"],
        capsys,
    )
    assert bkp_code == 0
    assert bkp_items == []

    # Delegate legacy import
    legacy_src = tmp_path / "legacy_src"
    (legacy_src / "L1").mkdir(parents=True)
    (legacy_src / "L1" / "fact.md").write_text(
        "---\ntitle: Legacy Fact\nlayer: L1\nvalidity: current\n---\nLegacy body.\n",
        encoding="utf-8",
    )
    legacy_target = tmp_path / "legacy_target"

    leg_code, leg = _run_cli_json(
        [
            "import",
            "--from",
            "legacy",
            "--source",
            str(legacy_src),
            "--target",
            str(legacy_target),
            "--space-id",
            "legacy_space",
            "--json",
        ],
        capsys,
    )
    assert leg_code == 0
    assert leg["staged_card_count"] == 1
    assert leg["verified"] is True
    assert (legacy_target / "L1" / "fact.md").is_file()


def test_memdock_version_flags(capsys: pytest.CaptureFixture[str]) -> None:
    for flag in ("--version", "-V"):
        with pytest.raises(SystemExit) as exc_info:
            cli.main([flag])
        assert exc_info.value.code == 0
        out = capsys.readouterr().out.strip()
        assert out == f"memdock {__version__}"


def test_memdock_cli_lang_option_on_init_bind_and_curate(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "memory_home"
    ws_init = tmp_path / "init_ws"
    ws_init.mkdir()
    ws_bind = tmp_path / "bind_ws"
    ws_bind.mkdir()
    ws_cur = tmp_path / "cur_ws"
    ws_cur.mkdir()
    repo_root = Path(__file__).resolve().parent.parent

    # init default -> English
    code, _ = _run_cli_json(
        [
            "init",
            "--workspace",
            str(ws_init),
            "--space-id",
            "init-demo",
            "--memory-home",
            str(home),
            "--client",
            "codex",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    en_rules = (ws_init / ".codex" / "memdock-rules.md").read_text(encoding="utf-8")
    assert _CJK_RE.search(en_rules) is None
    assert "Card Authoring Conventions" in en_rules

    # init --allow-update --lang zh -> Chinese
    code, _ = _run_cli_json(
        [
            "init",
            "--workspace",
            str(ws_init),
            "--space-id",
            "init-demo",
            "--memory-home",
            str(home),
            "--client",
            "codex",
            "--lang",
            "zh",
            "--allow-update",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    zh_rules = (ws_init / ".codex" / "memdock-rules.md").read_text(encoding="utf-8")
    assert _CJK_RE.search(zh_rules) is not None
    assert "写卡规范" in zh_rules

    # bind default -> English; bind --lang zh -> Chinese
    code, _ = _run_cli_json(
        [
            "bind",
            "--workspace",
            str(ws_bind),
            "--space-id",
            "bind-demo",
            "--memory-home",
            str(home),
            "--client",
            "claude-code",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    bind_en = (ws_bind / ".memdock-rules.md").read_text(encoding="utf-8")
    assert _CJK_RE.search(bind_en) is None

    code, _ = _run_cli_json(
        [
            "bind",
            "--workspace",
            str(ws_bind),
            "--space-id",
            "bind-demo",
            "--memory-home",
            str(home),
            "--client",
            "claude-code",
            "--lang",
            "zh",
            "--allow-update",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    bind_zh = (ws_bind / ".memdock-rules.md").read_text(encoding="utf-8")
    assert _CJK_RE.search(bind_zh) is not None
    assert "核心操作规则" in bind_zh

    # curate default -> English; curate --lang zh -> Chinese
    code, _ = _run_cli_json(
        [
            "curate",
            "--workspace",
            str(ws_cur),
            "--allowed-spaces",
            "init-demo",
            "--memory-home",
            str(home),
            "--memdock-repo",
            str(repo_root),
            "--json",
        ],
        capsys,
    )
    assert code == 0
    cur_en = (
        ws_cur / ".agents" / "plugins" / "memory-hub-curation" / "rules" / "AGENTS.md"
    ).read_text(encoding="utf-8")
    assert _CJK_RE.search(cur_en) is None
    assert "user_profile" in cur_en

    code, _ = _run_cli_json(
        [
            "curate",
            "--workspace",
            str(ws_cur),
            "--allowed-spaces",
            "init-demo",
            "--memory-home",
            str(home),
            "--memdock-repo",
            str(repo_root),
            "--lang",
            "zh",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    cur_zh = (
        ws_cur / ".agents" / "plugins" / "memory-hub-curation" / "rules" / "AGENTS.md"
    ).read_text(encoding="utf-8")
    assert _CJK_RE.search(cur_zh) is not None
    assert "画像整理会话规则" in cur_zh

    # doctor and verify both pass
    doc_code, doc = _run_cli_json(["doctor", "--memory-home", str(home), "--json"], capsys)
    assert doc_code == 0
    assert doc["healthy"] is True

    ver_code, ver = _run_cli_json(["verify", "--memory-home", str(home), "--json"], capsys)
    assert ver_code == 0
    assert ver["aligned"] is True
