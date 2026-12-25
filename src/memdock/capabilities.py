"""Immutable session capability model and mode-specific builders."""

from __future__ import annotations

from dataclasses import dataclass

from memdock.config import HubConfig, SpaceBinding, VALID_PEOPLE_ACCESS
from memdock.errors import ErrorCode, MemDockError

_VALID_MODES: frozenset[str] = frozenset({"normal", "hub", "profile_curation"})
_VALID_PROFILE_ACCESS: frozenset[str] = frozenset({"none", "read_only", "curate"})
_NOT_FOUND_MESSAGE = "Resource not found."


@dataclass(frozen=True)
class SessionCapabilities:
    """Immutable authorization boundaries for an MCP session."""

    mode: str
    allowed_spaces: tuple[str, ...]
    writable_spaces: tuple[str, ...]
    people_access: str
    digest_access: str
    profile_access: str

    def __post_init__(self) -> None:
        if self.mode not in _VALID_MODES:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid session mode: {self.mode!r}.",
            )
        if self.people_access not in VALID_PEOPLE_ACCESS:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid people_access: {self.people_access!r}.",
            )
        if self.digest_access not in VALID_PEOPLE_ACCESS:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid digest_access: {self.digest_access!r}.",
            )
        if self.profile_access not in _VALID_PROFILE_ACCESS:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid profile_access: {self.profile_access!r}.",
            )


def _validate_explicit_spaces(
    config: HubConfig, spaces: list[str] | tuple[str, ...]
) -> list[str]:
    if not spaces:
        raise MemDockError(
            ErrorCode.SPACE_UNBOUND,
            "At least one configured space is required.",
        )
    validated: list[str] = []
    for raw_space_id in spaces:
        if not isinstance(raw_space_id, str) or not raw_space_id.strip():
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "Allowed space ID must be a non-empty string.",
            )
        space_id = raw_space_id.strip()
        config.get_space_binding(space_id)
        if space_id not in validated:
            validated.append(space_id)
    return validated


def build_normal_capabilities(binding: SpaceBinding) -> SessionCapabilities:
    """Build SessionCapabilities for a 1:1 workspace-bound normal session."""
    return SessionCapabilities(
        mode="normal",
        allowed_spaces=(binding.space_id,),
        writable_spaces=(binding.space_id,),
        people_access=binding.people_access,
        digest_access="none",
        profile_access="read_only",
    )


def build_hub_capabilities(
    config: HubConfig,
    allowed_spaces_spec: list[str] | None,
    *,
    exclude_spaces: list[str] | None = None,
    hub_read_only: bool = False,
) -> SessionCapabilities:
    """Build SessionCapabilities for a cross-space hub session."""
    exclude_set: set[str] = set()
    if exclude_spaces:
        for raw_ex in exclude_spaces:
            if not isinstance(raw_ex, str) or not raw_ex.strip():
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Excluded space ID must be a non-empty string.",
                )
            exclude_set.add(raw_ex.strip())

    if allowed_spaces_spec is None:
        base_spaces = config.list_space_ids()
    else:
        if not isinstance(allowed_spaces_spec, list):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "allowed_spaces_spec must be a list of space IDs or None.",
            )
        if "*" in allowed_spaces_spec:
            if len(allowed_spaces_spec) != 1:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Wildcard '*' cannot be combined with other space IDs.",
                )
            base_spaces = config.list_space_ids()
        else:
            base_spaces = _validate_explicit_spaces(config, allowed_spaces_spec)

    allowed = tuple(sid for sid in base_spaces if sid not in exclude_set)
    global_access = "read_only" if hub_read_only else "read_write"
    return SessionCapabilities(
        mode="hub",
        allowed_spaces=allowed,
        writable_spaces=(),
        people_access=global_access,
        digest_access=global_access,
        profile_access="read_only",
    )


def build_curation_capabilities(
    config: HubConfig, allowed_spaces: list[str]
) -> SessionCapabilities:
    """Build SessionCapabilities for a profile_curation session."""
    validated = _validate_explicit_spaces(config, allowed_spaces)
    return SessionCapabilities(
        mode="profile_curation",
        allowed_spaces=tuple(validated),
        writable_spaces=(),
        people_access="none",
        digest_access="none",
        profile_access="curate",
    )


def parse_hub_card_id(
    raw_id: str, allowed_spaces: tuple[str, ...]
) -> tuple[str, str]:
    """Parse '<space_id>/<card_id>' strictly or raise opaque NOT_FOUND."""
    if not isinstance(raw_id, str) or raw_id.count("/") != 1:
        raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)
    space_id, card_id = raw_id.split("/", 1)
    if (
        not space_id
        or not card_id
        or any(ch.isspace() for ch in space_id)
        or any(ch.isspace() for ch in card_id)
        or space_id not in allowed_spaces
    ):
        raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)
    return space_id, card_id
