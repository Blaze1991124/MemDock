"""Tests for deterministic workspace binder (memdock-bind) and PreToolUse alignment + tiered policy."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

from conftest import SandboxEnv
from memdock.bind import bind_curation_workspace, bind_workspace, verify_bindings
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

    # Generated mcp_config uses python -m memdock.server + PYTHONUTF8=1 and hook timeout=10
    mcp_a_path = ws_a / ".agents/plugins/memory-hub-alphaproj/mcp_config.json"
    mcp_a = json.loads(mcp_a_path.read_text(encoding="utf-8"))["mcpServers"]["alphaproj"]
    assert re.fullmatch(r"python(\d+(\.\d+)*)?(\.exe)?", Path(mcp_a["command"]).name.lower())
    assert mcp_a["args"][:2] == ["-m", "memdock.server"]
    assert mcp_a["env"] == {"PYTHONUTF8": "1"}

    hooks_a = json.loads(
        (ws_a / ".agents/plugins/memory-hub-alphaproj/hooks.json").read_text(encoding="utf-8")
    )
    assert hooks_a["memory-hub-alphaproj-gate"]["PreToolUse"][0]["hooks"][0]["timeout"] == 10

    # Backup created on update
    backup_dir = mem_home / "private" / "backups" / "config"
    backups = list(backup_dir.glob("*_config.toml"))
    assert len(backups) >= 1

    ver = verify_bindings(mem_home)
    assert ver == {"aligned": True, "bindings_checked": 2, "issues": []}

    # Tampering mcp_config --workspace causes verify_bindings to catch drift
    mcp_path = ws_b / ".agents/plugins/memory-hub-betaproj/mcp_config.json"
    mcp_data = json.loads(mcp_path.read_text(encoding="utf-8"))
    ws_flag_idx = mcp_data["mcpServers"]["betaproj"]["args"].index("--workspace")
    mcp_data["mcpServers"]["betaproj"]["args"][ws_flag_idx + 1] = str(ws_a)
    mcp_path.write_text(json.dumps(mcp_data), encoding="utf-8")
    ver_drift = verify_bindings(mem_home)
    assert ver_drift["aligned"] is False
    assert any(i["issue"] == "mcp_workspace_arg_mismatch" for i in ver_drift["issues"])

    # Empty --workspace rejected
    mcp_data["mcpServers"]["betaproj"]["args"][ws_flag_idx + 1] = ""
    mcp_path.write_text(json.dumps(mcp_data), encoding="utf-8")
    ver_empty = verify_bindings(mem_home)
    assert ver_empty["aligned"] is False
    assert any(i["issue"] == "mcp_workspace_arg_empty" for i in ver_empty["issues"])
    mcp_data["mcpServers"]["betaproj"]["args"][ws_flag_idx + 1] = str(ws_b)
    mcp_path.write_text(json.dumps(mcp_data), encoding="utf-8")

    # Mismatched --write-policy between mcp_config and hooks caught
    hooks_a_path = ws_a / ".agents/plugins/memory-hub-alphaproj/hooks.json"
    orig_hooks_a = hooks_a_path.read_text(encoding="utf-8")
    hooks_a_path.write_text(
        orig_hooks_a.replace('--write-policy \\"ask_delete_only\\"', '--write-policy \\"auto\\"'),
        encoding="utf-8",
    )
    ver_wp = verify_bindings(mem_home)
    assert ver_wp["aligned"] is False
    assert any(i["issue"] == "hook_write_policy_mismatch" for i in ver_wp["issues"])

    # Missing hook script caught
    missing_script = str(REPO_ROOT / "templates" / "workspace-plugin" / "hooks" / "missing_gate.py")
    hooks_a_path.write_text(
        orig_hooks_a.replace("mem_write_gate.py", "missing_gate.py"),
        encoding="utf-8",
    )
    assert not Path(missing_script).exists()
    ver_ms = verify_bindings(mem_home)
    assert ver_ms["aligned"] is False
    assert any(i["issue"] == "hook_script_missing" for i in ver_ms["issues"])
    hooks_a_path.write_text(orig_hooks_a, encoding="utf-8")

    # Missing rules/AGENTS.md caught
    rules_path = ws_a / ".agents/plugins/memory-hub-alphaproj/rules/AGENTS.md"
    rules_backup = rules_path.read_text(encoding="utf-8")
    rules_path.unlink()
    ver_rules = verify_bindings(mem_home)
    assert ver_rules["aligned"] is False
    assert any(i["issue"] == "missing_rules_file" for i in ver_rules["issues"])
    rules_path.write_text(rules_backup, encoding="utf-8")

    # Duplicate workspace in config.toml fails via load_config
    dup_cfg = (mem_home / "config.toml").read_text(encoding="utf-8") + (
        f'\n[[bindings]]\nworkspace = {json.dumps(str(ws_a))}\nspace_id = "DupProj"\nread_only = true\n'
    )
    (mem_home / "config.toml").write_text(dup_cfg, encoding="utf-8")
    with pytest.raises(MemDockError) as exc_dup:
        verify_bindings(mem_home)
    assert exc_dup.value.code == ErrorCode.SPACE_UNBOUND


def test_bind_cli_full_options_and_curate_subcommand(tmp_path: Path) -> None:
    mem_home = tmp_path / "MemoryHome"
    ws_work = tmp_path / "WorkProj"
    ws_cur = tmp_path / "CurationWS"
    ws_work.mkdir()
    ws_cur.mkdir()

    guard_script = REPO_ROOT / "templates" / "guards" / "work_l0_guard.py"
    bind_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "memdock.bind",
            "bind",
            "--memory-home",
            str(mem_home),
            "--workspace",
            str(ws_work),
            "--space-id",
            "work",
            "--memdock-repo",
            str(REPO_ROOT),
            "--read-only",
            "false",
            "--write-policy",
            "ask_delete_only",
            "--allowed-extra-fields",
            "project,owner",
            "--guard-command",
            sys.executable,
            "--guard-command",
            str(guard_script),
            "--guard-timeout-seconds",
            "15",
            "--json",
        ],
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert bind_proc.returncode == 0, bind_proc.stderr.decode("utf-8", errors="replace")
    cfg_before_curate = (mem_home / "config.toml").read_text(encoding="utf-8")
    assert '"project"' in cfg_before_curate
    assert '"owner"' in cfg_before_curate
    assert "guard_command" in cfg_before_curate
    assert "guard_timeout_seconds = 15" in cfg_before_curate

    # Unknown space in allowed_spaces fails cleanly
    with pytest.raises(MemDockError) as exc_unknown:
        bind_curation_workspace(
            mem_home,
            ws_cur,
            ["work", "nonexistent"],
            memdock_repo=REPO_ROOT,
        )
    assert exc_unknown.value.code == ErrorCode.SPACE_UNBOUND

    cur_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "memdock.bind",
            "curate",
            "--memory-home",
            str(mem_home),
            "--workspace",
            str(ws_cur),
            "--allowed-spaces",
            "work",
            "--memdock-repo",
            str(REPO_ROOT),
            "--read-only",
            "false",
            "--write-policy",
            "ask_all",
            "--json",
        ],
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert cur_proc.returncode == 0, cur_proc.stderr.decode("utf-8", errors="replace")
    cur_res = json.loads(cur_proc.stdout.decode("utf-8"))
    assert cur_res["plugin_name"] == "memory-hub-curation"
    assert cur_res["server_name"] == "memory-hub-curation_curation"
    # config.toml is untouched by curate
    assert (mem_home / "config.toml").read_text(encoding="utf-8") == cfg_before_curate

    cur_plugin = ws_cur / ".agents" / "plugins" / "memory-hub-curation"
    cur_mcp = json.loads((cur_plugin / "mcp_config.json").read_text(encoding="utf-8"))["mcpServers"]["curation"]
    assert cur_mcp["args"][:2] == ["-m", "memdock.server"]
    assert cur_mcp["env"] == {"PYTHONUTF8": "1"}
    assert "--write-policy" in cur_mcp["args"]
    cur_hooks = json.loads((cur_plugin / "hooks.json").read_text(encoding="utf-8"))
    cur_handler = cur_hooks["memory-hub-curation-gate"]["PreToolUse"][0]["hooks"][0]
    assert "--mode profile_curation" in cur_handler["command"]
    assert '--expected-server "memory-hub-curation_curation"' in cur_handler["command"]
    assert cur_handler["timeout"] == 10
    assert (cur_plugin / "rules" / "AGENTS.md").is_file()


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


def test_gate_fail_closed_alignment_and_profile_curation(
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
    work_ws = sandbox_home.workspaces["work"]

    # 1. Underscore direct tool name mismatch denied; matching prefix accepted
    mismatch_direct = {
        "workspacePaths": [str(work_ws)],
        "toolCall": {
            "name": "mcp_other_srv_mem_write",
            "args": {"action": "create", "summary": "x", "evidence": "y"},
        },
    }
    assert _run_gate(mismatch_direct, gate_args)["decision"] == "deny"

    match_direct = {
        "workspacePaths": [str(work_ws)],
        "toolCall": {
            "name": "mcp_memory-hub-work_work_mem_write",
            "args": {"action": "create", "summary": "x", "evidence": "y"},
        },
    }
    assert _run_gate(match_direct, gate_args) == {"decision": "allow"}

    empty_prefix_direct = {
        "workspacePaths": [str(work_ws)],
        "toolCall": {"name": "mcp__mem_write", "args": {"action": "create"}},
    }
    assert _run_gate(empty_prefix_direct, gate_args)["decision"] == "deny"

    # 2. call_mcp_tool omitting or blanking ServerName with --expected-server -> DENY
    for bad_srv in (None, "", "   "):
        args_dict: dict = {"ToolName": "mem_index", "Arguments": {}}
        if bad_srv is not None:
            args_dict["ServerName"] = bad_srv
        missing_srv = {
            "workspacePaths": [str(work_ws)],
            "toolCall": {"name": "call_mcp_tool", "args": args_dict},
        }
        assert _run_gate(missing_srv, gate_args)["decision"] == "deny"

    # Bare mem_write with --expected-server -> DENY
    bare_write = {
        "workspacePaths": [str(work_ws)],
        "toolCall": {"name": "mem_write", "args": {"action": "create"}},
    }
    assert _run_gate(bare_write, gate_args)["decision"] == "deny"

    # 3. Unbound nested subdir in workspacePaths -> DENY (no ancestor fallback!)
    nested_sub = work_ws / "unbound_nested"
    nested_sub.mkdir()
    nested_ws_payload = {
        "workspacePaths": [str(nested_sub)],
        "cwd": str(nested_sub),
        "toolCall": {
            "name": "call_mcp_tool",
            "args": {
                "ServerName": "memory-hub-work_work",
                "ToolName": "mem_index",
                "Arguments": {},
            },
        },
    }
    assert _run_gate(nested_ws_payload, gate_args)["decision"] == "deny"

    # Absent workspacePaths falling back to cwd STILL allows ancestor lookup
    cwd_only_payload = {
        "cwd": str(nested_sub),
        "toolCall": {
            "name": "call_mcp_tool",
            "args": {
                "ServerName": "memory-hub-work_work",
                "ToolName": "mem_index",
                "Arguments": {},
            },
        },
    }
    assert _run_gate(cwd_only_payload, gate_args) == {}

    # 4. Duplicate conflicting workspace in config.toml -> DENY fail-closed
    cfg_path = sandbox_home.memory_home / "config.toml"
    orig_cfg = cfg_path.read_text(encoding="utf-8")
    try:
        dup_entry = f'\n[[bindings]]\nworkspace = {json.dumps(str(work_ws))}\nspace_id = "family"\nread_only = true\n'
        cfg_path.write_text(orig_cfg + dup_entry, encoding="utf-8")
        aligned_read = {
            "workspacePaths": [str(work_ws)],
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": "memory-hub-work_work",
                    "ToolName": "mem_index",
                    "Arguments": {},
                },
            },
        }
        assert _run_gate(aligned_read, gate_args)["decision"] == "deny"
    finally:
        cfg_path.write_text(orig_cfg, encoding="utf-8")

    # 5. --mode profile_curation skips workspacePaths check, enforces server, always force_ask on mem_write
    curate_args = [
        "--memory-home",
        str(sandbox_home.memory_home),
        "--mode",
        "profile_curation",
        "--expected-server",
        "memory-hub-curation_curation",
        "--write-policy",
        "ask_delete_only",
    ]
    unbound_ws = sandbox_home.workspaces["work"].parent / "UnboundCurationWS"
    unbound_ws.mkdir()

    cur_read = {
        "workspacePaths": [str(unbound_ws)],
        "toolCall": {
            "name": "call_mcp_tool",
            "args": {
                "ServerName": "memory-hub-curation_curation",
                "ToolName": "mem_index",
                "Arguments": {},
            },
        },
    }
    assert _run_gate(cur_read, curate_args) == {}

    cur_wrong_srv = {
        "workspacePaths": [str(unbound_ws)],
        "toolCall": {
            "name": "call_mcp_tool",
            "args": {
                "ServerName": "memory-hub-work_work",
                "ToolName": "mem_index",
                "Arguments": {},
            },
        },
    }
    assert _run_gate(cur_wrong_srv, curate_args)["decision"] == "deny"

    cur_write = {
        "workspacePaths": [str(unbound_ws)],
        "toolCall": {
            "name": "call_mcp_tool",
            "args": {
                "ServerName": "memory-hub-curation_curation",
                "ToolName": "mem_write",
                "Arguments": {
                    "action": "update",
                    "id": "user_profile",
                    "summary": "update profile",
                    "evidence": "user confirmed",
                },
            },
        },
    }
    assert _run_gate(cur_write, curate_args)["decision"] == "force_ask"


@pytest.mark.parametrize(
    ("global_ro", "profile_ro", "write_policy", "expect_profile_warn", "expect_policy_warn"),
    [
        (True, True, "ask_all", True, False),
        (True, False, "ask_all", True, False),
        (False, True, "auto", True, True),
        (False, False, "auto", False, True),
        (False, False, "ask_all", False, False),
    ],
)
def test_curate_warns_on_global_and_profile_read_only_gates(
    tmp_path: Path,
    global_ro: bool,
    profile_ro: bool,
    write_policy: str,
    expect_profile_warn: bool,
    expect_policy_warn: bool,
) -> None:
    mem_home = tmp_path / "memory_home"
    ws_work = tmp_path / "ws_work"
    ws_cur = tmp_path / "ws_cur"
    mem_home.mkdir()
    ws_work.mkdir()
    ws_cur.mkdir()

    cfg_text = (
        f"read_only = {'true' if global_ro else 'false'}\n\n"
        f"[profile]\nread_only = {'true' if profile_ro else 'false'}\n\n"
        "[[bindings]]\n"
        f"workspace = {json.dumps(str(ws_work))}\n"
        'space_id = "work"\n'
        "read_only = true\n"
    )
    (mem_home / "config.toml").write_text(cfg_text, encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "memdock.bind",
            "curate",
            "--memory-home",
            str(mem_home),
            "--workspace",
            str(ws_cur),
            "--allowed-spaces",
            "work",
            "--memdock-repo",
            str(REPO_ROOT),
            "--read-only",
            "false",
            "--write-policy",
            write_policy,
            "--lang",
            "zh",
            "--json",
        ],
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    res = json.loads(proc.stdout.decode("utf-8"))
    stderr = proc.stderr.decode("utf-8")

    # config.toml contract remains strictly read-only (untouched by curate)
    assert (mem_home / "config.toml").read_text(encoding="utf-8") == cfg_text
    assert res["profile_writable"] is (not global_ro and not profile_ro)

    if expect_profile_warn:
        assert res["profile_read_only_warning"] is not None
        assert "READ_ONLY" in res["profile_read_only_warning"]
        if global_ro:
            assert "top-level read_only = true" in res["profile_read_only_warning"]
        else:
            assert "top-level read_only = true" not in res["profile_read_only_warning"]
        if profile_ro:
            assert "[profile].read_only = true" in res["profile_read_only_warning"]
        else:
            assert "[profile].read_only = true" not in res["profile_read_only_warning"]
        assert res["next_steps"]
        assert "[WARN]" in stderr
    else:
        assert res["profile_read_only_warning"] is None
        assert res["next_steps"] == []

    if expect_policy_warn:
        assert any("force_ask" in w for w in res["warnings"])
        assert "[WARN]" in stderr
    else:
        assert not any("force_ask" in w for w in res["warnings"])

    if not expect_profile_warn and not expect_policy_warn:
        assert res["warnings"] == []
        assert "[WARN]" not in stderr

    zh_rules = (
        ws_cur / ".agents" / "plugins" / "memory-hub-curation" / "rules" / "AGENTS.md"
    ).read_text(encoding="utf-8")
    assert zh_rules.startswith("# MemDock 画像整理会话规则")

    # Verify non-JSON text mode prints WARN and NEXT lines when blocked
    if global_ro and profile_ro:
        text_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "memdock.bind",
                "curate",
                "--memory-home",
                str(mem_home),
                "--workspace",
                str(ws_cur),
                "--allowed-spaces",
                "work",
                "--read-only",
                "false",
                "--write-policy",
                "ask_all",
            ],
            capture_output=True,
            check=False,
            timeout=15,
        )
        assert text_proc.returncode == 0
        stdout = text_proc.stdout.decode("utf-8")
        assert "WARN:" in stdout
        assert "NEXT:" in stdout
