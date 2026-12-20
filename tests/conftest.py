"""Shared pytest fixtures for the 3-space isolated MemDock sandbox."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _format_frontmatter_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, list):
        items = ", ".join(_format_frontmatter_value(item) for item in value)
        return f"[{items}]"
    return str(value)


def write_config(
    memory_home: Path,
    bindings: list[dict[str, Any]],
    *,
    read_only: bool = True,
    profile_read_only: bool | None = True,
) -> Path:
    """Write `<memory_home>/config.toml` explicitly in UTF-8 without BOM."""
    lines: list[str] = [f"read_only = {'true' if read_only else 'false'}", ""]
    if profile_read_only is not None:
        lines.extend(
            [
                "[profile]",
                f"read_only = {'true' if profile_read_only else 'false'}",
                "",
            ]
        )
    for binding in bindings:
        lines.append("[[bindings]]")
        lines.append(f"workspace = {_toml_str(str(binding['workspace']))}")
        lines.append(f"space_id = {_toml_str(str(binding['space_id']))}")
        if "read_only" in binding:
            lines.append(
                f"read_only = {'true' if binding['read_only'] else 'false'}"
            )
        if "allowed_extra_fields" in binding:
            extras = ", ".join(
                _toml_str(str(field)) for field in binding["allowed_extra_fields"]
            )
            lines.append(f"allowed_extra_fields = [{extras}]")
        if "guard_command" in binding:
            parts = ", ".join(
                _toml_str(str(part)) for part in binding["guard_command"]
            )
            lines.append(f"guard_command = [{parts}]")
        if "guard_timeout_seconds" in binding:
            lines.append(
                f"guard_timeout_seconds = {int(binding['guard_timeout_seconds'])}"
            )
        lines.append("")

    config_path = memory_home / "config.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return config_path


def write_card(
    space_root: Path,
    rel_path: str,
    frontmatter: dict[str, Any] | None = None,
    body: str = "",
    *,
    raw_content: str | None = None,
    newline: str = "\n",
) -> Path:
    """Write a Markdown memory card in UTF-8 without BOM."""
    card_path = space_root / rel_path
    card_path.parent.mkdir(parents=True, exist_ok=True)

    if raw_content is not None:
        content = raw_content
    else:
        parts: list[str] = []
        if frontmatter is not None:
            parts.append("---")
            for key, value in frontmatter.items():
                parts.append(f"{key}: {_format_frontmatter_value(value)}")
            parts.append("---")
        if body:
            parts.append(body.rstrip("\r\n"))
        content = "\n".join(parts) + "\n"

    card_path.write_text(content, encoding="utf-8", newline=newline)
    return card_path


@dataclass
class SandboxEnv:
    """Isolated 3-space sandbox environment for MemDock tests."""

    root: Path
    memory_home: Path
    ws_work: Path
    ws_family: Path
    ws_investing: Path
    spaces: dict[str, Path]
    workspaces: dict[str, Path]
    user_dir: Path
    private_dir: Path
    config_path: Path

    def default_bindings(
        self,
        *,
        work_read_only: bool | None = None,
        family_read_only: bool | None = None,
        investing_read_only: bool | None = None,
    ) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        flags = {
            "work": work_read_only,
            "family": family_read_only,
            "investing": investing_read_only,
        }
        for space_id in ("work", "family", "investing"):
            entry: dict[str, Any] = {
                "workspace": self.workspaces[space_id],
                "space_id": space_id,
            }
            if flags[space_id] is not None:
                entry["read_only"] = flags[space_id]
            entries.append(entry)
        return entries

    def write_config(
        self,
        bindings: list[dict[str, Any]] | None = None,
        *,
        read_only: bool = True,
        profile_read_only: bool | None = True,
    ) -> Path:
        return write_config(
            self.memory_home,
            bindings if bindings is not None else self.default_bindings(),
            read_only=read_only,
            profile_read_only=profile_read_only,
        )

    def write_card(
        self,
        space_id: str,
        rel_path: str,
        frontmatter: dict[str, Any] | None = None,
        body: str = "",
        *,
        raw_content: str | None = None,
        newline: str = "\n",
    ) -> Path:
        return write_card(
            self.spaces[space_id],
            rel_path,
            frontmatter=frontmatter,
            body=body,
            raw_content=raw_content,
            newline=newline,
        )


@pytest.fixture
def sandbox_home(tmp_path: Path) -> SandboxEnv:
    """Create a 3-space isolated MemDock sandbox under pytest tmp_path."""
    memory_home = tmp_path / "memory_home"
    spaces: dict[str, Path] = {}
    workspaces: dict[str, Path] = {}

    for space_id in ("work", "family", "investing"):
        space_root = memory_home / "spaces" / space_id
        for layer in ("L0", "L1", "L2"):
            (space_root / layer).mkdir(parents=True, exist_ok=True)
        spaces[space_id] = space_root

        ws_dir = tmp_path / f"ws_{space_id}"
        ws_dir.mkdir(parents=True, exist_ok=True)
        workspaces[space_id] = ws_dir

    user_dir = memory_home / "user"
    user_dir.mkdir(parents=True, exist_ok=True)

    private_dir = memory_home / "private"
    for sub in ("locks", "backups", "trash"):
        (private_dir / sub).mkdir(parents=True, exist_ok=True)

    bindings = [
        {"workspace": workspaces[sid], "space_id": sid}
        for sid in ("work", "family", "investing")
    ]
    config_path = write_config(
        memory_home,
        bindings,
        read_only=True,
        profile_read_only=True,
    )

    return SandboxEnv(
        root=tmp_path,
        memory_home=memory_home,
        ws_work=workspaces["work"],
        ws_family=workspaces["family"],
        ws_investing=workspaces["investing"],
        spaces=spaces,
        workspaces=workspaces,
        user_dir=user_dir,
        private_dir=private_dir,
        config_path=config_path,
    )
