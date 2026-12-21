"""Tests for V1.5 dual storage modes (external / in_repo), path containment, and cross-module resolution."""

from __future__ import annotations

from pathlib import Path
import pytest

from memdock import admin
from memdock.config import (
    DEFAULT_MEMORY_HOME,
    VALID_CLIENTS,
    VALID_STORAGE_MODES,
    canonical_path,
    load_config,
    resolve_memory_home,
)
from memdock.errors import ErrorCode, MemDockError
from memdock.index import ScanIndexBackend
from memdock.profile import ProfileStore
from memdock.security import SourceTokenRegistry, assert_within_root
from memdock.writer import MemoryWriter


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _write_raw_config(memory_home: Path, text: str) -> Path:
    cfg_path = memory_home / "config.toml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(text, encoding="utf-8", newline="\n")
    return cfg_path


def test_resolve_memory_home_priority(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cli_dir = tmp_path / "cli_home"
    env_memdock = tmp_path / "env_memdock"
    env_memory = tmp_path / "env_memory"

    monkeypatch.delenv("MEMDOCK_HOME", raising=False)
    monkeypatch.delenv("MEMORY_HOME", raising=False)
    assert resolve_memory_home() == DEFAULT_MEMORY_HOME
    assert DEFAULT_MEMORY_HOME == Path.home() / ".memdock"

    monkeypatch.setenv("MEMORY_HOME", str(env_memory))
    assert resolve_memory_home() == env_memory

    # Blank MEMDOCK_HOME is ignored in favor of MEMORY_HOME
    monkeypatch.setenv("MEMDOCK_HOME", "   ")
    assert resolve_memory_home() == env_memory

    monkeypatch.setenv("MEMDOCK_HOME", f"  {env_memdock}  ")
    assert resolve_memory_home() == env_memdock

    # CLI argument beats both environment variables
    assert resolve_memory_home(cli_dir) == cli_dir
    assert resolve_memory_home(f"  {cli_dir}  ") == cli_dir


def test_v13_config_backward_compat(tmp_path: Path) -> None:
    memory_home = tmp_path / "memory_home"
    ws = tmp_path / "ws_legacy"
    ws.mkdir(parents=True)

    _write_raw_config(
        memory_home,
        (
            "read_only = true\n\n"
            "[profile]\n"
            "read_only = true\n\n"
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws))}\n"
            'space_id = "legacy_space"\n'
        ),
    )

    cfg = load_config(memory_home)
    binding = cfg.get_space_binding("legacy_space")
    assert binding.storage_mode == "external"
    assert binding.memory_subdir is None
    assert binding.preset == "general"
    assert binding.client == "antigravity"
    assert "external" in VALID_STORAGE_MODES and "in_repo" in VALID_STORAGE_MODES
    assert {"antigravity", "codex", "claude-desktop", "claude-code", "cursor", "generic"} == VALID_CLIENTS
    assert cfg.resolve_space_root("legacy_space") == canonical_path(
        memory_home / "spaces" / "legacy_space"
    )


def test_in_repo_space_root_and_external_runtime_state(tmp_path: Path) -> None:
    memory_home = tmp_path / "memory_home"
    ws = tmp_path / "my_private_repo"
    (ws / ".memdock" / "L1").mkdir(parents=True)

    _write_raw_config(
        memory_home,
        (
            "read_only = false\n\n"
            "[profile]\n"
            "read_only = false\n\n"
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws))}\n"
            'space_id = "personal_repo"\n'
            "read_only = false\n"
            'storage_mode = "in_repo"\n'
            'memory_subdir = ".memdock"\n'
            'preset = "personal-life"\n'
            'client = "codex"\n'
        ),
    )

    cfg = load_config(memory_home)
    expected_root = canonical_path(ws / ".memdock")
    assert cfg.resolve_space_root("personal_repo") == expected_root

    index = ScanIndexBackend(memory_home, config=cfg)
    writer = MemoryWriter(cfg, index, host_approval_verified=True)

    created = writer.write_card(
        "personal_repo",
        "create",
        layer="L1",
        changes={"title": "Personal Note", "body": "Initial private content."},
        summary="Create personal note",
        evidence="User requested creation",
    )
    card_id = created["id"]
    card_file = expected_root / "L1" / f"{card_id}.md"
    assert card_file.is_file()

    # Search and resolve work via ScanIndexBackend for in_repo space
    page = index.search("personal_repo", query="Personal", layer="L1")
    assert [item.id for item in page.items] == [card_id]
    resolved = index.resolve("personal_repo", card_id)
    assert resolved is not None and resolved.file_path == card_file

    # Update card in place
    updated = writer.write_card(
        "personal_repo",
        "update",
        card_id=card_id,
        base_version=created["version"],
        changes={"body": "Updated private content."},
        summary="Update note",
        evidence="User requested update",
    )
    assert updated["status"] == "updated"
    assert (memory_home / "private" / "backups").is_dir()
    assert any((memory_home / "private" / "backups").glob("*.md"))

    # Soft-delete card -> moves to external memory_home/private/trash
    deleted = writer.write_card(
        "personal_repo",
        "delete",
        card_id=card_id,
        base_version=updated["version"],
        summary="Delete note",
        evidence="User requested delete",
    )
    assert deleted["status"] == "deleted"
    assert not card_file.exists()
    assert any((memory_home / "private" / "trash").glob("*.md"))

    # Runtime state MUST live strictly under memory_home/private, NEVER under <ws>/.memdock
    assert not (expected_root / "private").exists()
    assert (memory_home / "private" / "locks").is_dir()
    assert (memory_home / "private" / "backups").is_dir()
    assert (memory_home / "private" / "trash").is_dir()


def test_in_repo_dot_root_allows_cards_blocks_hidden_children(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    dot_root = ws / ".memdock"
    (dot_root / "L1").mkdir(parents=True)
    card_path = dot_root / "L1" / "a.md"
    card_path.write_text("# ok\n", encoding="utf-8")

    # Dot-prefixed allowed_root itself is permitted
    resolved = assert_within_root(card_path, dot_root)
    assert resolved == canonical_path(card_path)

    # Hidden children inside dot-prefixed root MUST still be rejected with opaque NOT_FOUND
    with pytest.raises(MemDockError) as exc_git:
        assert_within_root(dot_root / ".git" / "config", dot_root)
    assert exc_git.value.code == ErrorCode.NOT_FOUND

    # private/ children inside dot-prefixed root MUST still be rejected with opaque NOT_FOUND
    with pytest.raises(MemDockError) as exc_priv:
        assert_within_root(dot_root / "private" / "x.md", dot_root)
    assert exc_priv.value.code == ErrorCode.NOT_FOUND


def test_in_repo_rejects_escape_workspace_root_git_and_overlap(tmp_path: Path) -> None:
    memory_home = tmp_path / "memory_home"
    ws1 = tmp_path / "ws1"
    ws2 = tmp_path / "ws2"
    ws1.mkdir(parents=True)
    ws2.mkdir(parents=True)

    # 1. Rejects memory_subdir = "."
    _write_raw_config(
        memory_home,
        (
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws1))}\n"
            'space_id = "s1"\n'
            'storage_mode = "in_repo"\n'
            'memory_subdir = "."\n'
        ),
    )
    with pytest.raises(MemDockError) as exc:
        load_config(memory_home)
    assert exc.value.code in {ErrorCode.INVALID_ARGUMENT, ErrorCode.SPACE_UNBOUND}

    # 2. Rejects memory_subdir = "../outside"
    _write_raw_config(
        memory_home,
        (
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws1))}\n"
            'space_id = "s1"\n'
            'storage_mode = "in_repo"\n'
            'memory_subdir = "../outside"\n'
        ),
    )
    with pytest.raises(MemDockError) as exc:
        load_config(memory_home)
    assert exc.value.code in {ErrorCode.INVALID_ARGUMENT, ErrorCode.SPACE_UNBOUND}

    # 3. Rejects memory_subdir inside .git/
    _write_raw_config(
        memory_home,
        (
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws1))}\n"
            'space_id = "s1"\n'
            'storage_mode = "in_repo"\n'
            'memory_subdir = ".git/mem"\n'
        ),
    )
    with pytest.raises(MemDockError) as exc:
        load_config(memory_home)
    assert exc.value.code in {ErrorCode.INVALID_ARGUMENT, ErrorCode.SPACE_UNBOUND}

    # 4. Rejects memory_subdir on external mode
    _write_raw_config(
        memory_home,
        (
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws1))}\n"
            'space_id = "s1"\n'
            'storage_mode = "external"\n'
            'memory_subdir = ".memdock"\n'
        ),
    )
    with pytest.raises(MemDockError) as exc:
        load_config(memory_home)
    assert exc.value.code == ErrorCode.INVALID_ARGUMENT

    # 5. Rejects two spaces whose space_root are ancestor/descendant
    nested_ws = ws1 / "sub"
    nested_ws.mkdir(parents=True)
    _write_raw_config(
        memory_home,
        (
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws1))}\n"
            'space_id = "outer"\n'
            'storage_mode = "in_repo"\n'
            'memory_subdir = "sub"\n\n'
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(nested_ws))}\n"
            'space_id = "inner"\n'
            'storage_mode = "in_repo"\n'
            'memory_subdir = ".memdock"\n'
        ),
    )
    with pytest.raises(MemDockError) as exc:
        load_config(memory_home)
    assert exc.value.code == ErrorCode.SPACE_UNBOUND

    # 6. Rejects two workspaces sharing an in_repo space_id
    _write_raw_config(
        memory_home,
        (
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws1))}\n"
            'space_id = "shared_in_repo"\n'
            'storage_mode = "in_repo"\n'
            'memory_subdir = ".memdock"\n\n'
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws2))}\n"
            'space_id = "shared_in_repo"\n'
            'storage_mode = "in_repo"\n'
            'memory_subdir = ".memdock"\n'
        ),
    )
    with pytest.raises(MemDockError) as exc:
        load_config(memory_home)
    assert exc.value.code == ErrorCode.SPACE_UNBOUND

    # 7. Rejects space_root overlapping memory_home/private or memory_home/user
    _write_raw_config(
        memory_home,
        (
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(memory_home))}\n"
            'space_id = "priv_overlap"\n'
            'storage_mode = "in_repo"\n'
            'memory_subdir = "private"\n'
        ),
    )
    with pytest.raises(MemDockError) as exc:
        load_config(memory_home)
    assert exc.value.code == ErrorCode.SPACE_UNBOUND

    _write_raw_config(
        memory_home,
        (
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(memory_home))}\n"
            'space_id = "user_overlap"\n'
            'storage_mode = "in_repo"\n'
            'memory_subdir = "user"\n'
        ),
    )
    with pytest.raises(MemDockError) as exc:
        load_config(memory_home)
    assert exc.value.code == ErrorCode.SPACE_UNBOUND


def test_in_repo_profile_curation_and_admin_restore(tmp_path: Path) -> None:
    memory_home = tmp_path / "memory_home"
    ws = tmp_path / "personal_ws"
    (ws / ".memdock" / "L1").mkdir(parents=True)

    _write_raw_config(
        memory_home,
        (
            "read_only = false\n\n"
            "[profile]\n"
            "read_only = false\n\n"
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws))}\n"
            'space_id = "inrepo_space"\n'
            "read_only = false\n"
            'storage_mode = "in_repo"\n'
            'memory_subdir = ".memdock"\n'
        ),
    )

    cfg = load_config(memory_home)
    index = ScanIndexBackend(memory_home, config=cfg)
    tokens = SourceTokenRegistry()
    writer = MemoryWriter(cfg, index, host_approval_verified=True)
    profile_store = ProfileStore(cfg, index, tokens, host_approval_verified=True)

    created = writer.write_card(
        "inrepo_space",
        "create",
        layer="L1",
        changes={
            "title": "Communication Style",
            "profile_hint": "Prefer concise bullet summaries.",
            "body": "Always summarize in 3 bullets.",
        },
        summary="Create preference card",
        evidence="User stated preference",
    )
    card_id = created["id"]

    # Profile curation discovers profile_hint from in_repo space
    curation_page = profile_store.list_curation_entries(["inrepo_space"])
    assert len(curation_page.items) == 1
    cand_token = curation_page.items[0].id
    cand_detail = profile_store.read_curation_candidate(["inrepo_space"], cand_token)
    assert cand_detail["profile_hint"] == "Prefer concise bullet summaries."

    # Writing user_profile stores it externally in memory_home/user/profile.md
    write_res = profile_store.write_profile(
        ["inrepo_space"],
        "create",
        changes={
            "add_items": [
                {
                    "text": "Prefer concise bullet summaries.",
                    "sources": [
                        {
                            "source_token": cand_detail["source_token"],
                            "source_version": cand_detail["source_version"],
                        }
                    ],
                }
            ]
        },
        summary="Approve profile item",
        evidence="Confirmed by user",
    )
    assert write_res["status"] == "created"
    assert (memory_home / "user" / "profile.md").is_file()
    assert not (ws / ".memdock" / "user").exists()

    # Normal session reads live-verified profile from in_repo source
    normal_profile = profile_store.read_profile_for_normal_session()
    assert len(normal_profile["items"]) == 1
    assert normal_profile["items"][0]["text"] == "Prefer concise bullet summaries."

    # Update once so we have a backup, then delete so we have a trash entry
    updated = writer.write_card(
        "inrepo_space",
        "update",
        card_id=card_id,
        base_version=created["version"],
        changes={"body": "Updated body before delete."},
        summary="Update before delete",
        evidence="Test backup restore",
    )
    writer.write_card(
        "inrepo_space",
        "delete",
        card_id=card_id,
        base_version=updated["version"],
        summary="Delete card",
        evidence="Test trash restore",
    )
    expected_card_path = canonical_path(ws / ".memdock" / "L1" / f"{card_id}.md")
    assert not expected_card_path.exists()

    # admin.restore_trash restores back to <workspace>/.memdock/L1/... (NOT memory_home/spaces/)
    trash_items = admin.list_trash(memory_home)
    assert len(trash_items) == 1
    restore_res = admin.restore_trash(memory_home, trash_items[0]["filename"])
    assert restore_res["status"] == "restored"
    assert expected_card_path.is_file()
    assert not (memory_home / "spaces" / "inrepo_space").exists()

    # admin.restore_backup restores back to <workspace>/.memdock/L1/...
    backup_items = admin.list_backups(memory_home)
    assert backup_items
    bkp_res = admin.restore_backup(
        memory_home,
        backup_items[0]["filename"],
        "inrepo_space",
        f"L1/{card_id}.md",
        force=True,
    )
    assert bkp_res["status"] == "restored"
    assert expected_card_path.is_file()
    assert not (memory_home / "spaces" / "inrepo_space").exists()


def test_shared_external_space_allows_different_clients(tmp_path: Path) -> None:
    memory_home = tmp_path / "memory_home"
    ws_ag = tmp_path / "ws_antigravity"
    ws_codex = tmp_path / "ws_codex"
    ws_ag.mkdir(parents=True)
    ws_codex.mkdir(parents=True)

    _write_raw_config(
        memory_home,
        (
            "read_only = false\n\n"
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws_ag))}\n"
            'space_id = "shared_work"\n'
            "read_only = false\n"
            'storage_mode = "external"\n'
            'preset = "work-projects"\n'
            'client = "antigravity"\n\n'
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws_codex))}\n"
            'space_id = "shared_work"\n'
            "read_only = false\n"
            'storage_mode = "external"\n'
            'preset = "work-projects"\n'
            'client = "codex"\n'
        ),
    )

    cfg = load_config(memory_home)
    b1 = cfg.resolve_workspace(ws_ag)
    b2 = cfg.resolve_workspace(ws_codex)
    assert b1.space_id == "shared_work" and b1.client == "antigravity"
    assert b2.space_id == "shared_work" and b2.client == "codex"
    assert cfg.resolve_space_root("shared_work") == canonical_path(
        memory_home / "spaces" / "shared_work"
    )


def test_admin_restore_rejects_crafted_space_id_when_config_absent(
    tmp_path: Path,
) -> None:
    memory_home = tmp_path / "memory_home"
    backups_dir = memory_home / "private" / "backups"
    backups_dir.mkdir(parents=True)
    backup_file = backups_dir / "20261221T000000_000000Z_ab_card.md"
    backup_file.write_text(
        "---\nid: m_12345678\ntitle: Test\nlayer: L1\nvalidity: current\n---\nBody\n",
        encoding="utf-8",
    )
    assert not (memory_home / "config.toml").exists()

    for bad_space_id in ("../../outside", "private", "PRIVATE", "a/b"):
        with pytest.raises(MemDockError) as exc:
            admin.restore_backup(
                memory_home,
                backup_file.name,
                bad_space_id,
                "L1/m_12345678.md",
            )
        assert exc.value.code == ErrorCode.INVALID_ARGUMENT


def test_in_repo_rejects_symlink_escape(tmp_path: Path) -> None:
    memory_home = tmp_path / "memory_home"
    ws = tmp_path / "ws"
    outside = tmp_path / "outside_dir"
    ws.mkdir(parents=True)
    outside.mkdir(parents=True)

    link_path = ws / "escape_link"
    try:
        link_path.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("OS does not permit creating directory symlinks without elevation.")

    _write_raw_config(
        memory_home,
        (
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws))}\n"
            'space_id = "sym_escape"\n'
            'storage_mode = "in_repo"\n'
            'memory_subdir = "escape_link"\n'
        ),
    )
    with pytest.raises(MemDockError) as exc:
        load_config(memory_home)
    assert exc.value.code == ErrorCode.SPACE_UNBOUND
