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

DEFAULT_MEMORY_HOME: Path = Path.home() / ".memdock"
VALID_STORAGE_MODES: frozenset[str] = frozenset({"external", "in_repo"})
VALID_CLIENTS: frozenset[str] = frozenset(
    {"antigravity", "codex", "claude-desktop", "claude-code", "cursor", "generic"}
)
VALID_PEOPLE_ACCESS: frozenset[str] = frozenset({"none", "read_only", "read_write"})
RESERVED_NEW_SPACE_IDS: frozenset[str] = frozenset(
    {"private", "people", "digest", "profile"}
)


def resolve_memory_home(cli_value: Path | str | None = None) -> Path:
    """Resolve memory_home by priority: CLI arg > MEMDOCK_HOME > MEMORY_HOME > ~/.memdock."""
    if cli_value is not None:
        if isinstance(cli_value, Path):
            return cli_value
        stripped = cli_value.strip()
        if stripped:
            return Path(stripped)
    for env_var in ("MEMDOCK_HOME", "MEMORY_HOME"):
        raw = os.environ.get(env_var)
        if raw is not None and raw.strip():
            return Path(raw.strip())
    return DEFAULT_MEMORY_HOME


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
) -> tuple[
    bool,
    tuple[str, ...],
    tuple[str, ...] | None,
    int,
    str,
    str | None,
    str,
]:
    # Explicitly exclude per-workspace client/hub/people_access fields so shared external spaces stay compatible.
    return (
        binding.read_only,
        binding.allowed_extra_fields,
        binding.guard_command,
        binding.guard_timeout_seconds,
        binding.storage_mode,
        binding.memory_subdir,
        binding.preset,
    )


def _paths_overlap(key_a: str, key_b: str) -> bool:
    """Return True if two canonical keys are equal or one is an ancestor of the other."""
    try:
        common = os.path.commonpath([key_a, key_b])
    except ValueError:
        return False
    return common == key_a or common == key_b


def _resolve_binding_space_root(home: Path, binding: SpaceBinding) -> Path:
    """Resolve and validate the canonical space_root for a binding."""
    if binding.storage_mode == "external":
        return canonical_path(home / "spaces" / binding.space_id)

    subdir = binding.memory_subdir or ".memdock"
    space_root = canonical_path(binding.workspace / subdir)
    ws_key = canonical_key(binding.workspace)
    sr_key = canonical_key(space_root)
    if sr_key == ws_key:
        raise MemDockError(
            ErrorCode.SPACE_UNBOUND,
            "in_repo space_root must not equal workspace root.",
        )
    try:
        common = os.path.commonpath([ws_key, sr_key])
    except ValueError as exc:
        raise MemDockError(
            ErrorCode.SPACE_UNBOUND,
            "in_repo space_root escapes workspace root.",
        ) from exc
    if common != ws_key:
        raise MemDockError(
            ErrorCode.SPACE_UNBOUND,
            "in_repo space_root must stay strictly inside workspace root.",
        )
    try:
        rel_parts = Path(sr_key).relative_to(Path(ws_key)).parts
    except ValueError as exc:
        raise MemDockError(
            ErrorCode.SPACE_UNBOUND,
            "in_repo space_root must stay strictly inside workspace root.",
        ) from exc
    if any(part.lower() == ".git" for part in rel_parts):
        raise MemDockError(
            ErrorCode.SPACE_UNBOUND,
            "in_repo space_root must not reside inside .git.",
        )
    return space_root


@dataclass(frozen=True)
class SpaceBinding:
    """Immutable binding from a canonical workspace path to a space."""

    workspace: Path
    space_id: str
    read_only: bool = True
    allowed_extra_fields: tuple[str, ...] = ()
    guard_command: tuple[str, ...] | None = None
    guard_timeout_seconds: int = 10
    storage_mode: str = "external"
    memory_subdir: str | None = None
    preset: str = "general"
    client: str = "antigravity"
    clients: tuple[str, ...] = ()
    people_access: str = "none"
    hub_clients: tuple[str, ...] = ()
    hub_allowed_spaces: tuple[str, ...] | None = None
    hub_exclude_spaces: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.clients:
            object.__setattr__(self, "clients", (self.client,))


@dataclass(frozen=True)
class ProfileConfig:
    """Configuration for the top-level user profile."""

    read_only: bool = True


@dataclass(frozen=True)
class PeopleConfig:
    """Configuration for the external people relationship store."""

    read_only: bool = True
    allowed_extra_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class DigestConfig:
    """Configuration for the external global digest store."""

    read_only: bool = True


@dataclass(frozen=True)
class HubConfig:
    """Loaded Memory Hub configuration."""

    memory_home: Path
    read_only: bool
    profile: ProfileConfig
    bindings: tuple[SpaceBinding, ...]
    people: PeopleConfig = PeopleConfig()
    digest: DigestConfig = DigestConfig()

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

    def is_people_writable(self) -> bool:
        """Double-gate check: global and people store must both disable read_only."""
        return (not self.read_only) and (not self.people.read_only)

    def is_digest_writable(self) -> bool:
        """Double-gate check: global and digest store must both disable read_only."""
        return (not self.read_only) and (not self.digest.read_only)

    def list_space_ids(self) -> list[str]:
        """Return unique configured space_ids in declaration order."""
        return list(dict.fromkeys(binding.space_id for binding in self.bindings))

    def resolve_space_root(self, space_id: str) -> Path:
        """Resolve the canonical root directory for a configured space_id."""
        binding = self.get_space_binding(space_id)
        return _resolve_binding_space_root(self.memory_home, binding)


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


def _parse_memory_subdir(raw_value: Any) -> str:
    if not isinstance(raw_value, str) or not raw_value.strip() or "\x00" in raw_value:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Configuration field 'bindings.memory_subdir' must be a non-empty relative path.",
        )
    text = raw_value.strip()
    if text.startswith(("/", "\\")):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Configuration field 'bindings.memory_subdir' must be a relative path.",
        )
    path_obj = Path(text)
    if path_obj.is_absolute() or path_obj.drive:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Configuration field 'bindings.memory_subdir' must be a relative path.",
        )
    norm = text.replace("\\", "/")
    parts = norm.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Configuration field 'bindings.memory_subdir' contains invalid path segments.",
        )
    if any(part.lower() == ".git" for part in parts):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Configuration field 'bindings.memory_subdir' must not target .git.",
        )
    return "/".join(parts)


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

    raw_storage_mode = raw.get("storage_mode", "external")
    if not isinstance(raw_storage_mode, str) or raw_storage_mode not in VALID_STORAGE_MODES:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Configuration field 'bindings.storage_mode' must be 'external' or 'in_repo'.",
        )
    storage_mode = raw_storage_mode

    memory_subdir: str | None = None
    if storage_mode == "external":
        if "memory_subdir" in raw and raw["memory_subdir"] is not None:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "Configuration field 'bindings.memory_subdir' is only allowed when storage_mode is 'in_repo'.",
            )
    else:
        raw_subdir = raw.get("memory_subdir")
        memory_subdir = ".memdock" if raw_subdir is None else _parse_memory_subdir(raw_subdir)

    raw_preset = raw.get("preset", "general")
    if not isinstance(raw_preset, str) or not raw_preset.strip():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Configuration field 'bindings.preset' must be a non-empty string.",
        )
    preset = raw_preset.strip()

    raw_clients = raw.get("clients")
    if raw_clients is not None:
        parsed_clients = _parse_string_tuple(
            raw_clients, "bindings.clients", allow_empty=False
        )
        deduped_clients: list[str] = []
        for item in parsed_clients:
            if item not in VALID_CLIENTS:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Configuration field 'bindings.clients' entries must be one of: {', '.join(sorted(VALID_CLIENTS))}.",
                )
            if item not in deduped_clients:
                deduped_clients.append(item)
        raw_client = raw.get("client")
        if raw_client is None:
            client = deduped_clients[0]
        else:
            if not isinstance(raw_client, str) or raw_client not in VALID_CLIENTS:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Configuration field 'bindings.client' must be one of: {', '.join(sorted(VALID_CLIENTS))}.",
                )
            if raw_client not in deduped_clients:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Configuration field 'bindings.client' must be included in 'bindings.clients'.",
                )
            client = raw_client
        clients = tuple(deduped_clients)
    else:
        raw_client = raw.get("client", "antigravity")
        if not isinstance(raw_client, str) or raw_client not in VALID_CLIENTS:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Configuration field 'bindings.client' must be one of: {', '.join(sorted(VALID_CLIENTS))}.",
            )
        client = raw_client
        clients = (client,)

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

    raw_people_access = raw.get("people_access", "none")
    if (
        not isinstance(raw_people_access, str)
        or raw_people_access not in VALID_PEOPLE_ACCESS
    ):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Configuration field 'bindings.people_access' must be one of: {', '.join(sorted(VALID_PEOPLE_ACCESS))}.",
        )
    people_access = raw_people_access

    hub_clients: tuple[str, ...] = ()
    if "hub_clients" in raw:
        parsed_hub_clients = _parse_string_tuple(
            raw["hub_clients"], "bindings.hub_clients", allow_empty=True
        )
        deduped_hub_clients: list[str] = []
        for item in parsed_hub_clients:
            if item not in VALID_CLIENTS:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Configuration field 'bindings.hub_clients' entries must be one of: {', '.join(sorted(VALID_CLIENTS))}.",
                )
            if item not in deduped_hub_clients:
                deduped_hub_clients.append(item)
        hub_clients = tuple(deduped_hub_clients)

    hub_allowed_spaces: tuple[str, ...] | None = None
    if "hub_allowed_spaces" in raw:
        parsed_allowed = _parse_string_tuple(
            raw["hub_allowed_spaces"],
            "bindings.hub_allowed_spaces",
            allow_empty=False,
        )
        deduped_allowed: list[str] = []
        for item in parsed_allowed:
            if item != "*" and not _SPACE_ID_RE.fullmatch(item):
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Configuration field 'bindings.hub_allowed_spaces' entries must be '*' or valid space_id.",
                )
            if item not in deduped_allowed:
                deduped_allowed.append(item)
        if "*" in deduped_allowed and len(deduped_allowed) > 1:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "Configuration field 'bindings.hub_allowed_spaces' cannot combine '*' with explicit space_ids.",
            )
        hub_allowed_spaces = tuple(deduped_allowed)

    hub_exclude_spaces: tuple[str, ...] = ()
    if "hub_exclude_spaces" in raw:
        parsed_exclude = _parse_string_tuple(
            raw["hub_exclude_spaces"],
            "bindings.hub_exclude_spaces",
            allow_empty=True,
        )
        hub_exclude_spaces = tuple(dict.fromkeys(parsed_exclude))

    return SpaceBinding(
        workspace=canonical_path(Path(raw_workspace)),
        space_id=space_id,
        read_only=read_only,
        allowed_extra_fields=extra_fields,
        guard_command=guard_command,
        guard_timeout_seconds=guard_timeout_seconds,
        storage_mode=storage_mode,
        memory_subdir=memory_subdir,
        preset=preset,
        client=client,
        clients=clients,
        people_access=people_access,
        hub_clients=hub_clients,
        hub_allowed_spaces=hub_allowed_spaces,
        hub_exclude_spaces=hub_exclude_spaces,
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

    raw_people = data.get("people", {})
    if not isinstance(raw_people, dict):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Configuration section [people] must be a table.",
        )
    people_read_only = _require_bool(
        raw_people.get("read_only", True), "people.read_only"
    )
    people_extra_fields: tuple[str, ...] = ()
    if "allowed_extra_fields" in raw_people:
        people_extra_fields = _parse_string_tuple(
            raw_people["allowed_extra_fields"],
            "people.allowed_extra_fields",
            allow_empty=True,
        )

    raw_digest = data.get("digest", {})
    if not isinstance(raw_digest, dict):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Configuration section [digest] must be a table.",
        )
    digest_read_only = _require_bool(
        raw_digest.get("read_only", True), "digest.read_only"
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
        str,
        tuple[
            bool,
            tuple[str, ...],
            tuple[str, ...] | None,
            int,
            str,
            str | None,
            str,
        ],
    ] = {}
    space_root_keys: dict[str, str] = {}
    private_key = canonical_key(home / "private")
    user_key = canonical_key(home / "user")
    people_key = canonical_key(home / "people")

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
            if binding.storage_mode == "in_repo":
                raise MemDockError(
                    ErrorCode.SPACE_UNBOUND,
                    "in_repo space_id cannot be shared across multiple workspaces.",
                )
            if space_settings[binding.space_id] != signature:
                raise MemDockError(
                    ErrorCode.SPACE_UNBOUND,
                    "Conflicting settings for shared space binding.",
                )
        else:
            space_settings[binding.space_id] = signature

        space_root = _resolve_binding_space_root(home, binding)
        sr_key = canonical_key(space_root)
        if binding.storage_mode == "in_repo":
            if (
                _paths_overlap(sr_key, private_key)
                or _paths_overlap(sr_key, user_key)
                or _paths_overlap(sr_key, people_key)
            ):
                raise MemDockError(
                    ErrorCode.SPACE_UNBOUND,
                    "in_repo space_root cannot overlap memory_home private, user, or people directories.",
                )

        if binding.space_id not in space_root_keys:
            for other_key in space_root_keys.values():
                if _paths_overlap(sr_key, other_key):
                    raise MemDockError(
                        ErrorCode.SPACE_UNBOUND,
                        "Distinct spaces must not have equal or nested space_root directories.",
                    )
            space_root_keys[binding.space_id] = sr_key

        bindings.append(binding)

    return HubConfig(
        memory_home=home,
        read_only=global_read_only,
        profile=ProfileConfig(read_only=profile_read_only),
        bindings=tuple(bindings),
        people=PeopleConfig(
            read_only=people_read_only,
            allowed_extra_fields=people_extra_fields,
        ),
        digest=DigestConfig(read_only=digest_read_only),
    )
