"""Tests for V1.7 M1 Task 1: config schema extensions and SessionCapabilities."""

from __future__ import annotations

from pathlib import Path

import pytest

from memdock.capabilities import (
    SessionCapabilities,
    build_curation_capabilities,
    build_hub_capabilities,
    build_normal_capabilities,
    parse_hub_card_id,
)
from memdock.config import (
    RESERVED_NEW_SPACE_IDS,
    VALID_PEOPLE_ACCESS,
    DigestConfig,
    HubConfig,
    PeopleConfig,
    ProfileConfig,
    SpaceBinding,
    canonical_path,
    load_config,
)
from memdock.errors import ErrorCode, MemDockError


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _write_raw_config(memory_home: Path, text: str) -> Path:
    cfg_path = memory_home / "config.toml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(text, encoding="utf-8", newline="\n")
    return cfg_path


def test_constants_and_hub_config_backward_compat(tmp_path: Path) -> None:
    assert VALID_PEOPLE_ACCESS == frozenset({"none", "read_only", "read_write"})
    assert RESERVED_NEW_SPACE_IDS == frozenset({"private", "people", "digest", "profile"})

    ws = tmp_path / "ws"
    ws.mkdir()
    # Existing 4-arg HubConfig callers continue to work without specifying people/digest.
    cfg = HubConfig(
        memory_home=canonical_path(tmp_path / "home"),
        read_only=False,
        profile=ProfileConfig(read_only=True),
        bindings=(SpaceBinding(workspace=canonical_path(ws), space_id="work"),),
    )
    assert cfg.people == PeopleConfig(read_only=True, allowed_extra_fields=())
    assert cfg.digest == DigestConfig(read_only=True)
    assert cfg.is_people_writable() is False
    assert cfg.is_digest_writable() is False
    assert cfg.list_space_ids() == ["work"]


def test_load_config_people_digest_defaults_and_double_gate(tmp_path: Path) -> None:
    home = tmp_path / "memory_home"
    ws1 = tmp_path / "ws1"
    ws2 = tmp_path / "ws2"
    ws1.mkdir()
    ws2.mkdir()

    # Empty bindings + omitted [people]/[digest] sections are valid and default read-only.
    _write_raw_config(home, "read_only = false\n")
    cfg_empty = load_config(home)
    assert cfg_empty.bindings == ()
    assert cfg_empty.list_space_ids() == []
    assert cfg_empty.people == PeopleConfig(read_only=True, allowed_extra_fields=())
    assert cfg_empty.digest == DigestConfig(read_only=True)
    assert cfg_empty.is_people_writable() is False
    assert cfg_empty.is_digest_writable() is False

    # Global read_only=true blocks even when [people] and [digest] set read_only=false.
    _write_raw_config(
        home,
        (
            "read_only = true\n\n"
            "[people]\n"
            "read_only = false\n"
            'allowed_extra_fields = ["relation_tier", "our_owner"]\n\n'
            "[digest]\n"
            "read_only = false\n"
        ),
    )
    cfg_locked = load_config(home)
    assert cfg_locked.people == PeopleConfig(
        read_only=False, allowed_extra_fields=("relation_tier", "our_owner")
    )
    assert cfg_locked.digest == DigestConfig(read_only=False)
    assert cfg_locked.is_people_writable() is False
    assert cfg_locked.is_digest_writable() is False

    # Global read_only=false unlocks [people] and [digest] independently.
    _write_raw_config(
        home,
        (
            "read_only = false\n\n"
            "[people]\n"
            "read_only = false\n"
            'allowed_extra_fields = ["relation_tier"]\n\n'
            "[digest]\n"
            "read_only = true\n\n"
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws1))}\n"
            'space_id = "alpha"\n\n'
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws2))}\n"
            'space_id = "beta"\n'
        ),
    )
    cfg_open = load_config(home)
    assert cfg_open.is_people_writable() is True
    assert cfg_open.is_digest_writable() is False
    assert cfg_open.list_space_ids() == ["alpha", "beta"]


def test_load_config_invalid_people_or_digest_sections(tmp_path: Path) -> None:
    home = tmp_path / "memory_home"

    bad_configs = [
        'people = "invalid"\n',
        'digest = "invalid"\n',
        '[people]\nread_only = "no"\n',
        '[people]\nallowed_extra_fields = "tier"\n',
        '[people]\nallowed_extra_fields = ["valid", ""]\n',
        '[digest]\nread_only = 123\n',
    ]
    for raw in bad_configs:
        _write_raw_config(home, raw)
        with pytest.raises(MemDockError) as exc_info:
            load_config(home)
        assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT


def test_binding_v17_fields_and_shared_space_signature(tmp_path: Path) -> None:
    home = tmp_path / "memory_home"
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()

    # Two workspaces sharing external space_id "work" can differ in people_access & hub_* fields.
    _write_raw_config(
        home,
        (
            "read_only = false\n\n"
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws_a))}\n"
            'space_id = "work"\n'
            "read_only = false\n"
            'people_access = "read_write"\n'
            'hub_clients = ["antigravity", "codex", "antigravity"]\n'
            'hub_allowed_spaces = ["work", "family", "work"]\n'
            'hub_exclude_spaces = ["secret"]\n\n'
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws_b))}\n"
            'space_id = "work"\n'
            "read_only = false\n"
            'people_access = "none"\n'
            "hub_clients = []\n"
            'hub_allowed_spaces = ["*"]\n'
            "hub_exclude_spaces = []\n"
        ),
    )
    cfg = load_config(home)
    b_a = cfg.resolve_workspace(ws_a)
    b_b = cfg.resolve_workspace(ws_b)
    assert b_a.people_access == "read_write"
    assert b_a.hub_clients == ("antigravity", "codex")
    assert b_a.hub_allowed_spaces == ("work", "family")
    assert b_a.hub_exclude_spaces == ("secret",)

    assert b_b.people_access == "none"
    assert b_b.hub_clients == ()
    assert b_b.hub_allowed_spaces == ("*",)
    assert b_b.hub_exclude_spaces == ()

    # list_space_ids deduplicates preserving declaration order.
    assert cfg.list_space_ids() == ["work"]
    assert cfg.get_space_binding("work").space_id == "work"


@pytest.mark.parametrize(
    "extra_toml",
    [
        'people_access = "admin"\n',
        'people_access = 1\n',
        'hub_clients = ["unknown_client"]\n',
        'hub_clients = "codex"\n',
        "hub_allowed_spaces = []\n",
        'hub_allowed_spaces = ["*", "work"]\n',
        'hub_allowed_spaces = ["../bad"]\n',
        'hub_allowed_spaces = [""]\n',
        'hub_exclude_spaces = [""]\n',
        'hub_exclude_spaces = "work"\n',
    ],
)
def test_binding_v17_validation_errors(tmp_path: Path, extra_toml: str) -> None:
    home = tmp_path / "memory_home"
    ws = tmp_path / "ws"
    ws.mkdir()
    _write_raw_config(
        home,
        (
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws))}\n"
            'space_id = "work"\n'
            + extra_toml
        ),
    )
    with pytest.raises(MemDockError) as exc_info:
        load_config(home)
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT


def test_in_repo_rejects_overlap_with_people_dir(tmp_path: Path) -> None:
    home = tmp_path / "memory_home"
    home.mkdir(parents=True)

    # Case 1: workspace is memory_home and memory_subdir = "people"
    _write_raw_config(
        home,
        (
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(home))}\n"
            'space_id = "bad_people"\n'
            'storage_mode = "in_repo"\n'
            'memory_subdir = "people"\n'
        ),
    )
    with pytest.raises(MemDockError) as exc1:
        load_config(home)
    assert exc1.value.code == ErrorCode.SPACE_UNBOUND

    # Case 2: workspace is memory_home/people and memory_subdir = "nested"
    people_ws = home / "people"
    people_ws.mkdir(parents=True)
    _write_raw_config(
        home,
        (
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(people_ws))}\n"
            'space_id = "bad_nested"\n'
            'storage_mode = "in_repo"\n'
            'memory_subdir = "nested"\n'
        ),
    )
    with pytest.raises(MemDockError) as exc2:
        load_config(home)
    assert exc2.value.code == ErrorCode.SPACE_UNBOUND


def test_build_normal_capabilities(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    for access in ("none", "read_only", "read_write"):
        binding = SpaceBinding(workspace=ws, space_id="work", people_access=access)
        caps = build_normal_capabilities(binding)
        assert isinstance(caps, SessionCapabilities)
        assert caps == SessionCapabilities(
            mode="normal",
            allowed_spaces=("work",),
            writable_spaces=("work",),
            people_access=access,
            digest_access="none",
            profile_access="read_only",
        )


def test_build_hub_capabilities(tmp_path: Path) -> None:
    home = tmp_path / "memory_home"
    ws_work = tmp_path / "ws_work"
    ws_work_2 = tmp_path / "ws_work_2"
    ws_family = tmp_path / "ws_family"
    ws_secret = tmp_path / "ws_secret"
    for p in (ws_work, ws_work_2, ws_family, ws_secret):
        p.mkdir()

    # Empty config allows wildcard -> empty allowed_spaces
    empty_cfg = HubConfig(
        memory_home=canonical_path(home),
        read_only=False,
        profile=ProfileConfig(read_only=True),
        bindings=(),
    )
    caps_empty = build_hub_capabilities(empty_cfg, None)
    assert caps_empty == SessionCapabilities(
        mode="hub",
        allowed_spaces=(),
        writable_spaces=(),
        people_access="read_write",
        digest_access="read_write",
        profile_access="read_only",
    )
    assert build_hub_capabilities(empty_cfg, ["*"]) == caps_empty

    cfg = HubConfig(
        memory_home=canonical_path(home),
        read_only=False,
        profile=ProfileConfig(read_only=True),
        bindings=(
            SpaceBinding(workspace=canonical_path(ws_work), space_id="work"),
            SpaceBinding(workspace=canonical_path(ws_work_2), space_id="work"),
            SpaceBinding(workspace=canonical_path(ws_family), space_id="family"),
            SpaceBinding(workspace=canonical_path(ws_secret), space_id="secret"),
        ),
    )

    # Wildcard preserves declaration order, deduplicates, and subtracts exclude_spaces.
    caps_wild = build_hub_capabilities(
        cfg, ["*"], exclude_spaces=["secret", "nonexistent"]
    )
    assert caps_wild.allowed_spaces == ("work", "family")
    assert caps_wild.writable_spaces == ()
    assert caps_wild.people_access == "read_write"
    assert caps_wild.digest_access == "read_write"
    assert caps_wild.profile_access == "read_only"

    # hub_read_only downgrades people_access & digest_access to read_only.
    caps_ro = build_hub_capabilities(cfg, None, hub_read_only=True)
    assert caps_ro.allowed_spaces == ("work", "family", "secret")
    assert caps_ro.people_access == "read_only"
    assert caps_ro.digest_access == "read_only"

    # Explicit list deduplicates preserving order and subtracts exclude_spaces.
    caps_explicit = build_hub_capabilities(
        cfg,
        ["family", "work", "family", "secret"],
        exclude_spaces=["secret"],
    )
    assert caps_explicit.allowed_spaces == ("family", "work")

    # Mixing "*" with other IDs raises INVALID_ARGUMENT.
    with pytest.raises(MemDockError) as exc_mix:
        build_hub_capabilities(cfg, ["*", "work"])
    assert exc_mix.value.code == ErrorCode.INVALID_ARGUMENT

    # Explicit empty list or unknown space raises SPACE_UNBOUND.
    with pytest.raises(MemDockError) as exc_empty:
        build_hub_capabilities(cfg, [])
    assert exc_empty.value.code == ErrorCode.SPACE_UNBOUND

    with pytest.raises(MemDockError) as exc_unknown:
        build_hub_capabilities(cfg, ["work", "unknown"])
    assert exc_unknown.value.code == ErrorCode.SPACE_UNBOUND


def test_build_curation_capabilities(tmp_path: Path) -> None:
    home = tmp_path / "memory_home"
    ws1 = tmp_path / "ws1"
    ws2 = tmp_path / "ws2"
    ws1.mkdir()
    ws2.mkdir()
    cfg = HubConfig(
        memory_home=canonical_path(home),
        read_only=False,
        profile=ProfileConfig(read_only=False),
        bindings=(
            SpaceBinding(workspace=canonical_path(ws1), space_id="work"),
            SpaceBinding(workspace=canonical_path(ws2), space_id="family"),
        ),
    )

    caps = build_curation_capabilities(cfg, ["family", "work", "family"])
    assert caps == SessionCapabilities(
        mode="profile_curation",
        allowed_spaces=("family", "work"),
        writable_spaces=(),
        people_access="none",
        digest_access="none",
        profile_access="curate",
    )

    with pytest.raises(MemDockError) as exc_empty:
        build_curation_capabilities(cfg, [])
    assert exc_empty.value.code == ErrorCode.SPACE_UNBOUND

    with pytest.raises(MemDockError) as exc_unknown:
        build_curation_capabilities(cfg, ["unknown"])
    assert exc_unknown.value.code == ErrorCode.SPACE_UNBOUND


@pytest.mark.parametrize(
    ("raw_id", "allowed"),
    [
        ("work/m_1234", ("work", "family")),
        ("family/m_abcd", ("work", "family")),
    ],
)
def test_parse_hub_card_id_valid(
    raw_id: str, allowed: tuple[str, ...]
) -> None:
    space_id, card_id = parse_hub_card_id(raw_id, allowed)
    assert f"{space_id}/{card_id}" == raw_id
    assert space_id in allowed


@pytest.mark.parametrize(
    "bad_id",
    [
        None,
        123,
        "",
        "m_1234",
        "secret/m_1234",
        "work/",
        "/m_1234",
        "work/a/b",
        "work /m_1234",
        " work/m_1234",
        "work/m_1234 ",
        "work/m 1234",
        "work/\tm_1234",
        "work/\nm_1234",
    ],
)
def test_parse_hub_card_id_invalid_returns_opaque_not_found(bad_id: object) -> None:
    with pytest.raises(MemDockError) as exc_info:
        parse_hub_card_id(bad_id, ("work", "family"))  # type: ignore[arg-type]
    assert exc_info.value.code == ErrorCode.NOT_FOUND
    assert exc_info.value.message == "Resource not found."
