"""Configuration loading, Windows path canonicalization, and binding rules."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import tomllib
from typing import Any

from memdock.errors import ErrorCode, MemDockError

_SPACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def canonical_path(path: Path) -> Path:
    """Resolve a path to its canonical realpath."""
    return Path(os.path.realpath(os.fspath(path)))


def canonical_key(path: Path) -> str:
    """Return a normalized comparison key stripping trailing separators except root."""
    resolved = os.path.normcase(os.path.realpath(str(path)))
    drive, tail = os.path.splitdrive(resolved)
    stripped = tail.rstrip("\\/")
    if not stripped and tail:
        return drive + os.sep
    return drive + stripped


def _space_settings_signature(
    binding: SpaceBinding,
) -> tuple[bool, tuple[str, ...], tuple[str, ...] | None, int]:
    return (
        binding.read_only,
        binding.allowed_extra_fields,
        binding.guard_command,
        binding.guard_timeout_seconds,
    )


@dataclass(frozen=True)
class SpaceBinding:
    """Immutable binding from a canonical workspace path to a space."""

    workspace: Path
    space_id: str
    read_only: bool = True
    allowed_extra_fields: tuple[str, ...] = ()
    guard_command: tuple[str, ...] | None = None
    guard_timeout_seconds: int = 10


@dataclass(frozen=True)
class ProfileConfig:
    """Configuration for the top-level user profile."""

    read_only: bool = True


@dataclass(frozen=True)
class HubConfig:
    """Loaded Memory Hub configuration."""

    memory_home: Path
    read_only: bool
    profile: ProfileConfig
    bindings: tuple[SpaceBinding, ...]

    def resolve_workspace(self, workspace_path: Path) -> SpaceBinding:
        """Match a workspace path exactly by canonical key or raise SPACE_UNBOUND."""
        target_key = canonical_key(workspace_path)
        matches = [
            binding
            for binding in self.bindings
            if canonical_key(binding.workspace) == target_key
        ]
        if len(matches) != 1:
            raise MemDockError(
                ErrorCode.SPACE_UNBOUND,
                "Workspace is not uniquely bound to a configured space.",
            )
        return matches[0]

    def get_space_binding(self, space_id: str) -> SpaceBinding:
        """Return consistent binding settings for a configured space_id."""
        matches = [binding for binding in self.bindings if binding.space_id == space_id]
        if not matches:
            raise MemDockError(
                ErrorCode.SPACE_UNBOUND,
                "Space is not bound in configuration.",
            )
        first = matches[0]
        expected = _space_settings_signature(first)
        for other in matches[1:]:
            if _space_settings_signature(other) != expected:
                raise MemDockError(
                    ErrorCode.SPACE_UNBOUND,
                    "Conflicting settings found for shared space binding.",
                )
        return first

    def is_space_writable(self, space_id: str) -> bool:
        """Double-gate check: global and target space must both disable read_only."""
        binding = self.get_space_binding(space_id)
        return (not self.read_only) and (not binding.read_only)

    def is_profile_writable(self) -> bool:
        """Double-gate check: global and profile must both disable read_only."""
        return (not self.read_only) and (not self.profile.read_only)


def _require_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Configuration field '{field_name}' must be a boolean.",
        )
    return value


def _validate_space_id(raw_space_id: Any) -> str:
    if not isinstance(raw_space_id, str) or not _SPACE_ID_RE.fullmatch(raw_space_id):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Invalid space_id in configuration.",
        )
    return raw_space_id


def _parse_string_tuple(
    raw_value: Any, field_name: str, *, allow_empty: bool
) -> tuple[str, ...]:
    if not isinstance(raw_value, list) or not all(
        isinstance(item, str) and item.strip() != "" for item in raw_value
    ):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Configuration field '{field_name}' must be a list of non-empty strings.",
        )
    if not allow_empty and not raw_value:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Configuration field '{field_name}' must not be empty.",
        )
    return tuple(raw_value)


def _parse_binding(raw: Any) -> SpaceBinding:
    if not isinstance(raw, dict):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Each entry in [[bindings]] must be a table.",
        )
    raw_workspace = raw.get("workspace")
    if not isinstance(raw_workspace, str) or not raw_workspace.strip():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Binding 'workspace' must be a non-empty string.",
        )
    space_id = _validate_space_id(raw.get("space_id"))
    read_only = _require_bool(raw.get("read_only", True), "bindings.read_only")

    extra_fields: tuple[str, ...] = ()
    if "allowed_extra_fields" in raw:
        extra_fields = _parse_string_tuple(
            raw["allowed_extra_fields"],
            "bindings.allowed_extra_fields",
            allow_empty=True,
        )

    guard_command: tuple[str, ...] | None = None
    if "guard_command" in raw:
        guard_command = _parse_string_tuple(
            raw["guard_command"],
            "bindings.guard_command",
            allow_empty=False,
        )

    guard_timeout_seconds = raw.get("guard_timeout_seconds", 10)
    if (
        isinstance(guard_timeout_seconds, bool)
        or not isinstance(guard_timeout_seconds, int)
        or guard_timeout_seconds <= 0
    ):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Configuration field 'bindings.guard_timeout_seconds' must be a positive integer.",
        )

    return SpaceBinding(
        workspace=canonical_path(Path(raw_workspace)),
        space_id=space_id,
        read_only=read_only,
        allowed_extra_fields=extra_fields,
        guard_command=guard_command,
        guard_timeout_seconds=guard_timeout_seconds,
    )


def load_config(memory_home: Path) -> HubConfig:
    """Load and validate `<memory_home>/config.toml`."""
    home = canonical_path(memory_home)
    config_path = home / "config.toml"
    if not config_path.is_file():
        raise MemDockError(
            ErrorCode.SPACE_UNBOUND,
            "Configuration file config.toml not found.",
        )

    try:
        raw_text = config_path.read_text(encoding="utf-8")
        data = tomllib.loads(raw_text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise MemDockError(
            ErrorCode.SPACE_UNBOUND,
            "Failed to read or parse config.toml.",
        ) from exc

    global_read_only = _require_bool(data.get("read_only", True), "read_only")

    raw_profile = data.get("profile", {})
    if not isinstance(raw_profile, dict):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Configuration section [profile] must be a table.",
        )
    profile_read_only = _require_bool(
        raw_profile.get("read_only", True), "profile.read_only"
    )

    raw_bindings = data.get("bindings", [])
    if not isinstance(raw_bindings, list):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Configuration field 'bindings' must be a list of tables.",
        )

    bindings: list[SpaceBinding] = []
    seen_workspaces: set[str] = set()
    space_settings: dict[
        str, tuple[bool, tuple[str, ...], tuple[str, ...] | None, int]
    ] = {}

    for entry in raw_bindings:
        binding = _parse_binding(entry)
        if binding.space_id.lower() == "private":
            raise MemDockError(
                ErrorCode.SPACE_UNBOUND,
                "Reserved space_id 'private' is not allowed.",
            )
        ws_key = canonical_key(binding.workspace)
        if ws_key in seen_workspaces:
            raise MemDockError(
                ErrorCode.SPACE_UNBOUND,
                "Duplicate workspace binding in configuration.",
            )
        seen_workspaces.add(ws_key)

        signature = _space_settings_signature(binding)
        if binding.space_id in space_settings:
            if space_settings[binding.space_id] != signature:
                raise MemDockError(
                    ErrorCode.SPACE_UNBOUND,
                    "Conflicting settings for shared space binding.",
                )
        else:
            space_settings[binding.space_id] = signature

        bindings.append(binding)

    return HubConfig(
        memory_home=home,
        read_only=global_read_only,
        profile=ProfileConfig(read_only=profile_read_only),
        bindings=tuple(bindings),
    )
