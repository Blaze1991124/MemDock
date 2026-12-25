"""TDD tests for V1.7 M1 PreToolUse hook gate extensions (hub mode, attached hub, global entities)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from typing import Any

from conftest import SandboxEnv

REPO_ROOT = Path(__file__).resolve().parents[1]
GATE_SCRIPT = REPO_ROOT / "templates" / "workspace-plugin" / "hooks" / "mem_write_gate.py"


def _run_gate(payload: dict[str, Any], extra_args: list[str] | None = None) -> dict[str, Any]:
    cmd = [sys.executable, str(GATE_SCRIPT), *(extra_args or [])]
    proc = subprocess.run(
        cmd,
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    return json.loads(proc.stdout.decode("utf-8"))


def _make_call_mcp_payload(
    workspace: Path,
    server_name: str,
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    return {
        "workspacePaths": [str(workspace)],
        "cwd": str(workspace),
        "toolCall": {
            "name": "call_mcp_tool",
            "args": {
                "ServerName": server_name,
                "ToolName": tool_name,
                "Arguments": arguments,
            },
        },
    }


def test_gate_global_entity_force_ask_even_without_layer(
    sandbox_home: SandboxEnv,
) -> None:
    """Global entities (people, digest, profile) always trigger force_ask under ask_delete_only."""
    ws_work = sandbox_home.workspaces["work"]
    base_args = [
        "--memory-home",
        str(sandbox_home.memory_home),
        "--expected-space",
        "work",
        "--expected-server",
        "memory-hub-work_work",
    ]
    ask_del_args = [*base_args, "--write-policy", "ask_delete_only"]
    auto_args = [*base_args, "--write-policy", "auto"]

    # Omitted layer with p_/d_/user_profile id -> force_ask under ask_delete_only
    for target_id in ("p_a1b2c3d4", "d_12345678", "user_profile"):
        for action in ("update", "delete"):
            payload = _make_call_mcp_payload(
                ws_work,
                "memory-hub-work_work",
                "mem_write",
                {
                    "action": action,
                    "id": target_id,
                    "summary": "update global entity",
                    "evidence": "user confirmed",
                },
            )
            out = _run_gate(payload, ask_del_args)
            assert set(out.keys()) == {"decision", "reason"}
            assert out["decision"] == "force_ask"
            assert target_id in out["reason"]

    # Direct MCP tool name variant with omitted layer on p_ id -> force_ask
    direct_payload = {
        "workspacePaths": [str(ws_work)],
        "cwd": str(ws_work),
        "toolCall": {
            "name": "mcp_memory-hub-work_work_mem_write",
            "args": {
                "action": "update",
                "id": "p_a1b2c3d4",
                "summary": "update person",
                "evidence": "user confirmed",
            },
        },
    }
    direct_out = _run_gate(direct_payload, ask_del_args)
    assert direct_out["decision"] == "force_ask"

    # Explicit layer in {people, digest, profile} on create/update/delete -> force_ask
    for layer_name in ("people", "digest", "profile"):
        for action in ("create", "update", "delete"):
            args_dict: dict[str, Any] = {
                "action": action,
                "layer": layer_name,
                "summary": f"{action} {layer_name}",
                "evidence": "user confirmed",
            }
            if action != "create":
                args_dict["id"] = (
                    "p_a1b2c3d4"
                    if layer_name == "people"
                    else ("d_12345678" if layer_name == "digest" else "user_profile")
                )
            payload = _make_call_mcp_payload(
                ws_work,
                "memory-hub-work_work",
                "mem_write",
                args_dict,
            )
            out = _run_gate(payload, ask_del_args)
            assert set(out.keys()) == {"decision", "reason"}
            assert out["decision"] == "force_ask"

    # Regular business card (m_12345678 or L0/L1/L2) under ask_delete_only -> allow on create/update
    regular_update = _make_call_mcp_payload(
        ws_work,
        "memory-hub-work_work",
        "mem_write",
        {
            "action": "update",
            "id": "m_12345678",
            "summary": "update work note",
            "evidence": "user confirmed",
        },
    )
    assert _run_gate(regular_update, ask_del_args) == {"decision": "allow"}

    regular_create = _make_call_mcp_payload(
        ws_work,
        "memory-hub-work_work",
        "mem_write",
        {
            "action": "create",
            "layer": "L1",
            "summary": "create work note",
            "evidence": "user confirmed",
        },
    )
    assert _run_gate(regular_create, ask_del_args) == {"decision": "allow"}

    # Under write_policy=auto, global entities emit allow for create/update/delete
    for action, target_id in (
        ("create", None),
        ("update", "p_a1b2c3d4"),
        ("delete", "d_12345678"),
    ):
        args_dict = {
            "action": action,
            "summary": "auto write",
            "evidence": "auto policy",
        }
        if target_id is not None:
            args_dict["id"] = target_id
        else:
            args_dict["layer"] = "people"
        payload = _make_call_mcp_payload(
            ws_work,
            "memory-hub-work_work",
            "mem_write",
            args_dict,
        )
        assert _run_gate(payload, auto_args) == {"decision": "allow"}


def test_gate_allow_read_only_server_attached_hub(
    sandbox_home: SandboxEnv,
) -> None:
    """Attached read-only hub server passes reads on aligned workspace and denies writes or wrong workspace."""
    ws_work = sandbox_home.workspaces["work"]
    ws_family = sandbox_home.workspaces["family"]
    unbound_ws = sandbox_home.root / "unbound_ws"
    unbound_ws.mkdir()

    gate_args = [
        "--memory-home",
        str(sandbox_home.memory_home),
        "--expected-space",
        "work",
        "--expected-server",
        "memory-hub-work_work",
        "--allow-read-only-server",
        "memory-hub-work_hub",
        "--write-policy",
        "ask_delete_only",
    ]

    # 1. Aligned workspace + attached RO hub -> mem_index & mem_read pass through ({})
    for tool_name, arguments in (("mem_index", {}), ("mem_read", {"id": "p_a1b2c3d4"})):
        payload = _make_call_mcp_payload(ws_work, "memory-hub-work_hub", tool_name, arguments)
        assert _run_gate(payload, gate_args) == {}

    # Direct MCP tool name variant for read
    direct_read = {
        "workspacePaths": [str(ws_work)],
        "cwd": str(ws_work),
        "toolCall": {
            "name": "mcp_memory-hub-work_hub_mem_read",
            "args": {"id": "d_12345678"},
        },
    }
    assert _run_gate(direct_read, gate_args) == {}

    # 2. Attached RO hub -> mem_write ALWAYS denied (even under auto)
    for policy in ("ask_delete_only", "auto"):
        args_with_policy = [*gate_args[:-1], policy]
        write_payload = _make_call_mcp_payload(
            ws_work,
            "memory-hub-work_hub",
            "mem_write",
            {
                "action": "create",
                "layer": "people",
                "summary": "should be denied",
                "evidence": "test",
            },
        )
        res = _run_gate(write_payload, args_with_policy)
        assert set(res.keys()) == {"decision", "reason"}
        assert res["decision"] == "deny"

    # 3. Wrong or unbound workspace -> mem_index on attached RO hub MUST still deny
    for bad_ws in (ws_family, unbound_ws):
        bad_ws_payload = _make_call_mcp_payload(bad_ws, "memory-hub-work_hub", "mem_index", {})
        res_bad = _run_gate(bad_ws_payload, gate_args)
        assert set(res_bad.keys()) == {"decision", "reason"}
        assert res_bad["decision"] == "deny"

    # 4. Unlisted third server -> deny
    unknown_srv = _make_call_mcp_payload(ws_work, "memory-hub-other_hub", "mem_index", {})
    assert _run_gate(unknown_srv, gate_args)["decision"] == "deny"

    # 5. Primary server still works normally
    primary_write = _make_call_mcp_payload(
        ws_work,
        "memory-hub-work_work",
        "mem_write",
        {
            "action": "update",
            "id": "m_001",
            "summary": "normal update",
            "evidence": "user confirmed",
        },
    )
    assert _run_gate(primary_write, gate_args) == {"decision": "allow"}


def test_gate_hub_mode_skips_bindings_and_enforces_server_and_global_force_ask(
    sandbox_home: SandboxEnv,
) -> None:
    """--mode hub skips [[bindings]] check, validates expected_server, and guards global entity writes."""
    hub_ws = sandbox_home.root / "StandaloneHubWS"
    hub_ws.mkdir()

    base_hub_args = [
        "--memory-home",
        str(sandbox_home.memory_home),
        "--mode",
        "hub",
        "--expected-server",
        "memory-hub-hub_hub",
    ]

    # 1. Reads allowed on unbound hub workspace when server matches
    for tool_name, arguments in (("mem_index", {}), ("mem_read", {"id": "d_12345678"})):
        ok_read = _make_call_mcp_payload(hub_ws, "memory-hub-hub_hub", tool_name, arguments)
        assert _run_gate(ok_read, [*base_hub_args, "--write-policy", "ask_all"]) == {}

    # 2. Wrong or missing server name denied cleanly
    for bad_srv in ("memory-hub-work_work", ""):
        bad_read = _make_call_mcp_payload(hub_ws, bad_srv, "mem_index", {})
        res_bad = _run_gate(bad_read, [*base_hub_args, "--write-policy", "ask_all"])
        assert set(res_bad.keys()) == {"decision", "reason"}
        assert res_bad["decision"] == "deny"

    # 3. mem_write under ask_all and ask_delete_only returns force_ask for people/digest
    for policy in ("ask_all", "ask_delete_only"):
        hub_args = [*base_hub_args, "--write-policy", policy]
        for action, target in (
            ("create", {"layer": "people"}),
            ("update", {"id": "p_a1b2c3d4"}),
            ("create", {"layer": "digest"}),
            ("update", {"id": "d_12345678"}),
            ("delete", {"id": "d_12345678"}),
        ):
            payload = _make_call_mcp_payload(
                hub_ws,
                "memory-hub-hub_hub",
                "mem_write",
                {
                    "action": action,
                    **target,
                    "summary": "hub global write",
                    "evidence": "dream synthesis",
                },
            )
            out = _run_gate(payload, hub_args)
            assert set(out.keys()) == {"decision", "reason"}
            assert out["decision"] == "force_ask"

    # 4. Under write_policy=auto, hub global writes return allow
    auto_hub_args = [*base_hub_args, "--write-policy", "auto"]
    for action, target in (
        ("create", {"layer": "digest"}),
        ("update", {"id": "p_a1b2c3d4"}),
        ("delete", {"id": "d_12345678"}),
    ):
        payload = _make_call_mcp_payload(
            hub_ws,
            "memory-hub-hub_hub",
            "mem_write",
            {
                "action": action,
                **target,
                "summary": "hub auto write",
                "evidence": "auto policy",
            },
        )
        assert _run_gate(payload, auto_hub_args) == {"decision": "allow"}
