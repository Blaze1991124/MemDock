"""End-to-end MCP protocol tests for memdock.server (Stages 1-3 integration)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys
from typing import Any

import anyio
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.shared.memory import create_client_server_memory_streams
import mcp.types as types
import pytest

from conftest import SandboxEnv
from memdock.config import canonical_key
from memdock.errors import ErrorCode, MemDockError
from memdock.frontmatter import compute_version
from memdock.profile import PROFILE_ID
from memdock.server import DATA_BOUNDARY_NOTICE, create_server, parse_root_uri


def _decode_result(result: types.CallToolResult) -> dict[str, Any]:
    """Decode JSON TextContent payload from an MCP CallToolResult."""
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
    assert isinstance(result, types.CallToolResult)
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
    assert isinstance(result, types.CallToolResult)
    payload = _decode_result(result)
    assert result.is_error is True, f"Expected error for {name}, got success: {payload}"
    assert "error" in payload
    assert "code" in payload["error"]
    assert "message" in payload["error"]
    if expected_code is not None:
        assert payload["error"]["code"] == expected_code.value
    return payload


def _assert_no_paths_or_internals(
    payload: dict[str, Any],
    sandbox_home: SandboxEnv,
    *,
    forbidden_tokens: tuple[str, ...] = (),
) -> None:
    dumped = json.dumps(payload, ensure_ascii=False)
    for forbidden in (
        str(sandbox_home.memory_home),
        sandbox_home.memory_home.as_posix(),
        "private/backups",
        "private\\backups",
        "private/trash",
        "private\\trash",
        "private/locks",
        "private\\locks",
        "config.toml",
        *forbidden_tokens,
    ):
        assert forbidden not in dumped, f"Leaked {forbidden!r} in payload: {dumped}"


@asynccontextmanager
async def _in_process_client(
    server_kwargs: dict[str, Any],
    *,
    roots: list[str] | None = None,
    roots_error: Exception | None = None,
) -> AsyncIterator[ClientSession]:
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
                await session.initialize()
                yield session
            tg.cancel_scope.cancel()


@asynccontextmanager
async def _stdio_subproc_client(
    memory_home: Path,
    *,
    workspace: Path | None = None,
    mode: str = "normal",
    allowed_spaces: list[str] | None = None,
    host_approval_verified: bool = False,
    short_card_chars: int | None = None,
    full_budget_chars: int | None = None,
    roots: list[str] | None = None,
) -> AsyncIterator[ClientSession]:
    args: list[str] = [
        "--memory-home",
        str(memory_home),
        "--mode",
        mode,
    ]
    if workspace is not None:
        args.extend(["--workspace", str(workspace)])
    if allowed_spaces is not None:
        args.extend(["--allowed-spaces", ",".join(allowed_spaces)])
    if host_approval_verified:
        args.append("--host-approval-verified")
    if short_card_chars is not None:
        args.extend(["--short-card-chars", str(short_card_chars)])
    if full_budget_chars is not None:
        args.extend(["--full-budget-chars", str(full_budget_chars)])

    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    server_exe = Path(sys.executable).parent / (
        "memdock-server.exe" if os.name == "nt" else "memdock-server"
    )
    params = StdioServerParameters(
        command=str(server_exe),
        args=args,
        env=env,
    )

    list_roots_cb = None
    if roots is not None:

        async def _list_roots(_ctx: Any) -> types.ListRootsResult:
            return types.ListRootsResult(roots=[types.Root(uri=uri) for uri in roots])

        list_roots_cb = _list_roots

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(
            read_stream,
            write_stream,
            list_roots_callback=list_roots_cb,
        ) as session:
            await session.initialize()
            yield session


def test_parse_root_uri_handles_windows_and_encoding() -> None:
    if os.name == "nt":
        expected = Path(r"C:\Users\Alice Smith\My Project")
        win_path = parse_root_uri("file:///C:/Users/Alice%20Smith/My%20Project")
        assert win_path == expected
        assert win_path.is_absolute()
        assert canonical_key(win_path) == canonical_key(expected)

        encoded_drive_upper = parse_root_uri("file:///c%3A/Users/Alice%20Smith/My%20Project")
        assert encoded_drive_upper.is_absolute()
        assert canonical_key(encoded_drive_upper) == canonical_key(expected)

        encoded_drive_lower = parse_root_uri("file:///C%3a/Users/Alice%20Smith/My%20Project")
        assert encoded_drive_lower.is_absolute()
        assert canonical_key(encoded_drive_lower) == canonical_key(expected)
    else:
        expected = Path("/Users/Alice Smith/My Project")
        posix_path = parse_root_uri("file:///Users/Alice%20Smith/My%20Project")
        assert posix_path == expected
        assert posix_path.is_absolute()
        assert canonical_key(posix_path) == canonical_key(expected)

        localhost_path = parse_root_uri("file://localhost/Users/Alice%20Smith/My%20Project")
        assert localhost_path == expected

    with pytest.raises(MemDockError) as exc_info:
        parse_root_uri("https://example.com/project")
    assert exc_info.value.code == ErrorCode.SPACE_UNBOUND.value

    with pytest.raises(MemDockError) as exc_info:
        parse_root_uri("file://remote-host/share/proj")
    assert exc_info.value.code == ErrorCode.SPACE_UNBOUND.value


def test_tools_list_exposes_strictly_three_tools(sandbox_home: SandboxEnv) -> None:
    async def run() -> None:
        async with _in_process_client(
            {
                "memory_home": sandbox_home.memory_home,
                "explicit_workspace": sandbox_home.ws_work,
            }
        ) as session:
            listed = await session.list_tools()
            names = {tool.name for tool in listed.tools}
            assert names == {"mem_index", "mem_read", "mem_write"}

            forbidden_props = {
                "space_id",
                "path",
                "file_path",
                "workspace",
                "scope",
                "approved",
            }
            for tool in listed.tools:
                schema = tool.input_schema
                assert schema["type"] == "object"
                assert schema["additionalProperties"] is False
                props = set(schema.get("properties", {}).keys())
                assert props.isdisjoint(forbidden_props), (
                    f"Tool {tool.name} exposes forbidden properties: {props & forbidden_props}"
                )
                assert tool.description and len(tool.description) > 20

    anyio.run(run)


def test_forbidden_param_smuggling_rejected(sandbox_home: SandboxEnv) -> None:
    sandbox_home.write_config(
        sandbox_home.default_bindings(work_read_only=False),
        read_only=False,
        profile_read_only=False,
    )

    async def run() -> None:
        async with _in_process_client(
            {
                "memory_home": sandbox_home.memory_home,
                "explicit_workspace": sandbox_home.ws_work,
                "host_approval_verified": True,
            }
        ) as session:
            await _call_err(
                session,
                "mem_index",
                {"space_id": "family"},
                ErrorCode.INVALID_ARGUMENT,
            )
            await _call_err(
                session,
                "mem_index",
                {"scope": "all"},
                ErrorCode.INVALID_ARGUMENT,
            )
            await _call_err(
                session,
                "mem_read",
                {"id": "m_11111111", "path": "spaces/family/L1/secret.md"},
                ErrorCode.INVALID_ARGUMENT,
            )
            await _call_err(
                session,
                "mem_write",
                {
                    "action": "create",
                    "layer": "L1",
                    "changes": {"title": "Attempt"},
                    "summary": "s",
                    "evidence": "e",
                    "approved": True,
                },
                ErrorCode.INVALID_ARGUMENT,
            )
            await _call_err(
                session,
                "mem_write",
                {
                    "action": "create",
                    "layer": "L1",
                    "changes": {"title": "Attempt"},
                    "summary": "s",
                    "evidence": "e",
                    "space_id": "family",
                },
                ErrorCode.INVALID_ARGUMENT,
            )

    anyio.run(run)


def test_long_card_defaults_to_outline_and_budget_guard(
    sandbox_home: SandboxEnv,
) -> None:
    sandbox_home.write_card(
        "work",
        "L1/m_aaaa1111.md",
        {
            "id": "m_aaaa1111",
            "title": "Short card",
            "layer": "L1",
            "validity": "current",
            "business_fact_as_of": "2026-12-01",
            "updated": "2026-12-01",
        },
        "Short body referencing [[m_bbbb2222]] and itself m_aaaa1111.\n",
    )
    long_sec_1 = "Detail A. " * 25
    long_sec_2 = "Detail B. " * 30
    sandbox_home.write_card(
        "work",
        "L1/m_bbbb2222.md",
        {
            "id": "m_bbbb2222",
            "title": "Long spec",
            "layer": "L1",
            "validity": "current",
            "updated": "2026-12-02",
        },
        (
            "Intro preamble paragraph.\n\n"
            f"# Alpha\n{long_sec_1}\n\n"
            f"## Beta\n{long_sec_2}\n"
            "Also links m_aaaa1111 and m_bbbb2222.\n"
        ),
    )

    async def run() -> None:
        async with _in_process_client(
            {
                "memory_home": sandbox_home.memory_home,
                "explicit_workspace": sandbox_home.ws_work,
                "short_card_chars": 120,
                "full_budget_chars": 300,
            }
        ) as session:
            short_res = await _call_ok(session, "mem_read", {"id": "m_aaaa1111"})
            assert short_res["mode_used"] == "full"
            assert short_res["budget_exceeded"] is False
            assert short_res["is_current"] is True
            assert short_res["validity"] == "current"
            assert short_res["business_fact_as_of"] == "2026-12-01"
            assert short_res["same_space_refs"] == ["m_bbbb2222"]
            assert short_res["data_boundary_notice"] == DATA_BOUNDARY_NOTICE
            assert "Short body referencing" in short_res["content"]
            _assert_no_paths_or_internals(
                short_res, sandbox_home, forbidden_tokens=("family", "investing")
            )

            long_default = await _call_ok(session, "mem_read", {"id": "m_bbbb2222"})
            assert long_default["mode_used"] == "outline"
            assert long_default["budget_exceeded"] is False
            assert "continuation_hint" in long_default and long_default["continuation_hint"]
            assert "content" not in long_default
            outline = long_default["outline"]
            assert [sec["section_id"] for sec in outline] == ["sec_0", "sec_1", "sec_2"]
            assert outline[1]["heading"] == "Alpha"
            assert outline[2]["heading"] == "Beta"
            assert long_default["same_space_refs"] == ["m_aaaa1111"]
            assert long_default["data_boundary_notice"] == DATA_BOUNDARY_NOTICE
            _assert_no_paths_or_internals(long_default, sandbox_home)

            sec_res = await _call_ok(
                session, "mem_read", {"id": "m_bbbb2222", "mode": "section", "section": "sec_1"}
            )
            assert sec_res["mode_used"] == "section"
            assert sec_res["budget_exceeded"] is False
            assert sec_res["content"].startswith("# Alpha\n")
            assert "Detail A." in sec_res["content"]
            assert "Detail B." not in sec_res["content"]
            assert sec_res["data_boundary_notice"] == DATA_BOUNDARY_NOTICE
            _assert_no_paths_or_internals(sec_res, sandbox_home)

            over_budget = await _call_ok(
                session, "mem_read", {"id": "m_bbbb2222", "mode": "full"}
            )
            assert over_budget["mode_used"] == "outline"
            assert over_budget["budget_exceeded"] is True
            assert over_budget["continuation_hint"]
            assert "content" not in over_budget
            assert [sec["section_id"] for sec in over_budget["outline"]] == [
                "sec_0",
                "sec_1",
                "sec_2",
            ]
            assert over_budget["data_boundary_notice"] == DATA_BOUNDARY_NOTICE
            _assert_no_paths_or_internals(over_budget, sandbox_home)

    anyio.run(run)


def test_e2e_create_restart_read_update_delete_and_isolation(
    sandbox_home: SandboxEnv,
) -> None:
    sandbox_home.write_config(
        sandbox_home.default_bindings(work_read_only=False, family_read_only=False),
        read_only=False,
        profile_read_only=True,
    )

    async def run() -> None:
        # 1) Create an L1 card in `work` via real subprocess stdio_client.
        async with _stdio_subproc_client(
            sandbox_home.memory_home,
            workspace=sandbox_home.ws_work,
            host_approval_verified=True,
        ) as work_session_1:
            created = await _call_ok(
                work_session_1,
                "mem_write",
                {
                    "action": "create",
                    "layer": "L1",
                    "changes": {
                        "title": "周报格式规范",
                        "tags": ["周报", "规范"],
                        "body": "每周五 17:00 前提交三段式周报。",
                    },
                    "summary": "记录周报格式规范",
                    "evidence": "用户在项目复盘中确认周报要求",
                },
            )
            card_id = created["id"]
            assert created["status"] == "created"
            assert created["layer"] == "L1"
            _assert_no_paths_or_internals(
                created, sandbox_home, forbidden_tokens=("family", "investing")
            )

        # 2) Simulate Agent restart: brand-new subprocess finds, reads, updates, deletes.
        async with _stdio_subproc_client(
            sandbox_home.memory_home,
            workspace=sandbox_home.ws_work,
            host_approval_verified=True,
        ) as work_session_2:
            found = await _call_ok(work_session_2, "mem_index", {"query": "周报"})
            assert found["space_id"] == "work"
            assert found["read_only"] is False
            assert [item["id"] for item in found["items"]] == [card_id]
            _assert_no_paths_or_internals(
                found, sandbox_home, forbidden_tokens=("family", "investing")
            )

            # Cross-space `family` session sees 0 leakage and identical NOT_FOUND.
            async with _stdio_subproc_client(
                sandbox_home.memory_home,
                workspace=sandbox_home.ws_family,
                host_approval_verified=True,
            ) as family_session:
                fam_index = await _call_ok(family_session, "mem_index", {"query": "周报"})
                assert fam_index["space_id"] == "family"
                assert fam_index["items"] == []
                _assert_no_paths_or_internals(
                    fam_index, sandbox_home, forbidden_tokens=("work", card_id, "周报格式规范")
                )

                fam_read_target = await _call_err(
                    family_session, "mem_read", {"id": card_id}, ErrorCode.NOT_FOUND
                )
                fam_read_missing = await _call_err(
                    family_session, "mem_read", {"id": "m_deadbeef"}, ErrorCode.NOT_FOUND
                )
                assert fam_read_target == fam_read_missing

            read_before = await _call_ok(work_session_2, "mem_read", {"id": card_id})
            assert read_before["mode_used"] == "full"
            assert "三段式周报" in read_before["content"]
            assert read_before["data_boundary_notice"] == DATA_BOUNDARY_NOTICE
            _assert_no_paths_or_internals(read_before, sandbox_home)

            updated = await _call_ok(
                work_session_2,
                "mem_write",
                {
                    "action": "update",
                    "id": card_id,
                    "base_version": read_before["version"],
                    "changes": {
                        "replace": {
                            "before": "每周五 17:00 前",
                            "after": "每周五 18:00 前",
                        }
                    },
                    "summary": "调整周报截止时间",
                    "evidence": "用户将截止时间更新为周五 18:00",
                },
            )
            assert updated["status"] == "updated"
            assert updated["version"] != read_before["version"]

            read_after = await _call_ok(work_session_2, "mem_read", {"id": card_id})
            assert "18:00 前" in read_after["content"]
            assert read_after["version"] == updated["version"]

            deleted = await _call_ok(
                work_session_2,
                "mem_write",
                {
                    "action": "delete",
                    "id": card_id,
                    "base_version": read_after["version"],
                    "summary": "归档旧周报规范",
                    "evidence": "用户确认删除该规范",
                },
            )
            assert deleted["status"] == "deleted"
            assert deleted["recoverable"] is True

            await _call_err(
                work_session_2, "mem_read", {"id": card_id}, ErrorCode.NOT_FOUND
            )

    anyio.run(run)


def test_mcp_roots_fallback_and_ambiguity_unbound(sandbox_home: SandboxEnv) -> None:
    sandbox_home.write_config(
        sandbox_home.default_bindings(work_read_only=False),
        read_only=False,
        profile_read_only=False,
    )
    work_uri = sandbox_home.ws_work.as_uri()
    family_uri = sandbox_home.ws_family.as_uri()
    unbound_dir = sandbox_home.root / "ws_unknown"
    unbound_dir.mkdir(parents=True, exist_ok=True)
    unbound_uri = unbound_dir.as_uri()

    async def run() -> None:
        # 1 matching root binds session cleanly.
        async with _in_process_client(
            {
                "memory_home": sandbox_home.memory_home,
                "host_approval_verified": True,
            },
            roots=[work_uri],
        ) as session:
            idx = await _call_ok(session, "mem_index", {})
            assert idx["space_id"] == "work"
            assert idx["read_only"] is False

            # Normal mode cannot modify user_profile (by layer or by id).
            await _call_err(
                session,
                "mem_write",
                {
                    "action": "create",
                    "layer": "profile",
                    "changes": {"add_items": []},
                    "summary": "try profile layer",
                    "evidence": "normal mode test",
                },
                ErrorCode.INVALID_ARGUMENT,
            )
            await _call_err(
                session,
                "mem_write",
                {
                    "action": "update",
                    "id": PROFILE_ID,
                    "base_version": "v_000000000000",
                    "changes": {"remove_item_ids": []},
                    "summary": "try profile id",
                    "evidence": "normal mode test",
                },
                ErrorCode.INVALID_ARGUMENT,
            )

        # 2 roots -> SPACE_UNBOUND.
        async with _in_process_client(
            {"memory_home": sandbox_home.memory_home},
            roots=[work_uri, family_uri],
        ) as session:
            await _call_err(session, "mem_index", {}, ErrorCode.SPACE_UNBOUND)

        # Unbound root -> SPACE_UNBOUND.
        async with _in_process_client(
            {"memory_home": sandbox_home.memory_home},
            roots=[unbound_uri],
        ) as session:
            await _call_err(session, "mem_index", {}, ErrorCode.SPACE_UNBOUND)

        # list_roots failure -> SPACE_UNBOUND.
        async with _in_process_client(
            {"memory_home": sandbox_home.memory_home},
            roots_error=RuntimeError("roots unsupported"),
        ) as session:
            await _call_err(session, "mem_index", {}, ErrorCode.SPACE_UNBOUND)

        # 0 roots -> SPACE_UNBOUND.
        async with _in_process_client(
            {"memory_home": sandbox_home.memory_home},
            roots=[],
        ) as session:
            await _call_err(session, "mem_index", {}, ErrorCode.SPACE_UNBOUND)

    anyio.run(run)


def test_curation_mode_e2e_over_stdio(sandbox_home: SandboxEnv) -> None:
    sandbox_home.write_config(
        sandbox_home.default_bindings(
            work_read_only=False,
            family_read_only=False,
            investing_read_only=False,
        ),
        read_only=False,
        profile_read_only=False,
    )
    work_secret = "CONFIDENTIAL_WORK_BODY_9911"
    family_secret = "CONFIDENTIAL_FAMILY_BODY_7722"
    work_card = sandbox_home.write_card(
        "work",
        "L1/m_workpref.md",
        {
            "id": "m_workpref",
            "title": "回答风格偏好",
            "layer": "L1",
            "validity": "current",
            "tags": ["偏好"],
            "profile_hint": "回答先给结论再给细节",
            "updated": "2026-12-10",
        },
        f"Body text containing {work_secret}.\n",
    )
    sandbox_home.write_card(
        "family",
        "L1/m_fampref.md",
        {
            "id": "m_fampref",
            "title": "沟通语气偏好",
            "layer": "L1",
            "validity": "current",
            "tags": ["沟通"],
            "profile_hint": "避免过多寒暄",
            "updated": "2026-12-11",
        },
        f"Body text containing {family_secret}.\n",
    )
    work_version = compute_version(work_card.read_bytes())

    async def run() -> None:
        async with _stdio_subproc_client(
            sandbox_home.memory_home,
            mode="profile_curation",
            allowed_spaces=["work", "family"],
            host_approval_verified=True,
        ) as curator:
            listed = await _call_ok(curator, "mem_index", {})
            assert listed["mode"] == "profile_curation"
            assert listed["read_only"] is False
            assert len(listed["items"]) == 2
            _assert_no_paths_or_internals(
                listed,
                sandbox_home,
                forbidden_tokens=(
                    "work",
                    "family",
                    "m_workpref",
                    "m_fampref",
                    work_secret,
                    family_secret,
                ),
            )
            by_title = {item["title"]: item for item in listed["items"]}
            work_tok = by_title["回答风格偏好"]["id"]
            assert work_tok.startswith("tok_")

            # Cannot read raw card ID or body in curation mode.
            await _call_err(curator, "mem_read", {"id": "m_workpref"}, ErrorCode.NOT_FOUND)

            # Cannot write project cards in curation mode.
            await _call_err(
                curator,
                "mem_write",
                {
                    "action": "create",
                    "layer": "L1",
                    "changes": {"title": "Blocked"},
                    "summary": "should fail",
                    "evidence": "curation mode cannot write project cards",
                },
                ErrorCode.INVALID_ARGUMENT,
            )

            cand = await _call_ok(curator, "mem_read", {"id": work_tok})
            assert cand["data_boundary_notice"] == DATA_BOUNDARY_NOTICE
            assert cand["profile_hint"] == "回答先给结论再给细节"
            assert cand["source_version"] == work_version
            _assert_no_paths_or_internals(
                cand,
                sandbox_home,
                forbidden_tokens=("work", "family", "m_workpref", work_secret, family_secret),
            )

            created_profile = await _call_ok(
                curator,
                "mem_write",
                {
                    "action": "create",
                    "layer": "profile",
                    "id": PROFILE_ID,
                    "changes": {
                        "add_items": [
                            {
                                "text": "回答先给结论，再补充关键细节。",
                                "sources": [
                                    {
                                        "source_token": cand["source_token"],
                                        "source_version": cand["source_version"],
                                    }
                                ],
                            }
                        ]
                    },
                    "summary": "创建顶层用户偏好画像",
                    "evidence": "用户确认跨项目适用该回答风格偏好",
                },
            )
            assert created_profile["status"] == "created"
            assert created_profile["id"] == PROFILE_ID

        # Normal `investing` session reads the curated profile with zero source leakage.
        async with _stdio_subproc_client(
            sandbox_home.memory_home,
            workspace=sandbox_home.ws_investing,
        ) as investing:
            inv_idx = await _call_ok(investing, "mem_index", {})
            assert inv_idx["space_id"] == "investing"
            assert inv_idx["profile_entry"] is not None
            assert inv_idx["profile_entry"]["id"] == PROFILE_ID
            assert inv_idx["profile_entry"]["status_summary"] == "approved"
            _assert_no_paths_or_internals(
                inv_idx,
                sandbox_home,
                forbidden_tokens=("work", "family", "m_workpref", work_secret, family_secret),
            )

            prof = await _call_ok(investing, "mem_read", {"id": PROFILE_ID})
            assert prof["id"] == PROFILE_ID
            assert prof["layer"] == "profile"
            assert prof["data_boundary_notice"] == DATA_BOUNDARY_NOTICE
            assert "回答先给结论，再补充关键细节。" in prof["content"]
            _assert_no_paths_or_internals(
                prof,
                sandbox_home,
                forbidden_tokens=(
                    "work",
                    "family",
                    "m_workpref",
                    "m_fampref",
                    work_secret,
                    family_secret,
                    "tok_",
                ),
            )

            prof_layer = await _call_ok(investing, "mem_index", {"layer": "profile"})
            assert prof_layer["space_id"] == "investing"
            assert [item["id"] for item in prof_layer["items"]] == [PROFILE_ID]
            assert prof_layer["next_cursor"] is None
            _assert_no_paths_or_internals(
                prof_layer,
                sandbox_home,
                forbidden_tokens=("work", "family", "m_workpref", work_secret, family_secret),
            )

    anyio.run(run)


def test_session_binding_remains_pinned_after_config_rebind(
    sandbox_home: SandboxEnv,
) -> None:
    sandbox_home.write_card(
        "work",
        "L0/m_aaaa2222.md",
        {"id": "m_aaaa2222", "title": "Work item", "layer": "L0", "lifecycle": "active"},
        "Work content.\n",
    )
    sandbox_home.write_card(
        "family",
        "L0/m_bbbb3333.md",
        {"id": "m_bbbb3333", "title": "Family item", "layer": "L0", "lifecycle": "active"},
        "Family content.\n",
    )

    async def run() -> None:
        async with _in_process_client(
            {
                "memory_home": sandbox_home.memory_home,
                "explicit_workspace": sandbox_home.ws_work,
            }
        ) as session:
            first = await _call_ok(session, "mem_index", {})
            assert first["space_id"] == "work"
            assert [item["id"] for item in first["items"]] == ["m_aaaa2222"]

            # Rebind ws_work -> family mid-session; session must remain pinned to work.
            sandbox_home.write_config(
                [
                    {"workspace": sandbox_home.ws_work, "space_id": "family"},
                    {"workspace": sandbox_home.ws_family, "space_id": "work"},
                ],
                read_only=True,
                profile_read_only=True,
            )
            second = await _call_ok(session, "mem_index", {})
            assert second["space_id"] == "work"
            assert [item["id"] for item in second["items"]] == ["m_aaaa2222"]
            await _call_err(session, "mem_read", {"id": "m_bbbb3333"}, ErrorCode.NOT_FOUND)

    anyio.run(run)


def test_create_server_budget_and_cross_mode_validation(
    sandbox_home: SandboxEnv,
) -> None:
    with pytest.raises(MemDockError) as budget_exc:
        create_server(
            sandbox_home.memory_home,
            explicit_workspace=sandbox_home.ws_work,
            short_card_chars=500,
            full_budget_chars=200,
        )
    assert budget_exc.value.code == ErrorCode.INVALID_ARGUMENT.value

    for bad_short, bad_full in ((0, 100), (100, 0), (-1, 100)):
        with pytest.raises(MemDockError) as nonpos_exc:
            create_server(
                sandbox_home.memory_home,
                explicit_workspace=sandbox_home.ws_work,
                short_card_chars=bad_short,
                full_budget_chars=bad_full,
            )
        assert nonpos_exc.value.code == ErrorCode.INVALID_ARGUMENT.value

    # Normal mode rejects non-empty allowed_spaces.
    with pytest.raises(MemDockError) as norm_exc:
        create_server(
            sandbox_home.memory_home,
            explicit_workspace=sandbox_home.ws_work,
            mode="normal",
            allowed_spaces=["work"],
        )
    assert norm_exc.value.code == ErrorCode.INVALID_ARGUMENT.value

    # Curation mode rejects explicit_workspace and empty allowed_spaces.
    with pytest.raises(MemDockError) as cur_ws_exc:
        create_server(
            sandbox_home.memory_home,
            explicit_workspace=sandbox_home.ws_work,
            mode="profile_curation",
            allowed_spaces=["work"],
        )
    assert cur_ws_exc.value.code == ErrorCode.INVALID_ARGUMENT.value

    for empty_spaces in (None, []):
        with pytest.raises(MemDockError) as cur_empty_exc:
            create_server(
                sandbox_home.memory_home,
                mode="profile_curation",
                allowed_spaces=empty_spaces,
            )
        assert cur_empty_exc.value.code == ErrorCode.INVALID_ARGUMENT.value


def test_mem_index_offset_zero_includes_profile_entry_and_concurrent_roots_lock(
    sandbox_home: SandboxEnv,
) -> None:
    sandbox_home.write_config(
        sandbox_home.default_bindings(work_read_only=False),
        read_only=False,
        profile_read_only=False,
    )
    sandbox_home.write_card(
        "work",
        "L1/m_pref01.md",
        {
            "id": "m_pref01",
            "title": "回答风格",
            "layer": "L1",
            "validity": "current",
            "profile_hint": "先给结论再展开",
            "updated": "2026-12-10",
        },
        "简洁风格偏好正文。\n",
    )

    async def run() -> None:
        # Seed a live user profile via curation mode.
        async with _in_process_client(
            {
                "memory_home": sandbox_home.memory_home,
                "mode": "profile_curation",
                "allowed_spaces": ["work"],
                "host_approval_verified": True,
            }
        ) as curator:
            listed = await _call_ok(curator, "mem_index", {})
            tok = listed["items"][0]["id"]
            cand = await _call_ok(curator, "mem_read", {"id": tok})
            await _call_ok(
                curator,
                "mem_write",
                {
                    "action": "create",
                    "layer": "profile",
                    "id": PROFILE_ID,
                    "changes": {
                        "add_items": [
                            {
                                "text": "先给结论再展开。",
                                "sources": [
                                    {
                                        "source_token": cand["source_token"],
                                        "source_version": cand["source_version"],
                                    }
                                ],
                            }
                        ]
                    },
                    "summary": "seed profile",
                    "evidence": "test",
                },
            )

        # cursor="offset:0" still includes profile_entry; cursor="offset:1" omits it.
        roots_calls = {"count": 0}
        server = create_server(memory_home=sandbox_home.memory_home)

        async def _slow_list_roots(_ctx: Any) -> types.ListRootsResult:
            roots_calls["count"] += 1
            await anyio.sleep(0.05)
            return types.ListRootsResult(
                roots=[types.Root(uri=sandbox_home.ws_work.as_uri())]
            )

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
                    list_roots_callback=_slow_list_roots,
                ) as session:
                    await session.initialize()
                    results: dict[str, dict[str, Any]] = {}

                    async def call_offset_0() -> None:
                        results["p0"] = await _call_ok(
                            session, "mem_index", {"cursor": "offset:0"}
                        )

                    async def call_offset_1() -> None:
                        results["p1"] = await _call_ok(
                            session, "mem_index", {"cursor": "offset:1"}
                        )

                    async with anyio.create_task_group() as call_tg:
                        call_tg.start_soon(call_offset_0)
                        call_tg.start_soon(call_offset_1)

                    assert roots_calls["count"] == 1
                    assert results["p0"]["profile_entry"] is not None
                    assert results["p0"]["profile_entry"]["id"] == PROFILE_ID
                    assert results["p1"]["profile_entry"] is None
                tg.cancel_scope.cancel()

    anyio.run(run)
