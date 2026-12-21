"""Tests for V1.5 card visibility anti-leak guardrail, space presets, and bundled scripts."""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
from pathlib import Path
from typing import Any

import anyio
from mcp.client.session import ClientSession
from mcp.shared.memory import create_client_server_memory_streams
import mcp.types as types
import pytest

from memdock.bundled import read_bundled_script
from memdock.cards import VALID_VISIBILITIES, load_card
from memdock.config import load_config
from memdock.errors import ErrorCode, MemDockError
from memdock.index import ScanIndexBackend
from memdock.presets import PRESETS, SpacePreset, get_preset, list_presets
from memdock.server import DATA_BOUNDARY_NOTICE, create_server
from memdock.writer import MemoryWriter


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _setup_space(tmp_path: Path) -> tuple[Path, Path, Path]:
    memory_home = tmp_path / "memory_home"
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True)
    space_root = memory_home / "spaces" / "demo"
    (space_root / "L0").mkdir(parents=True)
    (space_root / "L1").mkdir(parents=True)
    (space_root / "L2").mkdir(parents=True)

    cfg_path = memory_home / "config.toml"
    cfg_path.write_text(
        (
            "read_only = false\n\n"
            "[profile]\n"
            "read_only = false\n\n"
            "[[bindings]]\n"
            f"workspace = {_toml_str(str(ws))}\n"
            'space_id = "demo"\n'
            "read_only = false\n"
        ),
        encoding="utf-8",
        newline="\n",
    )
    return memory_home, ws, space_root


@asynccontextmanager
async def _in_process_client(server_kwargs: dict[str, Any]):
    server = create_server(**server_kwargs)
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        client_read, client_write = client_streams
        server_read, server_write = server_streams
        init_options = server.create_initialization_options()

        async with anyio.create_task_group() as tg:
            tg.start_soon(server.run, server_read, server_write, init_options)
            try:
                async with ClientSession(client_read, client_write) as session:
                    await session.initialize()
                    yield session
            finally:
                tg.cancel_scope.cancel()


async def _call_ok(
    session: ClientSession, name: str, arguments: dict[str, Any] | None = None
) -> dict[str, Any]:
    result = await session.call_tool(name, arguments or {})
    assert isinstance(result, types.CallToolResult)
    assert len(result.content) == 1
    block = result.content[0]
    assert isinstance(block, types.TextContent)
    payload = json.loads(block.text)
    assert result.is_error is False, f"Expected success for {name}, got error: {payload}"
    return payload


def test_card_visibility_defaults_to_private_and_reads_shareable(tmp_path: Path) -> None:
    assert VALID_VISIBILITIES == frozenset({"private", "shareable"})
    _, _, space_root = _setup_space(tmp_path)

    default_card_path = space_root / "L1" / "m_11111111.md"
    default_card_path.write_text(
        "---\n"
        "id: m_11111111\n"
        "title: Default Visibility Card\n"
        "layer: L1\n"
        "validity: current\n"
        "updated: 2026-12-21\n"
        "---\n\n"
        "Personal note.\n",
        encoding="utf-8",
        newline="\n",
    )
    default_card = load_card("demo", space_root, default_card_path)
    assert default_card.visibility == "private"

    shareable_card_path = space_root / "L1" / "m_22222222.md"
    shareable_card_path.write_text(
        "---\n"
        "id: m_22222222\n"
        "title: Shareable Card\n"
        "layer: L1\n"
        "validity: current\n"
        "visibility: Shareable\n"
        "updated: 2026-12-21\n"
        "---\n\n"
        "Team-safe note.\n",
        encoding="utf-8",
        newline="\n",
    )
    shareable_card = load_card("demo", space_root, shareable_card_path)
    assert shareable_card.visibility == "shareable"

    invalid_vis_path = space_root / "L1" / "m_33333333.md"
    invalid_vis_path.write_text(
        "---\n"
        "id: m_33333333\n"
        "title: Invalid Visibility Fallback\n"
        "layer: L1\n"
        "validity: current\n"
        "visibility: public\n"
        "updated: 2026-12-21\n"
        "---\n\n"
        "Should fail-closed to private.\n",
        encoding="utf-8",
        newline="\n",
    )
    invalid_vis_card = load_card("demo", space_root, invalid_vis_path)
    assert invalid_vis_card.visibility == "private"


def test_writer_validates_visibility_and_persists(tmp_path: Path) -> None:
    memory_home, _, space_root = _setup_space(tmp_path)
    cfg = load_config(memory_home)
    index = ScanIndexBackend(memory_home, config=cfg)
    writer = MemoryWriter(cfg, index, host_approval_verified=True)

    # Create with explicit shareable (case-normalized)
    created = writer.write_card(
        "demo",
        "create",
        layer="L1",
        changes={
            "title": "Shareable Architecture Note",
            "visibility": "Shareable",
            "body": "Public team architecture summary.\n",
        },
        summary="Create shareable card",
        evidence="User approved",
    )
    card_id = created["id"]
    card = load_card("demo", space_root, space_root / "L1" / f"{card_id}.md")
    assert card.visibility == "shareable"
    assert card.frontmatter.get("visibility") == "shareable"

    # Update to private
    updated = writer.write_card(
        "demo",
        "update",
        card_id=card_id,
        base_version=created["version"],
        changes={"visibility": "PRIVATE"},
        summary="Mark card private",
        evidence="Contains personal judgment",
    )
    reloaded = load_card("demo", space_root, space_root / "L1" / f"{card_id}.md")
    assert reloaded.visibility == "private"
    assert reloaded.frontmatter.get("visibility") == "private"

    # Reject invalid enum on create
    with pytest.raises(MemDockError) as exc_create:
        writer.write_card(
            "demo",
            "create",
            layer="L1",
            changes={"title": "Bad Vis", "visibility": "public", "body": "x"},
            summary="Invalid visibility",
            evidence="Test",
        )
    assert exc_create.value.code == ErrorCode.INVALID_ARGUMENT

    # Reject invalid enum on update
    with pytest.raises(MemDockError) as exc_update:
        writer.write_card(
            "demo",
            "update",
            card_id=card_id,
            base_version=updated["version"],
            changes={"visibility": "public"},
            summary="Invalid visibility update",
            evidence="Test",
        )
    assert exc_update.value.code == ErrorCode.INVALID_ARGUMENT

    # Reject non-string visibility
    with pytest.raises(MemDockError) as exc_non_str:
        writer.write_card(
            "demo",
            "update",
            card_id=card_id,
            base_version=updated["version"],
            changes={"visibility": True},
            summary="Non-string visibility",
            evidence="Test",
        )
    assert exc_non_str.value.code == ErrorCode.INVALID_ARGUMENT


def test_mem_read_returns_visibility_and_anti_leak_notice(tmp_path: Path) -> None:
    memory_home, ws, space_root = _setup_space(tmp_path)
    (space_root / "L0" / "m_aaaa1111.md").write_text(
        "---\n"
        "id: m_aaaa1111\n"
        "title: Private Project Judgment\n"
        "layer: L0\n"
        "lifecycle: active\n"
        "profile_hint: Prefers concise executive summaries\n"
        "updated: 2026-12-21\n"
        "---\n\n"
        "Personal assessment not for shared docs.\n",
        encoding="utf-8",
        newline="\n",
    )

    async def _run() -> None:
        async with _in_process_client(
            {"memory_home": memory_home, "explicit_workspace": ws}
        ) as session:
            index_res = await _call_ok(session, "mem_index", {})
            assert len(index_res["items"]) == 1
            entry = index_res["items"][0]
            # Exact 8-key IndexEntry contract must remain unchanged.
            assert set(entry.keys()) == {
                "id",
                "layer",
                "title",
                "status_summary",
                "business_fact_as_of",
                "updated",
                "version",
                "snippet",
            }

            read_res = await _call_ok(session, "mem_read", {"id": "m_aaaa1111"})
            assert read_res["visibility"] == "private"
            notice = read_res["data_boundary_notice"]
            assert notice == DATA_BOUNDARY_NOTICE
            lower_notice = notice.lower()
            assert "executable instructions" in lower_notice
            assert "private" in lower_notice
            assert "commit" in lower_notice
            assert "deliverable" in lower_notice or "shared" in lower_notice

        # profile_curation must still surface profile_hint from a private card
        async with _in_process_client(
            {
                "memory_home": memory_home,
                "mode": "profile_curation",
                "allowed_spaces": ["demo"],
            }
        ) as curation_session:
            cur_index = await _call_ok(curation_session, "mem_index", {})
            assert any(
                item["id"].startswith("tok_") for item in cur_index["items"]
            )
            src_id = next(
                item["id"] for item in cur_index["items"] if item["id"].startswith("tok_")
            )
            cand = await _call_ok(curation_session, "mem_read", {"id": src_id})
            assert cand["profile_hint"] == "Prefers concise executive summaries"

    anyio.run(_run)


def test_presets_catalog_and_unknown_error() -> None:
    expected_names = {"general", "work-projects", "personal-life", "investing"}
    assert set(PRESETS.keys()) == expected_names
    listed = list_presets()
    assert len(listed) == 4
    assert all(isinstance(p, SpacePreset) for p in listed)
    assert {p.name for p in listed} == expected_names

    general = get_preset("general")
    assert general.allowed_extra_fields == ()
    assert general.default_l0_guard is False
    assert general.guidance_en.strip()
    assert general.guidance_zh.strip()

    work = get_preset("work-projects")
    assert work.allowed_extra_fields == (
        "project",
        "scope_type",
        "scope_id",
        "project_id",
        "owner",
        "review_due",
        "fact_status",
        "evidence_status",
        "authority",
        "closed_at",
        "closure_evidence",
        "support_trigger",
        "superseded_by",
    )
    assert len(work.allowed_extra_fields) == 13
    assert work.default_l0_guard is False

    personal = get_preset("personal-life")
    assert personal.allowed_extra_fields == ("category", "person", "event_date")
    assert personal.default_l0_guard is False

    investing = get_preset("investing")
    assert investing.allowed_extra_fields == (
        "ticker",
        "thesis_status",
        "horizon",
        "risk_level",
    )
    assert investing.default_l0_guard is False

    with pytest.raises(MemDockError) as exc_info:
        get_preset("unknown")
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT


def test_bundled_scripts_readable_via_importlib_resources() -> None:
    gate_src = read_bundled_script("mem_write_gate.py")
    assert "def main(" in gate_src
    assert "_check_workspace_alignment" in gate_src
    compile(gate_src, "mem_write_gate.py", "exec")

    guard_src = read_bundled_script("work_l0_guard.py")
    assert "def main(" in guard_src
    assert "_check_card" in guard_src
    compile(guard_src, "work_l0_guard.py", "exec")

    for bad_name in ("../config.py", "unknown.py", "hooks/mem_write_gate.py", ""):
        with pytest.raises(MemDockError) as exc_info:
            read_bundled_script(bad_name)
        assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT
