"""Self-contained bundled hook and guard scripts distributed inside the memdock package."""

from __future__ import annotations

from importlib import resources

from memdock.errors import ErrorCode, MemDockError

_ALLOWED_BUNDLED_SCRIPTS: frozenset[str] = frozenset(
    {"mem_write_gate.py", "work_l0_guard.py"}
)


def read_bundled_script(filename: str) -> str:
    """Read a bundled standalone script via importlib.resources as UTF-8 text."""
    if not isinstance(filename, str) or filename not in _ALLOWED_BUNDLED_SCRIPTS:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Unknown bundled script '{filename}'. Expected one of: {', '.join(sorted(_ALLOWED_BUNDLED_SCRIPTS))}.",
        )
    return resources.files("memdock.bundled").joinpath(filename).read_text(encoding="utf-8")
