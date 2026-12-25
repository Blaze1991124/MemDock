"""TDD tests for V1.7 M1 PreToolUse hook gate extensions, hub CLI, lossless config, and verify alignment."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib
from typing import Any

import pytest

from conftest import SandboxEnv
from memdock import cli
from memdock.bind import bind_workspace, verify_bindings
from memdock.config import load_config
from memdock.errors import ErrorCode, MemDockError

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


def _run_cli_json(
    argv: list[str],
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, Any]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.strip() else None
    return code, payload


def test_lossless_config_toml_preserves_v17_fields_and_attached_hub_on_init_and_update(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """New-project init and --allow-update preserve [people], [digest], people_access, hub_clients, and dual-server plugin."""
    mem_home = tmp_path / "MemoryHome"
    ws_work = tmp_path / "WorkProj"
    ws_beta = tmp_path / "BetaProj"
    ws_work.mkdir()
    ws_beta.mkdir()

    # Bind work with antigravity and people_access=read_only
    code, res = _run_cli_json(
        [
            "init",
            "--workspace",
            str(ws_work),
            "--space-id",
            "work",
            "--memory-home",
            str(mem_home),
            "--client",
            "antigravity",
            "--people-access",
            "read_only",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    assert res["people_access"] == "read_only"

    # Inject [people] (with allowed_extra_fields) and [digest] sections into config.toml
    cfg_path = mem_home / "config.toml"
    raw_cfg = cfg_path.read_text(encoding="utf-8")
    raw_cfg = raw_cfg.replace(
        "[profile]\nread_only = true\n",
        '[profile]\nread_only = true\n\n[people]\nread_only = false\nallowed_extra_fields = ["tier", "owner"]\n\n[digest]\nread_only = false\n',
    )
    cfg_path.write_text(raw_cfg, encoding="utf-8")

    # Attach read-only hub to work
    att_code, att_res = _run_cli_json(
        [
            "hub",
            "--attach",
            "--workspace",
            str(ws_work),
            "--memory-home",
            str(mem_home),
            "--exclude-spaces",
            "beta",
            "--json",
        ],
        capsys,
    )
    assert att_code == 0
    assert att_res["hub_clients"] == ["antigravity"]

    # 1. Bind a BRAND NEW project (beta) -> must NOT wipe [people], [digest], or work's V1.7 fields
    code_b, _ = _run_cli_json(
        [
            "init",
            "--workspace",
            str(ws_beta),
            "--space-id",
            "beta",
            "--memory-home",
            str(mem_home),
            "--client",
            "codex",
            "--json",
        ],
        capsys,
    )
    assert code_b == 0

    cfg_after_b = load_config(mem_home)
    assert cfg_after_b.people.read_only is False
    assert cfg_after_b.people.allowed_extra_fields == ("tier", "owner")
    assert cfg_after_b.digest.read_only is False
    work_b = cfg_after_b.get_space_binding("work")
    assert work_b.people_access == "read_only"
    assert work_b.hub_clients == ("antigravity",)
    assert work_b.hub_allowed_spaces == ("*",)
    assert work_b.hub_exclude_spaces == ("beta",)

    # 2. Idempotent init fast-path: same --people-access returns already_bound; changing --people-access does NOT short-circuit
    same_code, same_res = _run_cli_json(
        [
            "init",
            "--workspace",
            str(ws_work),
            "--space-id",
            "work",
            "--memory-home",
            str(mem_home),
            "--client",
            "antigravity",
            "--people-access",
            "read_only",
            "--json",
        ],
        capsys,
    )
    assert same_code == 0
    assert same_res["status"] == "already_bound"

    diff_code = cli.main(
        [
            "init",
            "--workspace",
            str(ws_work),
            "--space-id",
            "work",
            "--memory-home",
            str(mem_home),
            "--client",
            "antigravity",
            "--people-access",
            "read_write",
            "--json",
        ]
    )
    capsys.readouterr()
    assert diff_code == 1  # Must not falsely short-circuit to already_bound

    # 3. Re-run init --allow-update on work WITHOUT --people-access -> preserves people_access, hub_clients, rebuilds dual-server plugin
    upd_code, upd_res = _run_cli_json(
        [
            "init",
            "--workspace",
            str(ws_work),
            "--space-id",
            "work",
            "--memory-home",
            str(mem_home),
            "--client",
            "antigravity",
            "--write-policy",
            "ask_all",
            "--allow-update",
            "--json",
        ],
        capsys,
    )
    assert upd_code == 0
    assert upd_res["people_access"] == "read_only"

    cfg_after_upd = load_config(mem_home)
    assert cfg_after_upd.people.read_only is False
    assert cfg_after_upd.people.allowed_extra_fields == ("tier", "owner")
    assert cfg_after_upd.digest.read_only is False
    work_after = cfg_after_upd.get_space_binding("work")
    assert work_after.people_access == "read_only"
    assert work_after.hub_clients == ("antigravity",)
    assert work_after.hub_exclude_spaces == ("beta",)

    plugin_dir = ws_work / ".agents" / "plugins" / "memory-hub-work"
    mcp_cfg = json.loads((plugin_dir / "mcp_config.json").read_text(encoding="utf-8"))
    assert list(mcp_cfg["mcpServers"].keys()) == ["work", "hub"]
    assert "--hub-read-only" in mcp_cfg["mcpServers"]["hub"]["args"]
    hooks_cfg = json.loads((plugin_dir / "hooks.json").read_text(encoding="utf-8"))
    hook_cmd = hooks_cfg["memory-hub-work-gate"]["PreToolUse"][0]["hooks"][0]["command"]
    assert '--allow-read-only-server "memory-hub-work_hub"' in hook_cmd

    ver = verify_bindings(mem_home)
    assert ver == {"aligned": True, "bindings_checked": 2, "issues": []}


def test_standalone_memdock_hub_bootstraps_config_and_rejects_bound_workspace(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Standalone `memdock hub` bootstraps config.toml, generates memory-hub-hub plugin, and rejects bound workspaces."""
    mem_home = tmp_path / "EmptyHome"
    hub_ws = tmp_path / "PersonalHubWS"
    (hub_ws / ".git" / "info").mkdir(parents=True)

    # Dry-run on empty memory_home writes nothing
    dry_code, dry_res = _run_cli_json(
        [
            "hub",
            "--workspace",
            str(hub_ws),
            "--memory-home",
            str(mem_home),
            "--client",
            "antigravity",
            "--dry-run",
            "--json",
        ],
        capsys,
    )
    assert dry_code == 0
    assert dry_res["status"] == "dry_run"
    assert not (mem_home / "config.toml").exists()
    assert not (hub_ws / ".agents").exists()

    # Real run bootstraps config.toml respecting --people-read-only / --digest-read-only
    code, res = _run_cli_json(
        [
            "hub",
            "--workspace",
            str(hub_ws),
            "--memory-home",
            str(mem_home),
            "--client",
            "antigravity",
            "--people-read-only",
            "true",
            "--digest-read-only",
            "false",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    assert res["hub_mode"] == "standalone"
    assert res["config_bootstrapped"] is True
    assert res["server_name"] == "memory-hub-hub_hub"
    assert res["write_policy"] == "ask_all"

    cfg = load_config(mem_home)
    assert cfg.bindings == ()
    assert cfg.read_only is False
    assert cfg.profile.read_only is True
    assert cfg.people.read_only is True
    assert cfg.digest.read_only is False

    # Verify raw TOML places `bindings = []` in root table, not under [digest]/[people]/[profile]
    raw_toml = tomllib.loads((mem_home / "config.toml").read_text(encoding="utf-8"))
    assert raw_toml["bindings"] == []
    assert "bindings" not in raw_toml["profile"]
    assert "bindings" not in raw_toml["people"]
    assert "bindings" not in raw_toml["digest"]

    # Standalone mode rejects --hub-read-only and --allow-hub-write instead of silently ignoring them
    for bad_flag in ("--hub-read-only", "--allow-hub-write"):
        bad_rc = cli.main(
            [
                "hub",
                "--workspace",
                str(hub_ws),
                "--memory-home",
                str(mem_home),
                "--client",
                "antigravity",
                bad_flag,
            ]
        )
        bad_err = capsys.readouterr().err
        assert bad_rc == 1
        assert "INVALID_ARGUMENT" in bad_err

    plugin_dir = hub_ws / ".agents" / "plugins" / "memory-hub-hub"
    assert json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8")) == {
        "name": "memory-hub-hub"
    }
    mcp_cfg = json.loads((plugin_dir / "mcp_config.json").read_text(encoding="utf-8"))
    assert list(mcp_cfg["mcpServers"].keys()) == ["hub"]
    hub_args = mcp_cfg["mcpServers"]["hub"]["args"]
    assert "--mode" in hub_args and hub_args[hub_args.index("--mode") + 1] == "hub"
    assert "--write-policy" in hub_args and hub_args[hub_args.index("--write-policy") + 1] == "ask_all"
    assert "--hub-read-only" not in hub_args

    hooks_cfg = json.loads((plugin_dir / "hooks.json").read_text(encoding="utf-8"))
    hook_cmd = hooks_cfg["memory-hub-hub-gate"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "--mode hub" in hook_cmd
    assert '--expected-server "memory-hub-hub_hub"' in hook_cmd
    assert '--write-policy "ask_all"' in hook_cmd
    assert (plugin_dir / "hooks" / "mem_write_gate.py").is_file()

    rules_text = (plugin_dir / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    assert "<space_id>/" in rules_text
    assert "dream-audit" in rules_text
    assert "active" in rules_text.lower() and "periodic" in rules_text.lower()
    assert "aliases" in rules_text.lower()

    exclude_text = (hub_ws / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert ".agents/plugins/memory-hub-hub/" in exclude_text

    # Bind a regular workspace and verify standalone `memdock hub` rejects it
    proj_ws = tmp_path / "BoundProj"
    proj_ws.mkdir()
    init_code, _ = _run_cli_json(
        [
            "init",
            "--workspace",
            str(proj_ws),
            "--space-id",
            "proj",
            "--memory-home",
            str(mem_home),
            "--client",
            "antigravity",
            "--json",
        ],
        capsys,
    )
    assert init_code == 0

    reject_code = cli.main(
        [
            "hub",
            "--workspace",
            str(proj_ws),
            "--memory-home",
            str(mem_home),
            "--client",
            "antigravity",
        ]
    )
    captured = capsys.readouterr()
    assert reject_code == 1
    assert "--attach" in captured.err


def test_memdock_hub_attach_multi_client_verify_and_rejects_unsupported_clients(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`memdock hub --attach` configures antigravity + codex read-only hub, passes verify, detects drift, and rejects desktop/generic."""
    mem_home = tmp_path / "MemoryHome"
    ws_multi = tmp_path / "MultiProj"
    (ws_multi / ".git" / "info").mkdir(parents=True)
    ws_desktop = tmp_path / "DesktopProj"
    ws_desktop.mkdir()
    ws_generic = tmp_path / "GenericProj"
    ws_generic.mkdir()
    ws_cc = tmp_path / "ClaudeCodeProj"
    (ws_cc / ".git" / "info").mkdir(parents=True)
    ws_cursor = tmp_path / "CursorProj"
    (ws_cursor / ".git" / "info").mkdir(parents=True)

    bind_workspace(
        mem_home,
        ws_multi,
        "alpha",
        clients=["antigravity", "codex"],
        read_only=False,
        write_policy="ask_delete_only",
    )
    bind_workspace(mem_home, ws_desktop, "desk", client="claude-desktop", read_only=False)
    bind_workspace(mem_home, ws_generic, "gen", client="generic", read_only=False)
    bind_workspace(mem_home, ws_cc, "cc", client="claude-code", read_only=False)
    bind_workspace(mem_home, ws_cursor, "cur", client="cursor", read_only=False)

    # Attach to multi-client workspace (omitting --client attaches to all attachable bound clients)
    code, res = _run_cli_json(
        [
            "hub",
            "--attach",
            "--workspace",
            str(ws_multi),
            "--memory-home",
            str(mem_home),
            "--exclude-spaces",
            "gen",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    assert res["hub_mode"] == "attach"
    assert res["hub_read_only"] is True
    assert res["hub_clients"] == ["antigravity", "codex"]

    cfg = load_config(mem_home)
    alpha_b = cfg.get_space_binding("alpha")
    assert alpha_b.hub_clients == ("antigravity", "codex")
    assert alpha_b.hub_allowed_spaces == ("*",)
    assert alpha_b.hub_exclude_spaces == ("gen",)

    # Antigravity dual-server plugin checks
    ag_dir = ws_multi / ".agents" / "plugins" / "memory-hub-alpha"
    ag_mcp = json.loads((ag_dir / "mcp_config.json").read_text(encoding="utf-8"))
    assert list(ag_mcp["mcpServers"].keys()) == ["alpha", "hub"]
    ag_hub_args = ag_mcp["mcpServers"]["hub"]["args"]
    assert "--mode" in ag_hub_args and ag_hub_args[ag_hub_args.index("--mode") + 1] == "hub"
    assert "--hub-read-only" in ag_hub_args
    assert "--write-policy" not in ag_hub_args
    assert "--exclude-spaces" in ag_hub_args and ag_hub_args[ag_hub_args.index("--exclude-spaces") + 1] == "gen"
    ag_hooks_path = ag_dir / "hooks.json"
    ag_hooks_text = ag_hooks_path.read_text(encoding="utf-8")
    ag_hooks_parsed = json.loads(ag_hooks_text)
    ag_hook_cmd = ag_hooks_parsed["memory-hub-alpha-gate"]["PreToolUse"][0]["hooks"][0]["command"]
    assert '--allow-read-only-server "memory-hub-alpha_hub"' in ag_hook_cmd

    # Codex dual-server config.toml checks
    codex_cfg_path = ws_multi / ".codex" / "config.toml"
    codex_parsed = tomllib.loads(codex_cfg_path.read_text(encoding="utf-8"))
    assert "memdock-alpha" in codex_parsed["mcp_servers"]
    assert "memdock-hub" in codex_parsed["mcp_servers"]
    codex_hub_args = codex_parsed["mcp_servers"]["memdock-hub"]["args"]
    assert "--mode" in codex_hub_args and "--hub-read-only" in codex_hub_args
    assert "--write-policy" not in codex_hub_args

    # Also attach to claude-code and cursor explicitly
    cc_code, _ = _run_cli_json(
        ["hub", "--attach", "--workspace", str(ws_cc), "--client", "claude-code", "--memory-home", str(mem_home), "--json"],
        capsys,
    )
    assert cc_code == 0
    assert "memdock-hub" in json.loads((ws_cc / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]

    cur_code, _ = _run_cli_json(
        ["hub", "--attach", "--workspace", str(ws_cursor), "--client", "cursor", "--memory-home", str(mem_home), "--json"],
        capsys,
    )
    assert cur_code == 0
    assert "memdock-hub" in json.loads((ws_cursor / ".cursor" / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]

    # Full verify passes
    ver = verify_bindings(mem_home)
    assert ver == {"aligned": True, "bindings_checked": 5, "issues": []}

    # Tamper Antigravity hooks.json -> verify catches missing --allow-read-only-server
    ag_hooks_path.write_text(
        ag_hooks_text.replace(' --allow-read-only-server \\"memory-hub-alpha_hub\\"', ""),
        encoding="utf-8",
    )
    ver_bad_hook = verify_bindings(mem_home)
    assert ver_bad_hook["aligned"] is False
    assert any("allow_read_only_server" in i["issue"] for i in ver_bad_hook["issues"])

    # Tamper Antigravity hooks.json -> verify catches rogue extra --allow-read-only-server
    ag_hooks_path.write_text(
        ag_hooks_text.replace(
            ' --allow-read-only-server \\"memory-hub-alpha_hub\\"',
            ' --allow-read-only-server \\"memory-hub-alpha_hub\\" --allow-read-only-server \\"rogue_srv\\"',
        ),
        encoding="utf-8",
    )
    ver_rogue_hook = verify_bindings(mem_home)
    assert ver_rogue_hook["aligned"] is False
    assert any(i["issue"] == "hook_allow_read_only_server_mismatch" for i in ver_rogue_hook["issues"])
    ag_hooks_path.write_text(ag_hooks_text, encoding="utf-8")

    # Tamper Antigravity hub mcp_config.json -> dangling trailing --allowed-spaces fails verify
    ag_mcp_path = ag_dir / "mcp_config.json"
    orig_ag_mcp_text = ag_mcp_path.read_text(encoding="utf-8")
    tampered_ag_mcp = json.loads(orig_ag_mcp_text)
    hub_args = tampered_ag_mcp["mcpServers"]["hub"]["args"]
    as_idx = hub_args.index("--allowed-spaces")
    del hub_args[as_idx : as_idx + 2]
    hub_args.append("--allowed-spaces")
    ag_mcp_path.write_text(json.dumps(tampered_ag_mcp, indent=2), encoding="utf-8")
    ver_dangling_as = verify_bindings(mem_home)
    assert ver_dangling_as["aligned"] is False
    assert any(i["issue"] == "hub_allowed_spaces_mismatch" for i in ver_dangling_as["issues"])
    ag_mcp_path.write_text(orig_ag_mcp_text, encoding="utf-8")

    # Tamper Codex memdock-hub args (remove --hub-read-only) -> verify catches drift
    orig_codex_text = codex_cfg_path.read_text(encoding="utf-8")
    codex_cfg_path.write_text(orig_codex_text.replace('  "--hub-read-only",\n', ""), encoding="utf-8")
    ver_bad_codex = verify_bindings(mem_home)
    assert ver_bad_codex["aligned"] is False
    assert any("hub_read_only" in i["issue"] for i in ver_bad_codex["issues"])
    codex_cfg_path.write_text(orig_codex_text, encoding="utf-8")

    # Reject claude-desktop and generic
    for bad_ws in (ws_desktop, ws_generic):
        rc = cli.main(["hub", "--attach", "--workspace", str(bad_ws), "--memory-home", str(mem_home)])
        err = capsys.readouterr().err
        assert rc == 1
        assert "INVALID_ARGUMENT" in err


def test_attach_hub_rolls_back_config_on_adapter_failure_and_rejects_hub_space_id(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Adapter failure during --attach rolls back config.toml cleanly, and space_id='hub' fails before writing config.toml."""
    mem_home = tmp_path / "MemoryHome"
    ws_broken = tmp_path / "BrokenAgProj"
    ws_broken.mkdir()
    ws_hub_id = tmp_path / "HubSpaceProj"
    ws_hub_id.mkdir()

    bind_workspace(mem_home, ws_broken, "work", client="antigravity", read_only=False)
    bind_workspace(mem_home, ws_hub_id, "hub", client="antigravity", read_only=False)

    cfg_path = mem_home / "config.toml"
    before_bytes = cfg_path.read_bytes()

    # 1. Antigravity space_id == 'hub' collision rejected before touching config.toml (both dry-run and real)
    for extra in (["--dry-run"], []):
        rc_hub = cli.main(
            [
                "hub",
                "--attach",
                "--workspace",
                str(ws_hub_id),
                "--memory-home",
                str(mem_home),
                *extra,
            ]
        )
        err_hub = capsys.readouterr().err
        assert rc_hub == 1
        assert "INVALID_ARGUMENT" in err_hub
        assert cfg_path.read_bytes() == before_bytes

    # 2. Adapter failure (missing mcp_config.json) rolls back config.toml to exact prior bytes
    broken_mcp = ws_broken / ".agents" / "plugins" / "memory-hub-work" / "mcp_config.json"
    broken_mcp.unlink()

    rc_fail = cli.main(
        [
            "hub",
            "--attach",
            "--workspace",
            str(ws_broken),
            "--memory-home",
            str(mem_home),
        ]
    )
    err_fail = capsys.readouterr().err
    assert rc_fail == 1
    assert "SPACE_UNBOUND" in err_fail
    assert cfg_path.read_bytes() == before_bytes
    assert load_config(mem_home).get_space_binding("work").hub_clients == ()


def test_memdock_hub_global_snippet_defaults_read_only_and_dry_run(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`memdock hub --global-snippet` defaults to --hub-read-only, supports --allow-hub-write, and --dry-run creates no config.toml."""
    mem_home = tmp_path / "GlobalHome"
    dummy_ws = tmp_path / "SomeWS"
    dummy_ws.mkdir()

    # 1. --dry-run creates no config.toml and defaults to --hub-read-only
    dry_code, dry_res = _run_cli_json(
        [
            "hub",
            "--global-snippet",
            "--memory-home",
            str(mem_home),
            "--client",
            "claude-desktop",
            "--dry-run",
            "--json",
        ],
        capsys,
    )
    assert dry_code == 0
    assert dry_res["status"] == "dry_run"
    assert dry_res["hub_read_only"] is True
    assert dry_res["config_bootstrapped"] is False
    assert not (mem_home / "config.toml").exists()
    snippet_obj = json.loads(dry_res["snippet"])
    hub_args = snippet_obj["mcpServers"]["memdock-hub"]["args"]
    assert "--hub-read-only" in hub_args
    assert "--write-policy" not in hub_args

    # 2. Normal --global-snippet bootstraps minimal config.toml, emits security guidance
    code, res = _run_cli_json(
        [
            "hub",
            "--global-snippet",
            "--memory-home",
            str(mem_home),
            "--client",
            "generic",
            "--exclude-spaces",
            "sensitive",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    assert res["hub_read_only"] is True
    assert res["config_bootstrapped"] is True
    assert (mem_home / "config.toml").is_file()
    assert res["security_notes"]
    assert "--exclude-spaces" in res["snippet"]

    # 3. --allow-hub-write with --client codex emits TOML with --write-policy and no --hub-read-only
    w_code, w_res = _run_cli_json(
        [
            "hub",
            "--global-snippet",
            "--memory-home",
            str(mem_home),
            "--client",
            "codex",
            "--allow-hub-write",
            "--write-policy",
            "ask_all",
            "--json",
        ],
        capsys,
    )
    assert w_code == 0
    assert w_res["hub_read_only"] is False
    assert w_res["snippet_format"] == "toml"
    parsed_toml = tomllib.loads(w_res["snippet"])
    codex_args = parsed_toml["mcp_servers"]["memdock-hub"]["args"]
    assert "--write-policy" in codex_args and codex_args[codex_args.index("--write-policy") + 1] == "ask_all"
    assert "--hub-read-only" not in codex_args

    # 4. Passing --workspace with --global-snippet is rejected
    bad_code = cli.main(
        [
            "hub",
            "--global-snippet",
            "--workspace",
            str(dummy_ws),
            "--memory-home",
            str(mem_home),
        ]
    )
    capsys.readouterr()
    assert bad_code == 1


def test_reserved_space_ids_rejected_and_derived_slug_avoids_reserved_names(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """_derive_space_id avoids reserved names (people -> people-2), explicit reserved names are rejected, and hub-plugin templates are valid."""
    mem_home = tmp_path / "MemoryHome"
    people_dir = tmp_path / "people"
    people_dir.mkdir()
    other_dir = tmp_path / "other"
    other_dir.mkdir()

    # Folder named `people` derives `people-2`
    code, res = _run_cli_json(
        [
            "init",
            "--workspace",
            str(people_dir),
            "--memory-home",
            str(mem_home),
            "--client",
            "generic",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    assert res["space_id"] == "people-2"

    # Explicit reserved space_id rejected in both CLI and bind_workspace
    for reserved in ("private", "people", "digest", "profile"):
        with pytest.raises(MemDockError) as exc_info:
            bind_workspace(mem_home, other_dir, reserved, client="generic")
        assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT

    rc = cli.main(
        [
            "init",
            "--workspace",
            str(other_dir),
            "--space-id",
            "people",
            "--memory-home",
            str(mem_home),
            "--client",
            "generic",
        ]
    )
    err = capsys.readouterr().err
    assert rc == 1
    assert "INVALID_ARGUMENT" in err

    # Reference templates under templates/hub-plugin/ exist, parse cleanly, UTF-8 no-BOM, no CJK
    hub_tpl_dir = REPO_ROOT / "templates" / "hub-plugin"
    expected_tpls = [
        hub_tpl_dir / "plugin.json",
        hub_tpl_dir / "mcp_config.json",
        hub_tpl_dir / "hooks.json",
        hub_tpl_dir / "rules" / "AGENTS.md",
    ]
    cjk_re = re.compile(r"[\u4e00-\u9fff]")
    for p in expected_tpls:
        assert p.is_file(), f"Missing template: {p}"
        raw = p.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf")
        text = raw.decode("utf-8")
        assert "--host-approval-verified" not in text
        assert cjk_re.search(text) is None

    assert json.loads((hub_tpl_dir / "plugin.json").read_text(encoding="utf-8")) == {
        "name": "memory-hub-hub"
    }
    hub_mcp = json.loads((hub_tpl_dir / "mcp_config.json").read_text(encoding="utf-8"))
    assert list(hub_mcp["mcpServers"].keys()) == ["hub"]
    assert "--mode" in hub_mcp["mcpServers"]["hub"]["args"]
    hub_hooks = json.loads((hub_tpl_dir / "hooks.json").read_text(encoding="utf-8"))
    hook_cmd = hub_hooks["memory-hub-hub-gate"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "--mode hub" in hook_cmd
    assert '--expected-server "memory-hub-hub_hub"' in hook_cmd
    hub_rules = (hub_tpl_dir / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    assert "dream-audit" in hub_rules
    assert "<space_id>/" in hub_rules
