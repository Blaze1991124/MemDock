"""MemDock: local-first MCP personal memory hub and context overlay for AI agents."""

from importlib.metadata import PackageNotFoundError, version as _pkg_version

__all__ = ["__version__"]

try:
    __version__ = _pkg_version("memdock")
except PackageNotFoundError:
    __version__ = "0.3.2"
