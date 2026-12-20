"""Tests for Task 1: error model, config loading, and security boundaries."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from conftest import SandboxEnv, write_config
from memdock.config import (
    HubConfig,
    ProfileConfig,
    SpaceBinding,
    canonical_key,
    canonical_path,
    load_config,
)
from memdock.errors import ErrorCode, MemDockError
from memdock.security import (
    SourceTokenRegistry,
    assert_within_root,
    resolve_session_binding,
)


def test_config_defaults_read_only_and_double_gate(sandbox_home: SandboxEnv) -> None:
    # Default config written by fixture is strictly read-only everywhere.
    cfg_default = load_config(sandbox_home.memory_home)
    assert cfg_default.read_only is True
    assert cfg_default.profile.read_only is True
    assert cfg_default.is_space_writable("work") is False
    assert cfg_default.is_space_writable("family") is False
    assert cfg_default.is_profile_writable() is False

    # Omitting read_only keys everywhere must still default to True.
    raw_minimal = (
        f'[[bindings]]\nworkspace = "{sandbox_home.ws_work.as_posix()}"\n'
        'space_id = "work"\n'
    )
    sandbox_home.config_path.write_text(raw_minimal, encoding="utf-8", newline="\n")
    cfg_minimal = load_config(sandbox_home.memory_home)
    assert cfg_minimal.read_only is True
    assert cfg_minimal.profile.read_only is True
    assert cfg_minimal.get_space_binding("work").read_only is True
    assert cfg_minimal.is_space_writable("work") is False
    assert cfg_minimal.is_profile_writable() is False

    # Global read_only=true blocks even when space and profile opt in to false.
    sandbox_home.write_config(
        sandbox_home.default_bindings(work_read_only=False),
        read_only=True,
        profile_read_only=False,
    )
    cfg_global_locked = load_config(sandbox_home.memory_home)
    assert cfg_global_locked.is_space_writable("work") is False
    assert cfg_global_locked.is_profile_writable() is False

    # Global read_only=false + space omitted still blocks; only explicit false unlocks.
    sandbox_home.write_config(
        sandbox_home.default_bindings(work_read_only=False),
        read_only=False,
        profile_read_only=True,
    )
    cfg_work_open = load_config(sandbox_home.memory_home)
    assert cfg_work_open.is_space_writable("work") is True
    assert cfg_work_open.is_space_writable("family") is False
    assert cfg_work_open.is_profile_writable() is False

    # Profile writability is controlled independently of space writability.
    sandbox_home.write_config(
        sandbox_home.default_bindings(work_read_only=True),
        read_only=False,
        profile_read_only=False,
    )
    cfg_profile_open = load_config(sandbox_home.memory_home)
    assert cfg_profile_open.is_space_writable("work") is False
    assert cfg_profile_open.is_profile_writable() is True

    # Unknown space lookup fails closed with SPACE_UNBOUND.
    with pytest.raises(MemDockError) as exc_info:
        cfg_profile_open.get_space_binding("unknown")
    assert exc_info.value.code == ErrorCode.SPACE_UNBOUND
    assert exc_info.value.to_dict() == {
        "error": {
            "code": "SPACE_UNBOUND",
            "message": exc_info.value.message,
        }
    }

    # Missing config.toml raises SPACE_UNBOUND.
    empty_home = sandbox_home.root / "empty_home"
    empty_home.mkdir()
    with pytest.raises(MemDockError) as missing_exc:
        load_config(empty_home)
    assert missing_exc.value.code == ErrorCode.SPACE_UNBOUND


def test_windows_case_and_trailing_slash_workspace_match(
    sandbox_home: SandboxEnv,
) -> None:
    ws_dir = sandbox_home.root / "WS_Proj"
    ws_dir.mkdir()
    sandbox_home.write_config(
        [{"workspace": ws_dir, "space_id": "work"}],
        read_only=True,
    )
    cfg = load_config(sandbox_home.memory_home)

    variant_str = str(ws_dir) + os.sep + os.sep
    if os.name == "nt":
        variant_str = variant_str[0].lower() + variant_str[1:]
        variant_str = variant_str.replace("WS_Proj", "ws_proj")

    binding = cfg.resolve_workspace(Path(variant_str))
    assert binding.space_id == "work"
    assert binding.workspace == canonical_path(ws_dir)
    assert canonical_key(Path(variant_str)) == canonical_key(ws_dir)

    if os.name == "nt":
        drive_root = Path("C:\\")
        assert canonical_key(drive_root) == "c:\\"


def test_duplicate_workspace_binding_raises_space_unbound(
    sandbox_home: SandboxEnv,
) -> None:
    ws_a = sandbox_home.ws_work
    ws_variant = Path(str(ws_a).lower() + os.sep) if os.name == "nt" else Path(str(ws_a) + "/")

    # Conflicting duplicate workspace mapping to different spaces.
    write_config(
        sandbox_home.memory_home,
        [
            {"workspace": ws_a, "space_id": "work"},
            {"workspace": ws_variant, "space_id": "family"},
        ],
    )
    with pytest.raises(MemDockError) as exc_info:
        load_config(sandbox_home.memory_home)
    assert exc_info.value.code == ErrorCode.SPACE_UNBOUND

    # Duplicate workspace mapping even to the same space is rejected.
    write_config(
        sandbox_home.memory_home,
        [
            {"workspace": ws_a, "space_id": "work"},
            {"workspace": ws_variant, "space_id": "work"},
        ],
    )
    with pytest.raises(MemDockError) as dup_same_exc:
        load_config(sandbox_home.memory_home)
    assert dup_same_exc.value.code == ErrorCode.SPACE_UNBOUND

    # Two distinct workspaces sharing one space_id are allowed with identical settings...
    ws_extra = sandbox_home.root / "ws_work_aux"
    ws_extra.mkdir()
    write_config(
        sandbox_home.memory_home,
        [
            {
                "workspace": ws_a,
                "space_id": "work",
                "read_only": False,
                "allowed_extra_fields": ["project"],
            },
            {
                "workspace": ws_extra,
                "space_id": "work",
                "read_only": False,
                "allowed_extra_fields": ["project"],
            },
        ],
        read_only=False,
    )
    shared_cfg = load_config(sandbox_home.memory_home)
    assert shared_cfg.resolve_workspace(ws_a).space_id == "work"
    assert shared_cfg.resolve_workspace(ws_extra).space_id == "work"
    assert shared_cfg.get_space_binding("work").allowed_extra_fields == ("project",)

    # ...but rejected when their space settings conflict.
    write_config(
        sandbox_home.memory_home,
        [
            {"workspace": ws_a, "space_id": "work", "read_only": False},
            {"workspace": ws_extra, "space_id": "work", "read_only": True},
        ],
        read_only=False,
    )
    with pytest.raises(MemDockError) as conflict_exc:
        load_config(sandbox_home.memory_home)
    assert conflict_exc.value.code == ErrorCode.SPACE_UNBOUND

    # Direct HubConfig construction with duplicate workspaces also fails resolve_workspace.
    manual_cfg = HubConfig(
        memory_home=canonical_path(sandbox_home.memory_home),
        read_only=True,
        profile=ProfileConfig(read_only=True),
        bindings=(
            SpaceBinding(workspace=canonical_path(ws_a), space_id="work"),
            SpaceBinding(workspace=canonical_path(ws_a), space_id="family"),
        ),
    )
    with pytest.raises(MemDockError) as manual_exc:
        manual_cfg.resolve_workspace(ws_a)
    assert manual_exc.value.code == ErrorCode.SPACE_UNBOUND


@pytest.mark.parametrize(
    "bad_space_id",
    [
        "",
        "private",
        "Private",
        "PRIVATE",
        "../work",
        "work/sub",
        "work\\sub",
        ".hidden",
        "-leading-dash",
        "_leading_underscore",
        "has space",
        "a" * 65,
        "工作",
    ],
)
def test_invalid_space_id_rejected(
    sandbox_home: SandboxEnv, bad_space_id: str
) -> None:
    write_config(
        sandbox_home.memory_home,
        [{"workspace": sandbox_home.ws_work, "space_id": bad_space_id}],
    )
    with pytest.raises(MemDockError) as exc_info:
        load_config(sandbox_home.memory_home)
    if bad_space_id.lower() == "private":
        assert exc_info.value.code == ErrorCode.SPACE_UNBOUND
    else:
        assert exc_info.value.code in {ErrorCode.INVALID_ARGUMENT, ErrorCode.SPACE_UNBOUND}


def test_resolve_session_binding_explicit_and_roots(
    sandbox_home: SandboxEnv,
) -> None:
    cfg = load_config(sandbox_home.memory_home)

    # Explicit workspace always wins even if mcp_roots is empty or has multiple roots.
    explicit_binding = resolve_session_binding(
        cfg,
        explicit_workspace=sandbox_home.ws_work,
        mcp_roots=[sandbox_home.ws_family, sandbox_home.ws_investing],
    )
    assert explicit_binding.space_id == "work"

    # Single matching root binds cleanly.
    root_binding = resolve_session_binding(
        cfg,
        explicit_workspace=None,
        mcp_roots=[sandbox_home.ws_family],
    )
    assert root_binding.space_id == "family"

    # None, empty list, multiple roots, or unbound root all raise SPACE_UNBOUND.
    unbound_dir = sandbox_home.root / "ws_unbound"
    unbound_dir.mkdir()
    for bad_roots in (
        None,
        [],
        [sandbox_home.ws_work, sandbox_home.ws_family],
        [unbound_dir],
    ):
        with pytest.raises(MemDockError) as exc_info:
            resolve_session_binding(cfg, explicit_workspace=None, mcp_roots=bad_roots)
        assert exc_info.value.code == ErrorCode.SPACE_UNBOUND


def test_assert_within_root_blocks_traversal_hidden_private_and_symlink(
    sandbox_home: SandboxEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = sandbox_home.spaces["work"]
    family_secret = sandbox_home.write_card(
        "family", "L1/secret_family.md", {"id": "m_fam"}, "private family fact"
    )
    valid_card = sandbox_home.write_card(
        "work", "L1/valid.md", {"id": "m_ok"}, "work fact"
    )
    private_backup = sandbox_home.private_dir / "backups" / "snap.md"
    private_backup.write_text("backup", encoding="utf-8")

    # Valid path passes and returns canonical Path.
    assert assert_within_root(valid_card, work_root) == canonical_path(valid_card)
    assert assert_within_root(Path("L1/valid.md"), work_root) == canonical_path(valid_card)

    # Traversal outside root and internal dot-dot segments are blocked without leakage.
    for target in (
        work_root / ".." / "family" / "L1" / "secret_family.md",
        work_root / "L1" / ".." / "L1" / "valid.md",
        work_root / ".git" / "config",
        work_root / "L1" / ".hidden.md",
        sandbox_home.memory_home / "private" / "backups" / "snap.md",
    ):
        root = (
            sandbox_home.memory_home
            if "private" in target.parts
            else work_root
        )
        with pytest.raises(MemDockError) as exc_info:
            assert_within_root(target, root)
        assert exc_info.value.code == ErrorCode.NOT_FOUND
        assert exc_info.value.message == "Resource not found."
        assert "family" not in exc_info.value.message
        assert "private" not in exc_info.value.message
        assert ".git" not in exc_info.value.message
        assert str(family_secret) not in exc_info.value.message

    # allow_private=True permits private/ entries, but still blocks hidden segments.
    assert assert_within_root(
        private_backup, sandbox_home.memory_home, allow_private=True
    ) == canonical_path(private_backup)
    hidden_in_private = sandbox_home.private_dir / ".env"
    hidden_in_private.write_text("secret", encoding="utf-8")
    with pytest.raises(MemDockError) as hidden_priv_exc:
        assert_within_root(
            hidden_in_private, sandbox_home.memory_home, allow_private=True
        )
    assert hidden_priv_exc.value.code == ErrorCode.NOT_FOUND

    # Symlink escape: test real symlink when permitted, and always test realpath escape.
    link_path = work_root / "L1" / "escape_link.md"
    try:
        os.symlink(family_secret, link_path)
    except OSError:
        # Unprivileged Windows accounts cannot create symlinks; verify via realpath simulation.
        link_path.write_text("placeholder", encoding="utf-8")
        real_realpath = os.path.realpath

        def fake_realpath(path: str) -> str:
            if os.path.normcase(str(path)) == os.path.normcase(str(link_path)):
                return real_realpath(str(family_secret))
            return real_realpath(path)

        monkeypatch.setattr(os.path, "realpath", fake_realpath)
    else:
        assert link_path.is_symlink()

    with pytest.raises(MemDockError) as sym_exc:
        assert_within_root(link_path, work_root)
    assert sym_exc.value.code == ErrorCode.NOT_FOUND
    assert sym_exc.value.message == "Resource not found."
    assert str(family_secret) not in sym_exc.value.message


def test_source_token_registry_opaque_roundtrip_and_invalid() -> None:
    registry = SourceTokenRegistry()
    token = registry.issue("work_secret_space", "m_014", "v_abc123def456")

    assert token.startswith("tok_")
    hex_part = token.removeprefix("tok_")
    assert len(hex_part) >= 16
    assert all(ch in "0123456789abcdef" for ch in hex_part)
    assert "work_secret_space" not in token
    assert "m_014" not in token
    assert "v_abc123def456" not in token

    assert registry.resolve(token) == ("work_secret_space", "m_014", "v_abc123def456")

    # Different triples get distinct tokens.
    token_other = registry.issue("family", "m_014", "v_abc123def456")
    assert token_other != token
    assert registry.resolve(token_other) == ("family", "m_014", "v_abc123def456")

    # Unknown tokens fail with INVALID_ARGUMENT.
    with pytest.raises(MemDockError) as exc_info:
        registry.resolve("tok_nonexistent")
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT
