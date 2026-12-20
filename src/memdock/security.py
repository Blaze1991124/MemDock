"""Path containment guards, session binding resolution, and opaque source tokens."""

from __future__ import annotations

import os
from pathlib import Path
import secrets

from memdock.config import HubConfig, SpaceBinding, canonical_key
from memdock.errors import ErrorCode, MemDockError

_NOT_FOUND_MESSAGE = "Resource not found."


def _deny_not_found() -> MemDockError:
    return MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)


def _check_parts_safe(rel_parts: tuple[str, ...], *, allow_private: bool) -> None:
    for part in rel_parts:
        if part == "..":
            raise _deny_not_found()
        if part.startswith("."):
            raise _deny_not_found()
        if not allow_private and part.lower() == "private":
            raise _deny_not_found()


def assert_within_root(
    target: Path, allowed_root: Path, *, allow_private: bool = False
) -> Path:
    """Validate that target resolves strictly inside allowed_root without forbidden segments."""
    try:
        raw_target = target if target.is_absolute() else allowed_root / target

        root_parts = tuple(os.path.normcase(part) for part in allowed_root.parts)
        target_parts = tuple(os.path.normcase(part) for part in raw_target.parts)
        if target_parts[: len(root_parts)] == root_parts:
            _check_parts_safe(
                raw_target.parts[len(root_parts) :], allow_private=allow_private
            )

        resolved_root_str = os.path.realpath(str(allowed_root))
        resolved_target_str = os.path.realpath(str(raw_target))

        root_key = canonical_key(Path(resolved_root_str))
        target_key = canonical_key(Path(resolved_target_str))

        if os.path.commonpath([root_key, target_key]) != root_key:
            raise _deny_not_found()

        rel_resolved = Path(target_key).relative_to(Path(root_key))
        _check_parts_safe(rel_resolved.parts, allow_private=allow_private)
    except MemDockError:
        raise
    except (ValueError, OSError):
        raise _deny_not_found() from None

    return Path(resolved_target_str)


def resolve_session_binding(
    config: HubConfig,
    explicit_workspace: Path | None,
    mcp_roots: list[Path] | None,
) -> SpaceBinding:
    """Resolve the immutable session workspace binding from explicit arg or MCP roots."""
    if explicit_workspace is not None:
        return config.resolve_workspace(explicit_workspace)

    if not mcp_roots:
        raise MemDockError(
            ErrorCode.SPACE_UNBOUND,
            "No workspace root provided for session binding.",
        )
    if len(mcp_roots) != 1:
        raise MemDockError(
            ErrorCode.SPACE_UNBOUND,
            "Multiple workspace roots provided; cannot uniquely bind session.",
        )
    return config.resolve_workspace(mcp_roots[0])


class SourceTokenRegistry:
    """Session-scoped opaque registry mapping tok_<hex> <-> (space_id, card_id, version)."""

    def __init__(self) -> None:
        self._tokens: dict[str, tuple[str, str, str]] = {}
        self._reverse: dict[tuple[str, str, str], str] = {}

    def issue(self, space_id: str, card_id: str, version: str) -> str:
        """Issue (or reuse within session) an opaque token with zero source leakage."""
        if not space_id or not card_id or not version:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "Source token coordinates must be non-empty strings.",
            )
        record = (space_id, card_id, version)
        existing = self._reverse.get(record)
        if existing is not None:
            return existing

        token = f"tok_{secrets.token_hex(16)}"
        while token in self._tokens:
            token = f"tok_{secrets.token_hex(16)}"
        self._tokens[token] = record
        self._reverse[record] = token
        return token

    def resolve(self, token: str) -> tuple[str, str, str]:
        """Resolve an opaque token back to (space_id, card_id, version)."""
        if not isinstance(token, str) or token not in self._tokens:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "Unknown or invalid source token.",
            )
        return self._tokens[token]
