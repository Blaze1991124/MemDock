"""Tests for multi-client host adapters, .git/info/exclude management, and bind alignment."""

from __future__ import annotations

import json
from pathlib import Path
import tomllib

from memdock.adapters import ensure_git_exclude
from memdock.bind import bind_workspace, verify_bindings


def test_ensure_git_exclude_standard_repo_and_idempotency(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    (ws / ".git" / "info").mkdir(parents=True)
    exclude_path = ws / ".git" / "info" / "exclude"
    exclude_path.write_text("# user rules\n*.log\n", encoding="utf-8")
    gitignore_path = ws / ".gitignore"
    gitignore_path.write_text("node_modules/\n", encoding="utf-8")

    patterns = [".codex/config.toml", ".codex/memdock-rules.md"]
    assert ensure_git_exclude(ws, patterns) is True
    first = exclude_path.read_text(encoding="utf-8")
    assert "*.log" in first
    assert first.count("# >>> memdock managed >>>") == 1
    assert first.count("# <<< memdock managed <<<") == 1
    assert ".codex/config.toml" in first
    assert ".codex/memdock-rules.md" in first

    # Idempotent on repeated calls
    assert ensure_git_exclude(ws, patterns) is True
    second = exclude_path.read_text(encoding="utf-8")
    assert second == first
    assert second.count("# >>> memdock managed >>>") == 1

    # .gitignore must never be modified
    assert gitignore_path.read_text(encoding="utf-8") == "node_modules/\n"

    # Non-git directory safely returns False without creating .git
    non_git = tmp_path / "plain_dir"
    non_git.mkdir()
    assert ensure_git_exclude(non_git, patterns) is False
    assert not (non_git / ".git").exists()


def test_ensure_git_exclude_git_worktree_pointer(tmp_path: Path) -> None:
    # Review Focus #1: .git is a pointer file referencing a worktree gitdir with commondir
    real_git = tmp_path / "real_git"
    wt_gitdir = real_git / "worktrees" / "wt1"
    (real_git / "info").mkdir(parents=True)
    wt_gitdir.mkdir(parents=True)
    (wt_gitdir / "commondir").write_text("../..\n", encoding="utf-8")

    ws = tmp_path / "wt1_workspace"
    ws.mkdir()
    (ws / ".git").write_text("gitdir: ../real_git/worktrees/wt1\n", encoding="utf-8")
    gitignore_path = ws / ".gitignore"
    gitignore_path.write_text("dist/\n", encoding="utf-8")

    assert ensure_git_exclude(ws, [".agents/plugins/memory-hub-demo/"]) is True

    common_exclude = real_git / "info" / "exclude"
    assert common_exclude.is_file()
    content = common_exclude.read_text(encoding="utf-8")
    assert "# >>> memdock managed >>>" in content
    assert ".agents/plugins/memory-hub-demo/" in content
    assert gitignore_path.read_text(encoding="utf-8") == "dist/\n"


def test_codex_adapter_writes_and_merges_config_toml_and_verifies(tmp_path: Path) -> None:
    # Review Focus #2: Preserve existing [mcp_servers.other] when upserting Codex config.toml
    mem_home = tmp_path / "MemoryHome"
    ws = tmp_path / "CodexWorkspace"
    (ws / ".git" / "info").mkdir(parents=True)
    (ws / ".codex").mkdir(parents=True)

    existing_toml = (
        'model = "o3"\n\n'
        "[mcp_servers.other]\n"
        'command = "node"\n'
        'args = ["other-server.js"]\n\n'
        "[mcp_servers.other.env]\n"
        'API_MODE = "local"\n'
    )
    codex_cfg = ws / ".codex" / "config.toml"
    codex_cfg.write_text(existing_toml, encoding="utf-8")

    res = bind_workspace(
        mem_home,
        ws,
        "codex-demo",
        storage_mode="external",
        client="codex",
        read_only=False,
        write_policy="ask_delete_only",
    )
    assert res["client"] == "codex"
    assert res["git_exclude_updated"] is True
    server_name = res["server_name"]

    parsed = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
    # Existing server and top-level keys preserved intact
    assert parsed["model"] == "o3"
    assert parsed["mcp_servers"]["other"]["command"] == "node"
    assert parsed["mcp_servers"]["other"]["args"] == ["other-server.js"]
    assert parsed["mcp_servers"]["other"]["env"] == {"API_MODE": "local"}

    # MemDock server entry present and valid
    srv = parsed["mcp_servers"][server_name]
    assert srv["command"].lower().endswith(("python.exe", "python"))
    assert srv["args"][:2] == ["-m", "memdock.server"]
    assert "--memory-home" in srv["args"]
    assert "--workspace" in srv["args"]
    assert "--write-policy" in srv["args"]
    assert srv["env"] == {"PYTHONUTF8": "1"}

    # Re-running with allow_update is idempotent and still preserves other server
    bind_workspace(
        mem_home,
        ws,
        "codex-demo",
        storage_mode="external",
        client="codex",
        read_only=False,
        write_policy="ask_delete_only",
        allow_update=True,
    )
    parsed2 = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
    assert parsed2["mcp_servers"]["other"]["command"] == "node"
    assert parsed2["mcp_servers"][server_name] == srv

    # Rules file exists and includes private-judgment anti-leak guidance
    rules_path = ws / ".codex" / "memdock-rules.md"
    assert rules_path.is_file()
    rules_text = rules_path.read_text(encoding="utf-8")
    assert "private" in rules_text.lower()
    assert server_name in rules_text

    # .git/info/exclude ignores both Codex files
    exclude_text = (ws / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert ".codex/config.toml" in exclude_text
    assert ".codex/memdock-rules.md" in exclude_text

    # verify_bindings reports aligned
    ver = verify_bindings(mem_home)
    assert ver == {"aligned": True, "bindings_checked": 1, "issues": []}


def test_antigravity_adapter_copies_self_contained_hook_and_verifies(tmp_path: Path) -> None:
    mem_home = tmp_path / "MemoryHome"
    ws = tmp_path / "AgWorkspace"
    (ws / ".git" / "info").mkdir(parents=True)

    res = bind_workspace(
        mem_home,
        ws,
        "ag-demo",
        client="antigravity",
        read_only=False,
        write_policy="ask_delete_only",
    )
    plugin_dir = ws / ".agents" / "plugins" / "memory-hub-ag-demo"
    local_hook = plugin_dir / "hooks" / "mem_write_gate.py"
    assert local_hook.is_file()
    assert "def main(" in local_hook.read_text(encoding="utf-8")

    hooks_json = json.loads((plugin_dir / "hooks.json").read_text(encoding="utf-8"))
    hook_cmd = hooks_json["memory-hub-ag-demo-gate"]["PreToolUse"][0]["hooks"][0]["command"]
    assert str(local_hook) in hook_cmd
    assert "templates" not in hook_cmd

    assert res["git_exclude_updated"] is True
    exclude_text = (ws / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert ".agents/plugins/memory-hub-ag-demo/" in exclude_text

    ver = verify_bindings(mem_home)
    assert ver == {"aligned": True, "bindings_checked": 1, "issues": []}


def test_claude_code_cursor_claude_desktop_and_generic_adapters(tmp_path: Path) -> None:
    mem_home = tmp_path / "MemoryHome"

    # 1. claude-code: merges .mcp.json preserving existing server + writes .memdock-rules.md
    ws_cc = tmp_path / "ClaudeCodeWS"
    (ws_cc / ".git" / "info").mkdir(parents=True)
    (ws_cc / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"existing": {"command": "echo", "args": ["ok"]}}}),
        encoding="utf-8",
    )
    res_cc = bind_workspace(mem_home, ws_cc, "cc-space", client="claude-code", read_only=False)
    mcp_cc = json.loads((ws_cc / ".mcp.json").read_text(encoding="utf-8"))
    assert "existing" in mcp_cc["mcpServers"]
    assert res_cc["server_name"] in mcp_cc["mcpServers"]
    assert (ws_cc / ".memdock-rules.md").is_file()

    # 2. cursor: merges .cursor/mcp.json + writes .cursor/rules/memdock.mdc
    ws_cur = tmp_path / "CursorWS"
    (ws_cur / ".git" / "info").mkdir(parents=True)
    (ws_cur / ".cursor").mkdir(parents=True)
    (ws_cur / ".cursor" / "mcp.json").write_text(
        json.dumps({"mcpServers": {"other_cur": {"command": "node", "args": ["a.js"]}}}),
        encoding="utf-8",
    )
    res_cur = bind_workspace(mem_home, ws_cur, "cur-space", client="cursor", read_only=False)
    mcp_cur = json.loads((ws_cur / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
    assert "other_cur" in mcp_cur["mcpServers"]
    assert res_cur["server_name"] in mcp_cur["mcpServers"]
    assert (ws_cur / ".cursor" / "rules" / "memdock.mdc").is_file()

    # 3. claude-desktop: writes ZERO workspace files, returns valid JSON snippet
    ws_cd = tmp_path / "ClaudeDesktopWS"
    ws_cd.mkdir()
    res_cd = bind_workspace(mem_home, ws_cd, "cd-space", client="claude-desktop", read_only=False)
    assert list(ws_cd.iterdir()) == []
    assert res_cd["snippet"] is not None
    cd_snippet = json.loads(res_cd["snippet"])
    assert res_cd["server_name"] in cd_snippet["mcpServers"]

    # 4. generic: writes ZERO workspace files, returns valid JSON snippet
    ws_gen = tmp_path / "GenericWS"
    ws_gen.mkdir()
    res_gen = bind_workspace(mem_home, ws_gen, "gen-space", client="generic", read_only=False)
    assert list(ws_gen.iterdir()) == []
    assert res_gen["snippet"] is not None
    gen_snippet = json.loads(res_gen["snippet"])
    assert res_gen["server_name"] in gen_snippet["mcpServers"]

    # All 4 spaces verify as aligned!
    ver = verify_bindings(mem_home)
    assert ver == {"aligned": True, "bindings_checked": 4, "issues": []}


def test_in_repo_git_exclude_never_ignores_memory_subdir(tmp_path: Path) -> None:
    mem_home = tmp_path / "MemoryHome"
    ws = tmp_path / "PersonalRepo"
    (ws / ".git" / "info").mkdir(parents=True)

    res = bind_workspace(
        mem_home,
        ws,
        "personal-notes",
        storage_mode="in_repo",
        memory_subdir=".memdock",
        preset="personal-life",
        client="codex",
        read_only=False,
    )
    assert res["storage_mode"] == "in_repo"
    assert res["memory_subdir"] == ".memdock"
    assert (ws / ".memdock" / "L0").is_dir()
    assert (ws / ".memdock" / "L1").is_dir()
    assert (ws / ".memdock" / "L2").is_dir()

    exclude_text = (ws / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert ".codex/config.toml" in exclude_text
    assert ".codex/memdock-rules.md" in exclude_text
    assert ".memdock" not in exclude_text

    ver = verify_bindings(mem_home)
    assert ver == {"aligned": True, "bindings_checked": 1, "issues": []}
