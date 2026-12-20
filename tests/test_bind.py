"""Tests for deterministic workspace binder (memdock-bind) and PreToolUse alignment + tiered policy."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from conftest import SandboxEnv
from memdock.bind import bind_workspace, verify_bindings
from memdock.errors import ErrorCode, MemDockError

REPO_ROOT = Path(__file__).resolve().parents[1]
GATE_SCRIPT = REPO_ROOT / "templates" / "workspace-plugin" / "hooks" / "mem_write_gate.py"


def _run_gate(payload: dict, extra_args: list[str] | None = None) -> dict:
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


def test_bind_two_workspaces_unique_names_and_verify_aligned(tmp_path: Path) -> None:
    mem_home = tmp_path / "MemoryHome"
    ws_a = tmp_path / "AlphaProj"
    ws_b = tmp_path / "BetaProj"
    ws_a.mkdir()
    ws_b.mkdir()

    r1 = bind_workspace(
        mem_home,
        ws_a,
        "AlphaProj",
        memdock_repo=REPO_ROOT,
        read_only=False,
        write_policy="ask_delete_only",
        allowed_extra_fields=["project", "owner"],
    )
    r2 = bind_workspace(
        mem_home,
        ws_b,
        "BetaProj",
        memdock_repo=REPO_ROOT,
        read_only=True,
        write_policy="ask_delete_only",
    )

    assert r1["plugin_name"] == "memory-hub-alphaproj"
    assert r1["server_name"] == "memory-hub-alphaproj_alphaproj"
    assert r2["plugin_name"] == "memory-hub-betaproj"
    assert r2["server_name"] == "memory-hub-betaproj_betaproj"
    assert r1["server_name"] != r2["server_name"]

    # Conflict without allow_update rejected
    with pytest.raises(MemDockError) as exc:
        bind_workspace(mem_home, ws_a, "AlphaProj", memdock_repo=REPO_ROOT)
    assert exc.value.code == ErrorCode.SPACE_UNBOUND

    # Update preserves allowed_extra_fields when not overridden
    r1_upd = bind_workspace(
        mem_home,
        ws_a,
        "AlphaProj",
        memdock_repo=REPO_ROOT,
        read_only=False,
        write_policy="ask_delete_only",
        allow_update=True,
    )
    assert r1_upd["write_policy"] == "ask_delete_only"
    cfg_text = (mem_home / "config.toml").read_text(encoding="utf-8")
    assert '"project"' in cfg_text and '"owner"' in cfg_text

    # Rules pin exact server name
    rules_text = (ws_a / ".agents/plugins/memory-hub-alphaproj/rules/AGENTS.md").read_text(
        encoding="utf-8"
    )
    assert "memory-hub-alphaproj_alphaproj" in rules_text

    ver = verify_bindings(mem_home)
    assert ver == {"aligned": True, "bindings_checked": 2, "issues": []}

    # Tampering mcp_config --workspace causes verify_bindings to catch drift
    mcp_path = ws_b / ".agents/plugins/memory-hub-betaproj/mcp_config.json"
    mcp_data = json.loads(mcp_path.read_text(encoding="utf-8"))
    mcp_data["mcpServers"]["betaproj"]["args"][3] = str(ws_a)
    mcp_path.write_text(json.dumps(mcp_data), encoding="utf-8")
    ver_drift = verify_bindings(mem_home)
    assert ver_drift["aligned"] is False
    assert any(i["issue"] == "mcp_workspace_arg_mismatch" for i in ver_drift["issues"])


def test_gate_denies_cross_workspace_mismatch_on_all_memory_tools(
    sandbox_home: SandboxEnv,
) -> None:
    gate_args = [
        "--memory-home",
        str(sandbox_home.memory_home),
        "--expected-space",
        "work",
        "--expected-server",
        "memory-hub-work_work",
        "--write-policy",
        "ask_delete_only",
    ]

    # 1. Aligned workspace + aligned server + mem_index -> passes silently ({})
    ok_payload = {
        "workspacePaths": [str(sandbox_home.workspaces["work"])],
        "cwd": str(sandbox_home.workspaces["work"]),
        "toolCall": {
            "name": "call_mcp_tool",
            "args": {
                "ServerName": "memory-hub-work_work",
                "ToolName": "mem_index",
                "Arguments": {},
            },
        },
    }
    assert _run_gate(ok_payload, gate_args) == {}

    # 2. Wrong workspace (family workspace invoking work hook) -> DENY even on mem_read!
    wrong_ws = {
        "workspacePaths": [str(sandbox_home.workspaces["family"])],
        "cwd": str(sandbox_home.workspaces["family"]),
        "toolCall": {
            "name": "call_mcp_tool",
            "args": {
                "ServerName": "memory-hub-work_work",
                "ToolName": "mem_read",
                "Arguments": {"id": "m_001"},
            },
        },
    }
    res_ws = _run_gate(wrong_ws, gate_args)
    assert res_ws["decision"] == "deny"
    assert set(res_ws.keys()) == {"decision", "reason"}

    # 3. Wrong MCP server name (sandbox server called inside work workspace) -> DENY!
    wrong_srv = {
        "workspacePaths": [str(sandbox_home.workspaces["work"])],
        "cwd": str(sandbox_home.workspaces["work"]),
        "toolCall": {
            "name": "call_mcp_tool",
            "args": {
                "ServerName": "memory-hub-sandbox_sandbox",
                "ToolName": "mem_index",
                "Arguments": {},
            },
        },
    }
    res_srv = _run_gate(wrong_srv, gate_args)
    assert res_srv["decision"] == "deny"
    assert set(res_srv.keys()) == {"decision", "reason"}

    # 4. Non-memory MCP server (e.g., drawio) is never blocked
    other_srv = {
        "workspacePaths": [str(sandbox_home.workspaces["work"])],
        "toolCall": {
            "name": "call_mcp_tool",
            "args": {
                "ServerName": "drawio",
                "ToolName": "get_diagram",
                "Arguments": {},
            },
        },
    }
    assert _run_gate(other_srv, gate_args) == {}


def test_gate_tiered_write_policy_ask_delete_only_and_auto(
    sandbox_home: SandboxEnv,
) -> None:
    base_args = [
        "--memory-home",
        str(sandbox_home.memory_home),
        "--expected-space",
        "work",
        "--expected-server",
        "memory-hub-work_work",
    ]

    def make_write(action: str) -> dict:
        return {
            "workspacePaths": [str(sandbox_home.workspaces["work"])],
            "cwd": str(sandbox_home.workspaces["work"]),
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": "memory-hub-work_work",
                    "ToolName": "mem_write",
                    "Arguments": {
                        "action": action,
                        "id": "m_001",
                        "summary": "test change",
                        "evidence": "user confirmed",
                    },
                },
            },
        }

    # ask_delete_only: create & update -> allow; delete -> force_ask
    p_del = [*base_args, "--write-policy", "ask_delete_only"]
    assert _run_gate(make_write("create"), p_del) == {"decision": "allow"}
    assert _run_gate(make_write("update"), p_del) == {"decision": "allow"}
    res_del = _run_gate(make_write("delete"), p_del)
    assert res_del["decision"] == "force_ask"
    assert "action=delete" in res_del["reason"]

    # auto: create, update, delete -> allow; unknown action -> force_ask
    p_auto = [*base_args, "--write-policy", "auto"]
    assert _run_gate(make_write("create"), p_auto) == {"decision": "allow"}
    assert _run_gate(make_write("update"), p_auto) == {"decision": "allow"}
    assert _run_gate(make_write("delete"), p_auto) == {"decision": "allow"}
    assert _run_gate(make_write("weird"), p_auto)["decision"] == "force_ask"
