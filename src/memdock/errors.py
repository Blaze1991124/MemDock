"""Canonical error codes and exception type for MemDock."""

from __future__ import annotations

from enum import Enum
from typing import Any


class ErrorCode(str, Enum):
    """Canonical error codes shared across all MemDock modules and MCP responses."""

    SPACE_UNBOUND = "SPACE_UNBOUND"
    NOT_FOUND = "NOT_FOUND"
    READ_ONLY = "READ_ONLY"
    APPROVAL_UNVERIFIED = "APPROVAL_UNVERIFIED"
    VERSION_CONFLICT = "VERSION_CONFLICT"
    REPLACE_NOT_UNIQUE = "REPLACE_NOT_UNIQUE"
    DUPLICATE_ID = "DUPLICATE_ID"
    GUARD_FAILED = "GUARD_FAILED"
    SECRET_DETECTED = "SECRET_DETECTED"
    FROZEN = "FROZEN"
    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    LOCK_TIMEOUT = "LOCK_TIMEOUT"


class MemDockError(Exception):
    """Structured error carrying a canonical code and safe user-facing message."""

    def __init__(self, code: ErrorCode | str, message: str) -> None:
        self.code: str = code.value if isinstance(code, ErrorCode) else str(code)
        self.message: str = message
        super().__init__(f"{self.code}: {self.message}")

    def to_dict(self) -> dict[str, Any]:
        """Serialize into the canonical MCP error payload."""
        return {"error": {"code": self.code, "message": self.message}}
