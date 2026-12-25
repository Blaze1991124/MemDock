"""Tests for V1.7 Task 5: Hub mode, workspace-path pinning, and people/digest MCP routing."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import json
from pathlib import Path
from typing import Any

import anyio
from mcp.client.session import ClientSession
from mcp.shared.memory import create_client_server_memory_streams
import mcp.types as types
import pytest

from memdock.cards import DATA_BOUNDARY_NOTICE as CARDS_DATA_BOUNDARY_NOTICE
from memdock.config import load_config
from memdock.digest import DigestStore
from memdock.errors import ErrorCode, MemDockError
from memdock.index import ScanIndexBackend, parse_space_prefix_filters
from memdock.people import PeopleStore
from memdock.profile import PROFILE_ID, ProfileStore
from memdock.security import SourceTokenRegistry
from memdock.server import (
    DATA_BOUNDARY_NOTICE as SERVER_DATA_BOUNDARY_NOTICE,
    build_parser,
    create_server,
    main as server_main,
)


_EIGHT_KEYS = {
    "id",
    "layer",
    "title",
    "status_summary",
    "business_fact_as_of",
    "updated",
    "version",
    "snippet",
}


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _write_v17_config(
    memory_home: Path,
    bindings: list[dict[str, Any]],
    *,
    read_only: bool = False,
    profile_read_only: bool = True,
    people_read_only: bool = False,
    digest_read_only: bool = False,
) -> Path:
    lines: list[str] = [
        f"read_only = {'true' if read_only else 'false'}",
        "",
        "[profile]",
        f"read_only = {'true' if profile_read_only else 'false'}",
        "",
        "[people]",
        f"read_only = {'true' if people_read_only else 'false'}",
        "",
        "[digest]",
        f"read_only = {'true' if digest_read_only else 'false'}",
        "",
    ]
    if not bindings:
        lines.append("bindings = []")
        lines.append("")
    else:
        for binding in bindings:
            lines.append("[[bindings]]")
            lines.append(f"workspace = {_toml_str(str(binding['workspace']))}")
            lines.append(f"space_id = {_toml_str(str(binding['space_id']))}")
            if "read_only" in binding:
                lines.append(
                    f"read_only = {'true' if binding['read_only'] else 'false'}"
                )
            if "people_access" in binding:
                lines.append(f"people_access = {_toml_str(str(binding['people_access']))}")
            lines.append("")
    cfg_path = memory_home / "config.toml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return cfg_path


def _write_card(
    memory_home: Path,
    space_id: str,
    rel_path: str,
    frontmatter: dict[str, Any],
    body: str,
) -> Path:
    card_path = memory_home / "spaces" / space_id / rel_path
    card_path.parent.mkdir(parents=True, exist_ok=True)
    fm_lines = ["---"]
    for key, val in frontmatter.items():
        if isinstance(val, list):
            rendered = "[" + ", ".join(str(v) for v in val) + "]"
        else:
            rendered = str(val)
        fm_lines.append(f"{key}: {rendered}")
    fm_lines.append("---")
    fm_lines.append(body.rstrip("\r\n"))
    card_path.write_text("\n".join(fm_lines) + "\n", encoding="utf-8", newline="\n")
    return card_path


def _decode_result(result: types.CallToolResult) -> dict[str, Any]:
    assert len(result.content) == 1
    block = result.content[0]
    assert isinstance(block, types.TextContent)
    payload = json.loads(block.text)
    assert isinstance(payload, dict)
    return payload


async def _call_ok(
    session: ClientSession, name: str, arguments: dict[str, Any] | None = None
) -> dict[str, Any]:
    result = await session.call_tool(name, arguments or {})
    payload = _decode_result(result)
    assert result.is_error is False, f"Expected success for {name}, got error: {payload}"
    return payload


async def _call_err(
    session: ClientSession,
    name: str,
    arguments: dict[str, Any] | None = None,
    expected_code: ErrorCode | None = None,
) -> dict[str, Any]:
    result = await session.call_tool(name, arguments or {})
    payload = _decode_result(result)
    assert result.is_error is True, f"Expected error for {name}, got success: {payload}"
    if expected_code is not None:
        assert payload["error"]["code"] == expected_code.value, (
            f"Expected {expected_code.value}, got {payload}"
        )
    return payload


@asynccontextmanager
async def _in_process_session(
    server_kwargs: dict[str, Any],
    *,
    roots: list[str] | None = None,
    roots_error: Exception | None = None,
) -> AsyncIterator[tuple[ClientSession, types.InitializeResult]]:
    server = create_server(**server_kwargs)

    list_roots_cb = None
    if roots is not None or roots_error is not None:

        async def _list_roots(_ctx: Any) -> types.ListRootsResult:
            if roots_error is not None:
                raise roots_error
            return types.ListRootsResult(
                roots=[types.Root(uri=uri) for uri in (roots or [])]
            )

        list_roots_cb = _list_roots

    async with create_client_server_memory_streams() as (
        (client_read, client_write),
        (server_read, server_write),
    ):
        async with anyio.create_task_group() as tg:
            tg.start_soon(
                server.run,
                server_read,
                server_write,
                server.create_initialization_options(),
                False,
            )
            async with ClientSession(
                client_read,
                client_write,
                list_roots_callback=list_roots_cb,
            ) as session:
                init_res = await session.initialize()
                yield session, init_res
            tg.cancel_scope.cancel()


# ---------------------------------------------------------------------------
# 1. Shared-space workspace-path pinning (anti-privilege-escalation)
# ---------------------------------------------------------------------------


def test_normal_mode_pins_workspace_path_preventing_shared_space_privilege_escalation(
    tmp_path: Path,
) -> None:
    home = tmp_path / "mem"
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_c = tmp_path / "ws_c"
    for d in (ws_a, ws_b, ws_c, home / "spaces" / "shared" / "L0", home / "spaces" / "other" / "L0"):
        d.mkdir(parents=True, exist_ok=True)

    # Workspace A (read_write) precedes Workspace B (none) on shared space_id="shared".
    _write_v17_config(
        home,
        [
            {"workspace": ws_a, "space_id": "shared", "read_only": False, "people_access": "read_write"},
            {"workspace": ws_b, "space_id": "shared", "read_only": False, "people_access": "none"},
            {"workspace": ws_c, "space_id": "other", "read_only": False, "people_access": "read_write"},
        ],
        read_only=False,
        people_read_only=False,
    )
    _write_card(
        home,
        "shared",
        "L0/m_shared1.md",
        {"id": "m_shared1", "title": "Shared Task", "layer": "L0", "lifecycle": "active", "updated": "2026-12-20"},
        "Shared work body.\n",
    )
    pstore = PeopleStore(load_config(home), host_approval_verified=True)
    created_p = pstore.write_person(
        "create",
        changes={"name": "Alice Zhang", "org": "Acme", "role": "CTO"},
        summary="add Alice",
        evidence="test",
    )
    pid = created_p["id"]

    async def _run() -> None:
        # Workspace B has people_access="none": BOTH 1st and 2nd calls must fail (no escalation to A!).
        async with _in_process_session(
            {
                "memory_home": home,
                "explicit_workspace": ws_b,
                "host_approval_verified": True,
            }
        ) as (session_b, _):
            # 1st call
            err1 = await _call_err(
                session_b, "mem_index", {"layer": "people"}, ErrorCode.INVALID_ARGUMENT
            )
            assert "people_access='none'" in err1["error"]["message"]
            # 2nd call (post-pinning reload!) must STILL fail, never escalate to ws_a
            err2 = await _call_err(
                session_b, "mem_index", {"layer": "people"}, ErrorCode.INVALID_ARGUMENT
            )
            assert "people_access='none'" in err2["error"]["message"]
            await _call_err(session_b, "mem_read", {"id": pid}, ErrorCode.NOT_FOUND)

        # Workspace A has people_access="read_write": both calls succeed.
        async with _in_process_session(
            {
                "memory_home": home,
                "explicit_workspace": ws_a,
                "host_approval_verified": True,
            }
        ) as (session_a, _):
            idx1 = await _call_ok(session_a, "mem_index", {"layer": "people"})
            assert idx1["read_only"] is False
            assert [item["id"] for item in idx1["items"]] == [pid]

            idx2 = await _call_ok(session_a, "mem_index", {"layer": "people"})
            assert [item["id"] for item in idx2["items"]] == [pid]

            # Mid-session rebind ws_a -> other while ws_c -> shared (read_write):
            # session_a stays pinned to "shared" (V1.3 compat) AND fails closed on people_access ("none").
            _write_v17_config(
                home,
                [
                    {"workspace": ws_a, "space_id": "other", "read_only": False, "people_access": "read_write"},
                    {"workspace": ws_c, "space_id": "shared", "read_only": False, "people_access": "read_write"},
                ],
                read_only=False,
                people_read_only=False,
            )
            idx_after = await _call_ok(session_a, "mem_index", {})
            assert idx_after["space_id"] == "shared"
            assert [item["id"] for item in idx_after["items"]] == ["m_shared1"]
            await _call_err(
                session_a, "mem_index", {"layer": "people"}, ErrorCode.INVALID_ARGUMENT
            )

    anyio.run(_run)


# ---------------------------------------------------------------------------
# 2. Normal mode people fallback, backlink isolation, and write gates
# ---------------------------------------------------------------------------


def test_normal_mode_people_fallback_and_write_gates(tmp_path: Path) -> None:
    home = tmp_path / "mem"
    ws_none = tmp_path / "ws_none"
    ws_ro = tmp_path / "ws_ro"
    ws_rw_space_ro = tmp_path / "ws_rw_space_ro"
    ws_rw = tmp_path / "ws_rw"
    ws_other = tmp_path / "ws_other"
    for d in (
        ws_none,
        ws_ro,
        ws_rw_space_ro,
        ws_rw,
        ws_other,
        home / "spaces" / "s_none" / "L1",
        home / "spaces" / "s_ro" / "L1",
        home / "spaces" / "s_rw_ro" / "L1",
        home / "spaces" / "s_rw" / "L1",
        home / "spaces" / "s_other" / "L1",
    ):
        d.mkdir(parents=True, exist_ok=True)

    _write_v17_config(
        home,
        [
            {"workspace": ws_none, "space_id": "s_none", "read_only": False, "people_access": "none"},
            {"workspace": ws_ro, "space_id": "s_ro", "read_only": False, "people_access": "read_only"},
            {"workspace": ws_rw_space_ro, "space_id": "s_rw_ro", "read_only": True, "people_access": "read_write"},
            {"workspace": ws_rw, "space_id": "s_rw", "read_only": False, "people_access": "read_write"},
            {"workspace": ws_other, "space_id": "s_other", "read_only": False, "people_access": "read_only"},
        ],
        read_only=False,
        people_read_only=False,
        digest_read_only=False,
    )

    pstore = PeopleStore(load_config(home), host_approval_verified=True)
    p_res = pstore.write_person(
        "create",
        changes={"name": "Bob Chen", "org": "Beta", "role": "VP"},
        summary="add Bob",
        evidence="test",
    )
    pid = p_res["id"]

    # Legacy card in s_none whose id happens to start with p_
    _write_card(
        home,
        "s_none",
        "L1/p_legacy01.md",
        {"id": "p_legacy01", "title": "Legacy Card", "layer": "L1", "validity": "current", "updated": "2026-12-01"},
        "Legacy business card content.\n",
    )
    # Cards referencing Bob in both s_ro and s_other (must remain strictly isolated in normal mode!)
    _write_card(
        home,
        "s_ro",
        "L1/m_ro1.md",
        {
            "id": "m_ro1",
            "title": "RO Space Decision",
            "layer": "L1",
            "validity": "current",
            "people": [pid, "p_deadbeef"],
            "updated": "2026-12-20",
        },
        f"Discussed architecture with [[{pid}]].\n",
    )
    _write_card(
        home,
        "s_other",
        "L1/m_secret_other.md",
        {
            "id": "m_secret_other",
            "title": "Confidential Other Space",
            "layer": "L1",
            "validity": "current",
            "people": [pid],
            "updated": "2026-12-21",
        },
        "Must never leak to s_ro.\n",
    )

    async def _run() -> None:
        # 2a. people_access="none": legacy p_* fallback, real pid -> NOT_FOUND, digest rejected
        async with _in_process_session(
            {"memory_home": home, "explicit_workspace": ws_none, "host_approval_verified": True}
        ) as (sess, _):
            legacy = await _call_ok(sess, "mem_read", {"id": "p_legacy01"})
            assert legacy["id"] == "p_legacy01"
            assert legacy["layer"] == "L1"
            assert "referenced_people" not in legacy

            await _call_err(sess, "mem_read", {"id": pid}, ErrorCode.NOT_FOUND)
            await _call_err(sess, "mem_index", {"layer": "people"}, ErrorCode.INVALID_ARGUMENT)
            await _call_err(sess, "mem_index", {"layer": "digest"}, ErrorCode.INVALID_ARGUMENT)
            await _call_err(
                sess,
                "mem_write",
                {
                    "action": "create",
                    "layer": "people",
                    "changes": {"name": "Blocked"},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.INVALID_ARGUMENT,
            )
            await _call_err(
                sess,
                "mem_write",
                {
                    "action": "create",
                    "layer": "digest",
                    "changes": {"title": "Blocked"},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.INVALID_ARGUMENT,
            )

        # 2b. people_access="read_only": single-space backlinks only, referenced_people filtered, writes -> READ_ONLY
        async with _in_process_session(
            {"memory_home": home, "explicit_workspace": ws_ro, "host_approval_verified": True}
        ) as (sess, _):
            p_idx = await _call_ok(sess, "mem_index", {"layer": "people"})
            assert p_idx["space_id"] == "s_ro"
            assert p_idx["read_only"] is True
            assert [it["id"] for it in p_idx["items"]] == [pid]
            assert set(p_idx["items"][0].keys()) == _EIGHT_KEYS

            p_read = await _call_ok(sess, "mem_read", {"id": pid})
            assert p_read["related_cards_total"] == 1
            assert [c["id"] for c in p_read["related_cards"]] == ["m_ro1"]
            assert "space_id" not in p_read["related_cards"][0]
            assert "Confidential Other Space" not in json.dumps(p_read)

            card_read = await _call_ok(sess, "mem_read", {"id": "m_ro1"})
            assert card_read["referenced_people"] == [pid]

            await _call_err(
                sess,
                "mem_write",
                {
                    "action": "create",
                    "layer": "people",
                    "changes": {"name": "Carol"},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.READ_ONLY,
            )
            await _call_err(
                sess,
                "mem_write",
                {
                    "action": "update",
                    "id": pid,
                    "base_version": p_read["version"],
                    "changes": {"role": "CEO"},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.READ_ONLY,
            )

        # 2c. binding.read_only=True + people_access="read_write" -> STILL READ_ONLY
        async with _in_process_session(
            {"memory_home": home, "explicit_workspace": ws_rw_space_ro, "host_approval_verified": True}
        ) as (sess, _):
            p_idx = await _call_ok(sess, "mem_index", {"layer": "people"})
            assert p_idx["read_only"] is True
            await _call_err(
                sess,
                "mem_write",
                {
                    "action": "create",
                    "layer": "people",
                    "changes": {"name": "BlockedBySpaceRO"},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.READ_ONLY,
            )

        # 2d. binding.read_only=False + people_access="read_write" -> can write people & link people on card
        async with _in_process_session(
            {"memory_home": home, "explicit_workspace": ws_rw, "host_approval_verified": True}
        ) as (sess, _):
            created_p2 = await _call_ok(
                sess,
                "mem_write",
                {
                    "action": "create",
                    "layer": "people",
                    "changes": {"name": "Dave Liu", "org": "Delta"},
                    "summary": "add Dave",
                    "evidence": "user confirmed",
                },
            )
            pid2 = created_p2["id"]
            assert pid2.startswith("p_")

            # Mismatched layer vs id prefix rejected
            await _call_err(
                sess,
                "mem_write",
                {
                    "action": "update",
                    "layer": "L1",
                    "id": pid2,
                    "base_version": created_p2["version"],
                    "changes": {"title": "Wrong"},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.INVALID_ARGUMENT,
            )

            created_card = await _call_ok(
                sess,
                "mem_write",
                {
                    "action": "create",
                    "layer": "L1",
                    "changes": {
                        "title": "Partnership Note",
                        "people": [pid2],
                        "body": "Met Dave on roadmap.\n",
                    },
                    "summary": "create note",
                    "evidence": "user confirmed",
                },
            )
            read_card = await _call_ok(sess, "mem_read", {"id": created_card["id"]})
            assert read_card["referenced_people"] == [pid2]

    anyio.run(_run)


# ---------------------------------------------------------------------------
# 3. Hub mode startup (no workspace / no roots), empty bindings, opening view
# ---------------------------------------------------------------------------


def test_hub_mode_starts_without_workspace_or_roots_and_opens_with_digest_and_profile(
    tmp_path: Path,
) -> None:
    home = tmp_path / "mem"
    ws_work = tmp_path / "ws_work"
    ws_life = tmp_path / "ws_life"
    for d in (
        ws_work,
        ws_life,
        home / "spaces" / "work" / "L0",
        home / "spaces" / "work" / "L1",
        home / "spaces" / "life" / "L0",
    ):
        d.mkdir(parents=True, exist_ok=True)

    _write_v17_config(
        home,
        [
            {"workspace": ws_work, "space_id": "work", "read_only": False},
            {"workspace": ws_life, "space_id": "life", "read_only": False},
        ],
        read_only=False,
        profile_read_only=False,
        people_read_only=False,
        digest_read_only=False,
    )
    _write_card(
        home,
        "work",
        "L0/m_w0.md",
        {"id": "m_w0", "title": "Work Focus", "layer": "L0", "lifecycle": "active", "updated": "2026-12-22"},
        "Ship V1.7.\n",
    )
    _write_card(
        home,
        "work",
        "L1/m_pref.md",
        {
            "id": "m_pref",
            "title": "Style",
            "layer": "L1",
            "validity": "current",
            "profile_hint": "Concise answers first",
            "updated": "2026-12-20",
        },
        "Prefers concise bullet summaries.\n",
    )
    _write_card(
        home,
        "life",
        "L0/m_l0.md",
        {"id": "m_l0", "title": "Life Focus", "layer": "L0", "lifecycle": "active", "updated": "2026-12-23"},
        "Plan winter trip.\n",
    )

    cfg = load_config(home)
    # Seed profile
    idx_backend = ScanIndexBackend(home, config=cfg)
    tokens = SourceTokenRegistry()
    pstore = ProfileStore(cfg, idx_backend, tokens, host_approval_verified=True)
    cands = pstore.list_curation_entries(["work"])
    cand = pstore.read_curation_candidate(["work"], cands.items[0].id)
    pstore.write_profile(
        ["work"],
        "create",
        changes={
            "add_items": [
                {
                    "text": "Concise answers first.",
                    "sources": [
                        {
                            "source_token": cand["source_token"],
                            "source_version": cand["source_version"],
                        }
                    ],
                }
            ]
        },
        summary="seed profile",
        evidence="test",
    )
    # Seed digest
    dstore = DigestStore(cfg, host_approval_verified=True)
    d_created = dstore.write_digest(
        "create",
        changes={
            "title": "Active Global Digest",
            "digest_kind": "active",
            "covered_spaces": ["work", "life"],
            "body": "Everything on track.\n",
        },
        summary="seed digest",
        evidence="test",
    )

    # Startup validation checks
    with pytest.raises(MemDockError) as exc_ws:
        create_server(home, mode="hub", explicit_workspace=ws_work)
    assert exc_ws.value.code == ErrorCode.INVALID_ARGUMENT.value

    with pytest.raises(MemDockError) as exc_ex:
        create_server(home, mode="normal", explicit_workspace=ws_work, exclude_spaces=["life"])
    assert exc_ex.value.code == ErrorCode.INVALID_ARGUMENT.value

    with pytest.raises(MemDockError) as exc_hro:
        create_server(home, mode="normal", explicit_workspace=ws_work, hub_read_only=True)
    assert exc_hro.value.code == ErrorCode.INVALID_ARGUMENT.value

    async def _run() -> None:
        # Must never invoke ListRootsRequest (roots_error would fail if called!)
        async with _in_process_session(
            {
                "memory_home": home,
                "mode": "hub",
                "host_approval_verified": True,
            },
            roots_error=AssertionError("hub mode must never call ListRootsRequest"),
        ) as (session, _):
            opened = await _call_ok(session, "mem_index", {})
            assert opened["mode"] == "hub"
            assert opened["allowed_spaces"] == ["work", "life"]
            assert opened["people_read_only"] is False
            assert opened["digest_read_only"] is False
            assert [it["id"] for it in opened["items"]] == ["life/m_l0", "work/m_w0"]
            for it in opened["items"]:
                assert set(it.keys()) == _EIGHT_KEYS
            assert opened["profile_entry"] is not None
            assert opened["profile_entry"]["id"] == PROFILE_ID
            assert set(opened["profile_entry"].keys()) == _EIGHT_KEYS
            assert opened["digest_entry"] is not None
            assert opened["digest_entry"]["id"] == d_created["id"]
            assert set(opened["digest_entry"].keys()) == _EIGHT_KEYS

            # Pagination offset > 0 omits profile_entry & digest_entry (None)
            page2 = await _call_ok(session, "mem_index", {"limit": 1, "cursor": "offset:1"})
            assert [it["id"] for it in page2["items"]] == ["work/m_w0"]
            assert page2["profile_entry"] is None
            assert page2["digest_entry"] is None

            # Profile read in hub mode
            prof_read = await _call_ok(session, "mem_read", {"id": PROFILE_ID})
            assert prof_read["id"] == PROFILE_ID
            assert prof_read["data_boundary_notice"] == CARDS_DATA_BOUNDARY_NOTICE

            # Wildcard "*" dynamically picks up a newly added space on reload
            ws_extra = tmp_path / "ws_extra"
            ws_extra.mkdir(parents=True, exist_ok=True)
            _write_v17_config(
                home,
                [
                    {"workspace": ws_work, "space_id": "work", "read_only": False},
                    {"workspace": ws_life, "space_id": "life", "read_only": False},
                    {"workspace": ws_extra, "space_id": "extra", "read_only": False},
                ],
                read_only=False,
                profile_read_only=False,
                people_read_only=False,
                digest_read_only=False,
            )
            reloaded = await _call_ok(session, "mem_index", {})
            assert reloaded["allowed_spaces"] == ["work", "life", "extra"]

        # Explicit allowed_spaces stays pinned to configured whitelist
        async with _in_process_session(
            {
                "memory_home": home,
                "mode": "hub",
                "allowed_spaces": ["work"],
            }
        ) as (pinned_hub, _):
            pinned_idx = await _call_ok(pinned_hub, "mem_index", {})
            assert pinned_idx["allowed_spaces"] == ["work"]
            assert [it["id"] for it in pinned_idx["items"]] == ["work/m_w0"]

        # Empty bindings = [] is valid in hub mode
        empty_home = tmp_path / "empty_mem"
        _write_v17_config(
            empty_home,
            [],
            read_only=False,
            people_read_only=False,
            digest_read_only=False,
        )
        async with _in_process_session(
            {
                "memory_home": empty_home,
                "mode": "hub",
                "host_approval_verified": True,
            },
            roots_error=AssertionError("hub mode must never call ListRootsRequest"),
        ) as (empty_sess, _):
            idx_empty = await _call_ok(empty_sess, "mem_index", {})
            assert idx_empty["mode"] == "hub"
            assert idx_empty["allowed_spaces"] == []
            assert idx_empty["items"] == []
            assert idx_empty["profile_entry"] is None
            assert idx_empty["digest_entry"] is None

            # Can still create people and digest when bindings == []
            p_empty = await _call_ok(
                empty_sess,
                "mem_write",
                {
                    "action": "create",
                    "layer": "people",
                    "changes": {"name": "Solo Contact"},
                    "summary": "add contact",
                    "evidence": "pure chat mode",
                },
            )
            assert p_empty["id"].startswith("p_")

    anyio.run(_run)


# ---------------------------------------------------------------------------
# 4. Hub composite ID read, space: filter, digest merge, and corrupt tolerance
# ---------------------------------------------------------------------------


def test_hub_mode_composite_id_read_space_filter_and_corrupt_tolerance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Unit test parse_space_prefix_filters
    assert parse_space_prefix_filters(None) == ([], "")
    assert parse_space_prefix_filters("space:work roadmap") == (["work"], "roadmap")
    assert parse_space_prefix_filters("SPACE:work space:life space:work tag:q4") == (
        ["work", "life"],
        "tag:q4",
    )
    assert parse_space_prefix_filters("space:work") == (["work"], "")

    home = tmp_path / "mem"
    ws_work = tmp_path / "ws_work"
    ws_life = tmp_path / "ws_life"
    ws_secret = tmp_path / "ws_secret"
    for d in (
        ws_work,
        ws_life,
        ws_secret,
        home / "spaces" / "work" / "L0",
        home / "spaces" / "work" / "L1",
        home / "spaces" / "life" / "L0",
        home / "spaces" / "secret" / "L0",
    ):
        d.mkdir(parents=True, exist_ok=True)

    _write_v17_config(
        home,
        [
            {"workspace": ws_work, "space_id": "work", "read_only": False},
            {"workspace": ws_life, "space_id": "life", "read_only": False},
            {"workspace": ws_secret, "space_id": "secret", "read_only": False},
        ],
        read_only=False,
        people_read_only=False,
        digest_read_only=False,
    )

    cfg = load_config(home)
    pstore = PeopleStore(cfg, host_approval_verified=True)
    p_alice = pstore.write_person(
        "create",
        changes={"name": "Alice Wu", "org": "WorkOrg"},
        summary="add Alice",
        evidence="test",
    )
    pid = p_alice["id"]

    dstore = DigestStore(cfg, host_approval_verified=True)
    d_roadmap = dstore.write_digest(
        "create",
        changes={
            "title": "Phoenix Roadmap Summary",
            "digest_kind": "active",
            "body": "Cross-space phoenix milestone alignment.\n",
        },
        summary="digest",
        evidence="test",
    )

    _write_card(
        home,
        "work",
        "L0/m_work1.md",
        {
            "id": "m_work1",
            "title": "Phoenix Launch",
            "layer": "L0",
            "lifecycle": "active",
            "people": [pid],
            "updated": "2026-12-22",
        },
        "Depends on [[m_work2]].\n<private>\nInternal note.\n</private>\n",
    )
    _write_card(
        home,
        "work",
        "L1/m_work2.md",
        {"id": "m_work2", "title": "Architecture Spec", "layer": "L1", "validity": "current", "updated": "2026-12-21"},
        "Core architecture facts.\n",
    )
    _write_card(
        home,
        "life",
        "L0/m_life1.md",
        {"id": "m_life1", "title": "Life Health Plan", "layer": "L0", "lifecycle": "active", "updated": "2026-12-20"},
        "Running schedule.\n",
    )
    # Corrupt UTF-8 file + duplicate ID in life space
    (home / "spaces" / "life" / "L0" / "corrupt.md").write_bytes(b"\xff\xfe\x00bad")
    _write_card(
        home,
        "life",
        "L1/dup1.md",
        {"id": "m_dup", "title": "Dup A", "layer": "L1", "validity": "current", "updated": "2026-12-19"},
        "First.\n",
    )
    _write_card(
        home,
        "life",
        "L1/dup2.md",
        {"id": "m_dup", "title": "Dup B", "layer": "L1", "validity": "current", "updated": "2026-12-19"},
        "Second.\n",
    )
    _write_card(
        home,
        "secret",
        "L0/m_sec1.md",
        {"id": "m_sec1", "title": "Phoenix Secret", "layer": "L0", "lifecycle": "active", "updated": "2026-12-25"},
        "Excluded space content.\n",
    )

    # Unit check scan_space_cards_tolerant
    backend = ScanIndexBackend(home, config=cfg)
    tolerant_life = backend.scan_space_cards_tolerant("life")
    assert {c.id for c in tolerant_life} == {"m_life1", "m_dup"}
    stderr_out = capsys.readouterr().err
    assert "[WARN]" in stderr_out

    async def _run() -> None:
        async with _in_process_session(
            {
                "memory_home": home,
                "mode": "hub",
                "exclude_spaces": ["secret"],
                "host_approval_verified": True,
            }
        ) as (session, _):
            # Opening index survives corrupt file & duplicate ID, excludes 'secret'
            opened = await _call_ok(session, "mem_index", {})
            assert opened["allowed_spaces"] == ["work", "life"]
            assert [it["id"] for it in opened["items"]] == ["work/m_work1", "life/m_life1"]

            # space:work with no remaining tokens returns ALL active layers (L0 + L1) in work
            sp_work = await _call_ok(session, "mem_index", {"query": "space:work"})
            assert {it["id"] for it in sp_work["items"]} == {"work/m_work1", "work/m_work2"}

            # Multi-space union
            sp_union = await _call_ok(session, "mem_index", {"query": "space:work space:life", "limit": 10})
            assert {"work/m_work1", "work/m_work2", "life/m_life1"}.issubset(
                {it["id"] for it in sp_union["items"]}
            )

            # Excluded / unknown space silently returns empty list
            sp_excluded = await _call_ok(session, "mem_index", {"query": "space:secret"})
            assert sp_excluded["items"] == []

            # space: cannot combine with people/digest/profile
            for global_layer in ("people", "digest", "profile"):
                await _call_err(
                    session,
                    "mem_index",
                    {"query": "space:work", "layer": global_layer},
                    ErrorCode.INVALID_ARGUMENT,
                )

            # Free-text query without space: merges business cards + matching digests (excluding 'secret')
            merged = await _call_ok(session, "mem_index", {"query": "Phoenix", "limit": 10})
            merged_ids = [it["id"] for it in merged["items"]]
            assert "work/m_work1" in merged_ids
            assert d_roadmap["id"] in merged_ids
            assert "secret/m_sec1" not in merged_ids
            for it in merged["items"]:
                assert set(it.keys()) == _EIGHT_KEYS

            # Composite ID mem_read returns prefixed id, space_id, prefixed same_space_refs, referenced_people
            read_w1 = await _call_ok(session, "mem_read", {"id": "work/m_work1"})
            assert read_w1["id"] == "work/m_work1"
            assert read_w1["space_id"] == "work"
            assert read_w1["same_space_refs"] == ["work/m_work2"]
            assert read_w1["referenced_people"] == [pid]
            assert read_w1["has_private_blocks"] is True
            assert read_w1["data_boundary_notice"] == CARDS_DATA_BOUNDARY_NOTICE

            # Person read in hub mode includes space_id & prefixed related_cards
            read_p = await _call_ok(session, "mem_read", {"id": pid})
            assert read_p["related_cards_total"] == 1
            assert read_p["related_cards"][0]["id"] == "work/m_work1"
            assert read_p["related_cards"][0]["space_id"] == "work"

            # Digest read in hub mode
            read_d = await _call_ok(session, "mem_read", {"id": d_roadmap["id"]})
            assert read_d["id"] == d_roadmap["id"]
            assert read_d["layer"] == "digest"

            # Reading healthy card in a space with a corrupt sibling file succeeds
            read_l1 = await _call_ok(session, "mem_read", {"id": "life/m_life1"})
            assert read_l1["id"] == "life/m_life1"
            assert read_l1["space_id"] == "life"

            # Dedicated layer queries in hub mode
            idx_p = await _call_ok(session, "mem_index", {"layer": "people"})
            assert [it["id"] for it in idx_p["items"]] == [pid]
            idx_d = await _call_ok(session, "mem_index", {"layer": "digest"})
            assert [it["id"] for it in idx_d["items"]] == [d_roadmap["id"]]
            idx_prof = await _call_ok(session, "mem_index", {"layer": "profile"})
            assert idx_prof["items"] == []

            # Excluded space, bare business ID, malformed ID -> identical opaque NOT_FOUND
            err_excl = await _call_err(session, "mem_read", {"id": "secret/m_sec1"}, ErrorCode.NOT_FOUND)
            err_bare = await _call_err(session, "mem_read", {"id": "m_work1"}, ErrorCode.NOT_FOUND)
            err_bad = await _call_err(session, "mem_read", {"id": "work/sub/m_work1"}, ErrorCode.NOT_FOUND)
            assert err_excl == err_bare == err_bad

    anyio.run(_run)


# ---------------------------------------------------------------------------
# 5. Hub write boundaries, parameter consistency, and --hub-read-only
# ---------------------------------------------------------------------------


def test_hub_mode_write_boundaries_and_hub_read_only_flag(tmp_path: Path) -> None:
    home = tmp_path / "mem"
    ws_work = tmp_path / "ws_work"
    ws_work.mkdir(parents=True)
    (home / "spaces" / "work" / "L1").mkdir(parents=True)

    _write_v17_config(
        home,
        [{"workspace": ws_work, "space_id": "work", "read_only": False}],
        read_only=False,
        profile_read_only=False,
        people_read_only=False,
        digest_read_only=False,
    )

    # --hub-read-only conflicts with host_approval_verified / --write-policy
    with pytest.raises(MemDockError) as exc_conflict:
        create_server(
            home,
            mode="hub",
            hub_read_only=True,
            host_approval_verified=True,
        )
    assert exc_conflict.value.code == ErrorCode.INVALID_ARGUMENT.value

    parser = build_parser()
    parsed_args = parser.parse_args(
        ["--mode", "hub", "--exclude-spaces", "life,secret", "--hub-read-only"]
    )
    assert parsed_args.mode == "hub"
    assert parsed_args.exclude_spaces == "life,secret"
    assert parsed_args.hub_read_only is True

    rc = server_main(
        [
            "--memory-home",
            str(home),
            "--mode",
            "hub",
            "--hub-read-only",
            "--write-policy",
            "ask_all",
        ]
    )
    assert rc == 1

    async def _run() -> None:
        # Writable hub session
        async with _in_process_session(
            {
                "memory_home": home,
                "mode": "hub",
                "host_approval_verified": True,
            }
        ) as (session, _):
            # Business space writes -> READ_ONLY
            for layer in ("L0", "L1", "L2"):
                await _call_err(
                    session,
                    "mem_write",
                    {
                        "action": "create",
                        "layer": layer,
                        "changes": {"title": "Nope"},
                        "summary": "s",
                        "evidence": "e",
                    },
                    ErrorCode.READ_ONLY,
                )
            await _call_err(
                session,
                "mem_write",
                {
                    "action": "update",
                    "id": "work/m_12345678",
                    "base_version": "v_000000000000",
                    "changes": {"title": "Nope"},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.READ_ONLY,
            )

            # Profile write -> INVALID_ARGUMENT
            await _call_err(
                session,
                "mem_write",
                {
                    "action": "create",
                    "layer": "profile",
                    "changes": {"add_items": []},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.INVALID_ARGUMENT,
            )

            # Create with non-empty id -> INVALID_ARGUMENT
            await _call_err(
                session,
                "mem_write",
                {
                    "action": "create",
                    "layer": "people",
                    "id": "p_12345678",
                    "changes": {"name": "Bad"},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.INVALID_ARGUMENT,
            )

            # Mismatched layer vs id prefix -> INVALID_ARGUMENT
            for bad_layer, bad_id in (
                ("people", "d_12345678"),
                ("people", "m_12345678"),
                ("digest", "p_12345678"),
                ("L1", "p_12345678"),
            ):
                await _call_err(
                    session,
                    "mem_write",
                    {
                        "action": "update",
                        "layer": bad_layer,
                        "id": bad_id,
                        "base_version": "v_000000000000",
                        "changes": {"body": "x"},
                        "summary": "s",
                        "evidence": "e",
                    },
                    ErrorCode.INVALID_ARGUMENT,
                )

            # Valid people create + update (layer omitted!)
            p_cr = await _call_ok(
                session,
                "mem_write",
                {
                    "action": "create",
                    "layer": "people",
                    "changes": {"name": "Eve Lin", "org": "Epsilon"},
                    "summary": "add Eve",
                    "evidence": "user confirmed",
                },
            )
            p_up = await _call_ok(
                session,
                "mem_write",
                {
                    "action": "update",
                    "id": p_cr["id"],
                    "base_version": p_cr["version"],
                    "changes": {"status": "verified", "identity_verified_as_of": "2026-12-25"},
                    "summary": "verify Eve",
                    "evidence": "confirmed",
                },
            )
            assert p_up["status"] == "updated"

            # Valid digest create + update (layer omitted!)
            d_cr = await _call_ok(
                session,
                "mem_write",
                {
                    "action": "create",
                    "layer": "digest",
                    "changes": {"title": "Global Active", "digest_kind": "active", "body": "Initial.\n"},
                    "summary": "create digest",
                    "evidence": "dream",
                },
            )
            d_up = await _call_ok(
                session,
                "mem_write",
                {
                    "action": "update",
                    "id": d_cr["id"],
                    "base_version": d_cr["version"],
                    "changes": {"body": "Updated.\n"},
                    "summary": "update digest",
                    "evidence": "dream",
                },
            )
            assert d_up["status"] == "updated"

        # --hub-read-only forces people_read_only=True, digest_read_only=True, and READ_ONLY on all writes
        async with _in_process_session(
            {
                "memory_home": home,
                "mode": "hub",
                "hub_read_only": True,
            }
        ) as (ro_sess, _):
            ro_idx = await _call_ok(ro_sess, "mem_index", {})
            assert ro_idx["people_read_only"] is True
            assert ro_idx["digest_read_only"] is True

            await _call_err(
                ro_sess,
                "mem_write",
                {
                    "action": "create",
                    "layer": "people",
                    "changes": {"name": "Blocked"},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.READ_ONLY,
            )
            await _call_err(
                ro_sess,
                "mem_write",
                {
                    "action": "create",
                    "layer": "digest",
                    "changes": {"title": "Blocked"},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.READ_ONLY,
            )

    anyio.run(_run)


# ---------------------------------------------------------------------------
# 6. Strictly 3 tools, mode-specific schema & hub instructions, shared notice
# ---------------------------------------------------------------------------


def test_tool_definitions_keep_exactly_3_tools_and_mode_specific_schema(
    tmp_path: Path,
) -> None:
    assert SERVER_DATA_BOUNDARY_NOTICE is CARDS_DATA_BOUNDARY_NOTICE

    home = tmp_path / "mem"
    ws_work = tmp_path / "ws_work"
    ws_work.mkdir(parents=True)
    (home / "spaces" / "work" / "L0").mkdir(parents=True)
    _write_v17_config(home, [{"workspace": ws_work, "space_id": "work", "read_only": False}])

    async def _run() -> None:
        # normal
        async with _in_process_session(
            {"memory_home": home, "explicit_workspace": ws_work, "mode": "normal"}
        ) as (sess, _):
            listed = await sess.list_tools()
            assert [t.name for t in listed.tools] == ["mem_index", "mem_read", "mem_write"]
            by_name = {t.name: t for t in listed.tools}
            assert by_name["mem_index"].input_schema["properties"]["layer"]["enum"] == [
                "L0", "L1", "L2", "profile", "people"
            ]
            assert by_name["mem_write"].input_schema["properties"]["layer"]["enum"] == [
                "L0", "L1", "L2", "profile", "people"
            ]
            assert "people" in by_name["mem_write"].input_schema["properties"]["changes"]["properties"]

        # profile_curation
        async with _in_process_session(
            {"memory_home": home, "mode": "profile_curation", "allowed_spaces": ["work"]}
        ) as (sess, _):
            listed = await sess.list_tools()
            assert [t.name for t in listed.tools] == ["mem_index", "mem_read", "mem_write"]
            by_name = {t.name: t for t in listed.tools}
            assert by_name["mem_index"].input_schema["properties"]["layer"]["enum"] == [
                "L0", "L1", "L2", "profile"
            ]
            assert by_name["mem_write"].input_schema["properties"]["layer"]["enum"] == [
                "L0", "L1", "L2", "profile"
            ]

        # hub
        async with _in_process_session(
            {"memory_home": home, "mode": "hub"}
        ) as (sess, init_res):
            listed = await sess.list_tools()
            assert [t.name for t in listed.tools] == ["mem_index", "mem_read", "mem_write"]
            by_name = {t.name: t for t in listed.tools}
            assert by_name["mem_index"].input_schema["properties"]["layer"]["enum"] == [
                "L0", "L1", "L2", "profile", "people", "digest"
            ]
            assert by_name["mem_write"].input_schema["properties"]["layer"]["enum"] == [
                "L0", "L1", "L2", "profile", "people", "digest"
            ]
            # Check annotations unchanged
            assert by_name["mem_index"].annotations.read_only_hint is True
            assert by_name["mem_read"].annotations.read_only_hint is True
            assert by_name["mem_write"].annotations.destructive_hint is True

            changes_props = by_name["mem_write"].input_schema["properties"]["changes"]["properties"]
            for field in (
                "name",
                "aliases",
                "disambiguation",
                "org",
                "role",
                "relationship",
                "status",
                "identity_verified_as_of",
                "last_contact_at",
                "title",
                "digest_kind",
                "period",
                "covered_spaces",
                "business_fact_as_of",
                "visibility",
                "tags",
                "body",
                "replace",
            ):
                assert field in changes_props, f"Missing hub changes schema field: {field}"

            assert init_res.instructions is not None
            instr = init_res.instructions
            assert "mem_index()" in instr
            assert "<space_id>/" in instr
            assert "read-only" in instr.lower()
            assert "active" in instr.lower()
            assert "<private>" in instr

    anyio.run(_run)


# ---------------------------------------------------------------------------
# 7. Regression: hub composite IDs with space_id starting with p_ / d_
# ---------------------------------------------------------------------------


def test_hub_composite_id_with_p_and_d_space_prefixes(tmp_path: Path) -> None:
    home = tmp_path / "mem"
    ws_p = tmp_path / "ws_p_work"
    ws_d = tmp_path / "ws_d_ops"
    for d in (
        ws_p,
        ws_d,
        home / "spaces" / "p_work" / "L1",
        home / "spaces" / "d_ops" / "L1",
    ):
        d.mkdir(parents=True, exist_ok=True)

    _write_v17_config(
        home,
        [
            {"workspace": ws_p, "space_id": "p_work", "read_only": False},
            {"workspace": ws_d, "space_id": "d_ops", "read_only": False},
        ],
        read_only=False,
        people_read_only=False,
        digest_read_only=False,
    )
    _write_card(
        home,
        "p_work",
        "L1/m_1a2b3c4d.md",
        {
            "id": "m_1a2b3c4d",
            "title": "P-Prefix Space Card",
            "layer": "L1",
            "validity": "current",
            "updated": "2026-12-25",
        },
        "Body inside p_work space.\n",
    )
    _write_card(
        home,
        "d_ops",
        "L1/m_5e6f7a8b.md",
        {
            "id": "m_5e6f7a8b",
            "title": "D-Prefix Space Card",
            "layer": "L1",
            "validity": "current",
            "updated": "2026-12-25",
        },
        "Body inside d_ops space.\n",
    )

    async def _run() -> None:
        async with _in_process_session(
            {
                "memory_home": home,
                "mode": "hub",
                "host_approval_verified": True,
            }
        ) as (session, _):
            # mem_read must route composite IDs with p_/d_ space prefixes to space cards
            read_p = await _call_ok(session, "mem_read", {"id": "p_work/m_1a2b3c4d"})
            assert read_p["id"] == "p_work/m_1a2b3c4d"
            assert read_p["space_id"] == "p_work"
            assert read_p["layer"] == "L1"
            assert "Body inside p_work space." in read_p["content"]

            read_d = await _call_ok(session, "mem_read", {"id": "d_ops/m_5e6f7a8b"})
            assert read_d["id"] == "d_ops/m_5e6f7a8b"
            assert read_d["space_id"] == "d_ops"
            assert read_d["layer"] == "L1"
            assert "Body inside d_ops space." in read_d["content"]

            # mem_write with layer="L1" (or layer omitted) on composite ID -> READ_ONLY
            for target_id, ver in (
                ("p_work/m_1a2b3c4d", read_p["version"]),
                ("d_ops/m_5e6f7a8b", read_d["version"]),
            ):
                await _call_err(
                    session,
                    "mem_write",
                    {
                        "action": "update",
                        "layer": "L1",
                        "id": target_id,
                        "base_version": ver,
                        "changes": {"title": "Blocked"},
                        "summary": "s",
                        "evidence": "e",
                    },
                    ErrorCode.READ_ONLY,
                )
                await _call_err(
                    session,
                    "mem_write",
                    {
                        "action": "update",
                        "id": target_id,
                        "base_version": ver,
                        "changes": {"title": "Blocked"},
                        "summary": "s",
                        "evidence": "e",
                    },
                    ErrorCode.READ_ONLY,
                )

            # mem_write with layer="people" / "digest" and composite ID -> INVALID_ARGUMENT
            await _call_err(
                session,
                "mem_write",
                {
                    "action": "update",
                    "layer": "people",
                    "id": "p_work/m_1a2b3c4d",
                    "base_version": read_p["version"],
                    "changes": {"name": "Wrong"},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.INVALID_ARGUMENT,
            )
            await _call_err(
                session,
                "mem_write",
                {
                    "action": "update",
                    "layer": "digest",
                    "id": "d_ops/m_5e6f7a8b",
                    "base_version": read_d["version"],
                    "changes": {"title": "Wrong"},
                    "summary": "s",
                    "evidence": "e",
                },
                ErrorCode.INVALID_ARGUMENT,
            )

    anyio.run(_run)
