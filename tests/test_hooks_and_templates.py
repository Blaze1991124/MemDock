"""TDD tests for Task 7: PreToolUse hook, templates, work L0 guard, and benchmark."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib
from typing import Any

import pytest

from memdock.config import load_config
from memdock.errors import ErrorCode, MemDockError
from memdock.index import ScanIndexBackend
from memdock.writer import MemoryWriter
from conftest import SandboxEnv

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "templates"
HOOK_SCRIPT = TEMPLATES_DIR / "workspace-plugin" / "hooks" / "mem_write_gate.py"
GUARD_SCRIPT = TEMPLATES_DIR / "guards" / "work_l0_guard.py"


def _run_hook(stdin_text: str) -> tuple[int, dict[str, Any], str]:
    result = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=stdin_text,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    payload = json.loads(result.stdout)
    return result.returncode, payload, result.stderr


def _run_guard(
    space_id: str,
    space_root: Path,
    card_path: Path,
    action: str = "update",
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(GUARD_SCRIPT),
            "--space-id",
            space_id,
            "--space-root",
            str(space_root),
            "--card",
            str(card_path),
            "--action",
            action,
        ],
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )


def test_pretooluse_hook_outputs_valid_protojson_force_ask() -> None:
    """Hook enforces strict protojson force_ask for mem_write and {} otherwise."""
    # Verify hook script uses stdlib imports only.
    source = HOOK_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in sys.stdlib_module_names
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            assert node.module.split(".")[0] in sys.stdlib_module_names

    # 1. Direct MCP mem_write call (with replace preview).
    direct_payload = {
        "cwd": "C:/projects/demo-work",
        "workspacePaths": ["C:/projects/demo-work"],
        "hookEventName": "PreToolUse",
        "toolCall": {
            "id": "toolu_1",
            "name": "mem_write",
            "args": {
                "action": "update",
                "id": "m_014",
                "base_version": "v_1234567890ab",
                "changes": {
                    "replace": {
                        "before": "每周四 17:00",
                        "after": "每周五 17:00",
                    }
                },
                "summary": "周报提交时间调整为周五",
                "evidence": "用户本轮明确指示",
            },
        },
    }
    code, out, _ = _run_hook(json.dumps(direct_payload, ensure_ascii=False))
    assert code == 0
    assert set(out.keys()) == {"decision", "reason"}
    assert out["decision"] == "force_ask"
    assert "demo-work" in out["reason"]
    assert "update" in out["reason"]
    assert "m_014" in out["reason"]
    assert "周报提交时间调整为周五" in out["reason"]
    assert "用户本轮明确指示" in out["reason"]
    assert "每周四 17:00" in out["reason"]
    assert "每周五 17:00" in out["reason"]
    assert "->" in out["reason"]

    # 2. Namespaced direct MCP mem_write call variants (_mem_write and :mem_write).
    for tool_name in ("mcp_memory_hub_mem_write", "memory-hub:mem_write"):
        variant = {
            "cwd": "C:/projects/demo-work",
            "toolCall": {
                "name": tool_name,
                "args": {
                    "action": "delete",
                    "id": "m_099",
                    "base_version": "v_abcdef123456",
                    "summary": "删除过期草稿",
                    "evidence": "用户确认删除",
                },
            },
        }
        code, out, _ = _run_hook(json.dumps(variant, ensure_ascii=False))
        assert code == 0
        assert set(out.keys()) == {"decision", "reason"}
        assert out["decision"] == "force_ask"
        assert "m_099" in out["reason"]

    # 3. Lazy MCP wrapper call_mcp_tool(ToolName="mem_write") with large body truncation.
    lazy_payload = {
        "cwd": "C:/projects/demo-family",
        "toolCall": {
            "id": "toolu_2",
            "name": "call_mcp_tool",
            "args": {
                "ServerName": "memory-hub",
                "ToolName": "mem_write",
                "Arguments": {
                    "action": "create",
                    "layer": "L1",
                    "changes": {
                        "title": "新规范标题",
                        "body": "长内容" * 500,
                    },
                    "summary": "记录家庭新规范",
                    "evidence": "用户要求记住",
                },
            },
        },
    }
    code, out, _ = _run_hook(json.dumps(lazy_payload, ensure_ascii=False))
    assert code == 0
    assert set(out.keys()) == {"decision", "reason"}
    assert out["decision"] == "force_ask"
    assert "demo-family" in out["reason"]
    assert "create" in out["reason"]
    assert "L1" in out["reason"]
    assert "记录家庭新规范" in out["reason"]
    assert "用户要求记住" in out["reason"]
    assert "title" in out["reason"]
    assert len(out["reason"]) < 1200

    # 4. Non-mem_write calls return empty object {}.
    non_write_calls = [
        {"toolCall": {"name": "mem_index", "args": {"query": "周报"}}},
        {"toolCall": {"name": "mem_read", "args": {"id": "m_014"}}},
        {
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": "memory-hub",
                    "ToolName": "mem_index",
                    "Arguments": {},
                },
            }
        },
        {
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": "memory-hub",
                    "ToolName": "mem_read",
                    "Arguments": {"id": "m_014"},
                },
            }
        },
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "dir"}}},
    ]
    for payload in non_write_calls:
        code, out, _ = _run_hook(json.dumps(payload, ensure_ascii=False))
        assert code == 0
        assert out == {}

    # 5. Malformed stdin JSON fails safe to force_ask with strict protojson keys.
    for bad_input in ("{not valid json", "", "[]"):
        code, out, _ = _run_hook(bad_input)
        assert code == 0
        assert set(out.keys()) == {"decision", "reason"}
        assert out["decision"] == "force_ask"
        assert "unable to parse" in out["reason"].lower()

    # 6. Lazy mem_write with malformed Arguments still forces ask safely.
    bad_args_payload = {
        "cwd": "C:/projects/demo-work",
        "toolCall": {
            "name": "call_mcp_tool",
            "args": {
                "ServerName": "memory-hub",
                "ToolName": "mem_write",
                "Arguments": "not-a-dict",
            },
        },
    }
    code, out, _ = _run_hook(json.dumps(bad_args_payload))
    assert code == 0
    assert set(out.keys()) == {"decision", "reason"}
    assert out["decision"] == "force_ask"

    # 7. call_mcp_tool with non-dict args fails safe to force_ask.
    for non_dict_args in ("not-a-dict", None):
        malformed_wrapper = {
            "cwd": "C:/projects/demo-work",
            "toolCall": {
                "name": "call_mcp_tool",
                "args": non_dict_args,
            },
        }
        code, out, _ = _run_hook(json.dumps(malformed_wrapper))
        assert code == 0
        assert set(out.keys()) == {"decision", "reason"}
        assert out["decision"] == "force_ask"
        assert "call_mcp_tool args" in out["reason"]


def test_work_l0_guard_enforces_todos_and_warns_budget(sandbox_home: SandboxEnv) -> None:
    """work_l0_guard enforces L0 invariants, emits soft warnings, and integrates with MemoryWriter."""
    work_root = sandbox_home.spaces["work"]

    # Non-L0 card and delete action exit 0 immediately.
    l1_card = sandbox_home.write_card(
        "work",
        "L1/fact.md",
        {"id": "m_l1", "title": "Fact", "validity": "current", "updated": "2026-12-20"},
        "## 当前待办\n- [ ] 不检查非 L0\n",
    )
    assert _run_guard("work", work_root, l1_card, "update").returncode == 0
    assert _run_guard("work", work_root, work_root / "L0_Active" / "missing.md", "delete").returncode == 0

    # Valid L0_Active card with 3 valid todos passes cleanly with no WARN.
    valid_card = sandbox_home.write_card(
        "work",
        "L0_Active/proj_valid.md",
        {
            "id": "m_l0_ok",
            "title": "Valid L0",
            "lifecycle": "active",
            "business_fact_as_of": "2026-12-18",
            "updated": "2026-12-20",
        },
        (
            "## 当前状态\n正常推进中。\n\n"
            "## 当前待办\n"
            "- [ ] 确认接口字段｜负责人A｜2026-12-22\n"
            "- [ ] 完成联调测试 | 负责人B | 2026-12-24\n"
            "- [ ] 准备上线清单｜负责人C｜2026-12-28\n"
            "- [x] 已完成历史项\n"
        ),
    )
    res_ok = _run_guard("work", work_root, valid_card, "update")
    assert res_ok.returncode == 0
    assert "[WARN]" not in res_ok.stderr

    # 4 open todos in L0_Active -> exit 2.
    four_todos = sandbox_home.write_card(
        "work",
        "L0_Active/proj_4todos.md",
        {"id": "m_l0_4", "title": "Too Many Todos", "lifecycle": "active", "updated": "2026-12-20"},
        (
            "## 当前待办\n"
            "- [ ] 任务1｜负责人｜2026-12-21\n"
            "- [ ] 任务2｜负责人｜2026-12-22\n"
            "- [ ] 任务3｜负责人｜2026-12-23\n"
            "- [ ] 任务4｜负责人｜2026-12-24\n"
        ),
    )
    res_4 = _run_guard("work", work_root, four_todos, "update")
    assert res_4.returncode == 2
    assert "[ERROR]" in res_4.stderr

    # Malformed todo missing 2 separators -> exit 2.
    bad_sep = sandbox_home.write_card(
        "work",
        "L0_Active/proj_bad_sep.md",
        {"id": "m_l0_sep", "title": "Bad Todo Format", "lifecycle": "active", "updated": "2026-12-20"},
        "## 当前待办\n- [ ] 缺少分隔符｜只有一栏\n",
    )
    res_sep = _run_guard("work", work_root, bad_sep, "update")
    assert res_sep.returncode == 2
    assert "[ERROR]" in res_sep.stderr

    # Closed lifecycle in L0_Active -> exit 2.
    closed_in_active = sandbox_home.write_card(
        "work",
        "L0_Active/proj_closed_lifecycle.md",
        {"id": "m_l0_cl", "title": "Closed In Active", "lifecycle": "closed", "updated": "2026-12-20"},
        "## 当前待办\n无\n",
    )
    res_cl = _run_guard("work", work_root, closed_in_active, "update")
    assert res_cl.returncode == 2
    assert "[ERROR]" in res_cl.stderr

    # Open todo in L0_Closed -> exit 2; checked-only in L0_Closed -> exit 0.
    open_in_closed = sandbox_home.write_card(
        "work",
        "L0_Closed/proj_open_closed.md",
        {"id": "m_l0_oc", "title": "Open In Closed", "lifecycle": "closed", "updated": "2026-12-20"},
        "## 当前待办\n- [ ] 遗留未关闭｜负责人｜2026-12-21\n",
    )
    res_oc = _run_guard("work", work_root, open_in_closed, "update")
    assert res_oc.returncode == 2
    assert "[ERROR]" in res_oc.stderr

    clean_closed = sandbox_home.write_card(
        "work",
        "L0_Closed/proj_clean_closed.md",
        {"id": "m_l0_cc", "title": "Clean Closed", "lifecycle": "closed", "updated": "2026-12-20"},
        "## 当前待办\n- [x] 全部已关闭\n",
    )
    assert _run_guard("work", work_root, clean_closed, "update").returncode == 0

    # Soft warning: card > 15KB -> exit 0 with [WARN].
    big_card = sandbox_home.write_card(
        "work",
        "L0_Active/proj_big.md",
        {"id": "m_l0_big", "title": "Big Card", "lifecycle": "active", "updated": "2026-12-20"},
        "## 当前状态\n简短。\n\n## 背景\n" + ("数据" * 8000) + "\n",
    )
    res_big = _run_guard("work", work_root, big_card, "update")
    assert res_big.returncode == 0
    assert "[WARN]" in res_big.stderr

    # Soft warning: ## 当前状态 > 5KB -> exit 0 with [WARN].
    big_status = sandbox_home.write_card(
        "work",
        "L0_Active/proj_big_status.md",
        {"id": "m_l0_bs", "title": "Big Status", "lifecycle": "active", "updated": "2026-12-20"},
        "## 当前状态\n" + ("状态" * 3000) + "\n\n## 当前待办\n无\n",
    )
    res_bs = _run_guard("work", work_root, big_status, "update")
    assert res_bs.returncode == 0
    assert "[WARN]" in res_bs.stderr

    # Soft warning: same-day business_fact_as_of == updated with no-progress review line -> exit 0 with [WARN].
    stale_refresh = sandbox_home.write_card(
        "work",
        "L0_Active/proj_stale.md",
        {
            "id": "m_l0_st",
            "title": "Stale Refresh",
            "lifecycle": "active",
            "business_fact_as_of": "2026-12-20",
            "updated": "2026-12-20",
        },
        "## 当前状态\n等待外部反馈。\n\n## 资料复核记录\n- 2026-12-20 复核：暂无新进展。\n",
    )
    res_st = _run_guard("work", work_root, stale_refresh, "update")
    assert res_st.returncode == 0
    assert "[WARN]" in res_st.stderr

    # Integration with MemoryWriter using guard_command (separate clean work dir).
    work_active_dir = work_root / "L0_Active"
    work_closed_dir = work_root / "L0_Closed"
    work_active_dir.mkdir(exist_ok=True)
    work_closed_dir.mkdir(exist_ok=True)
    for bad_file in work_active_dir.glob("*.md"):
        bad_file.unlink()
    for bad_file in work_closed_dir.glob("*.md"):
        bad_file.unlink()

    bindings = sandbox_home.default_bindings(work_read_only=False)
    bindings[0]["guard_command"] = [sys.executable, str(GUARD_SCRIPT)]
    bindings[0]["guard_timeout_seconds"] = 10
    sandbox_home.write_config(bindings, read_only=False, profile_read_only=True)

    cfg = load_config(sandbox_home.memory_home)
    writer = MemoryWriter(
        cfg,
        ScanIndexBackend(sandbox_home.memory_home),
        host_approval_verified=True,
    )

    created = writer.write_card(
        "work",
        "create",
        layer="L0",
        changes={
            "title": "Guard Integration",
            "lifecycle": "active",
            "body": "## 当前状态\n进行中。\n\n## 当前待办\n- [ ] 步骤一｜负责人｜2026-12-25\n",
        },
        summary="创建测试 L0 卡",
        evidence="测试验证",
    )
    card_id = created["id"]
    orig_version = created["version"]

    # Violating update (4 open todos) must fail GUARD_FAILED and roll back cleanly.
    with pytest.raises(MemDockError) as exc_info:
        writer.write_card(
            "work",
            "update",
            card_id=card_id,
            base_version=orig_version,
            changes={
                "body": (
                    "## 当前状态\n进行中。\n\n## 当前待办\n"
                    "- [ ] 项1｜A｜2026-12-25\n"
                    "- [ ] 项2｜A｜2026-12-25\n"
                    "- [ ] 项3｜A｜2026-12-25\n"
                    "- [ ] 项4｜A｜2026-12-25\n"
                )
            },
            summary="写入超限待办",
            evidence="测试拦截",
        )
    assert exc_info.value.code == ErrorCode.GUARD_FAILED
    resolved = ScanIndexBackend(sandbox_home.memory_home).resolve("work", card_id)
    assert resolved is not None
    assert resolved.version == orig_version
    assert resolved.managed_dir == "L0_Active"

    # Closing while open todo remains must fail GUARD_FAILED and roll back to L0_Active.
    with pytest.raises(MemDockError) as exc_close:
        writer.write_card(
            "work",
            "update",
            card_id=card_id,
            base_version=orig_version,
            changes={"lifecycle": "closed"},
            summary="尝试带待办关单",
            evidence="测试拦截",
        )
    assert exc_close.value.code == ErrorCode.GUARD_FAILED
    resolved_after_close = ScanIndexBackend(sandbox_home.memory_home).resolve("work", card_id)
    assert resolved_after_close is not None
    assert resolved_after_close.version == orig_version
    assert resolved_after_close.managed_dir == "L0_Active"


def test_templates_valid_json_and_toml() -> None:
    """All JSON/TOML templates parse cleanly, default read_only=true, and omit host approval flag."""
    expected_files = [
        TEMPLATES_DIR / "config.example.toml",
        TEMPLATES_DIR / "workspace-plugin" / "plugin.json",
        TEMPLATES_DIR / "workspace-plugin" / "mcp_config.json",
        TEMPLATES_DIR / "workspace-plugin" / "hooks.json",
        TEMPLATES_DIR / "workspace-plugin" / "hooks" / "mem_write_gate.py",
        TEMPLATES_DIR / "workspace-plugin" / "rules" / "AGENTS.md",
        TEMPLATES_DIR / "curation-plugin" / "plugin.json",
        TEMPLATES_DIR / "curation-plugin" / "mcp_config.json",
        TEMPLATES_DIR / "curation-plugin" / "hooks.json",
        TEMPLATES_DIR / "curation-plugin" / "rules" / "AGENTS.md",
        TEMPLATES_DIR / "hub-plugin" / "plugin.json",
        TEMPLATES_DIR / "hub-plugin" / "mcp_config.json",
        TEMPLATES_DIR / "hub-plugin" / "hooks.json",
        TEMPLATES_DIR / "hub-plugin" / "rules" / "AGENTS.md",
        TEMPLATES_DIR / "guards" / "work_l0_guard.py",
    ]
    for path in expected_files:
        assert path.is_file(), f"Missing template file: {path}"
        raw = path.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"BOM found in {path}"
        text = raw.decode("utf-8")
        assert "--host-approval-verified" not in text, f"Unexpected flag in {path}"
        assert ("156" + "80") not in text, f"User-specific path leaked in {path}"

    # Parse every JSON file under templates/.
    json_files = sorted(TEMPLATES_DIR.rglob("*.json"))
    assert len(json_files) >= 9
    parsed_json: dict[Path, Any] = {}
    for jf in json_files:
        parsed_json[jf] = json.loads(jf.read_text(encoding="utf-8"))

    # Parse every TOML file under templates/.
    toml_files = sorted(TEMPLATES_DIR.rglob("*.toml"))
    assert toml_files == [TEMPLATES_DIR / "config.example.toml"]
    cfg_raw = (TEMPLATES_DIR / "config.example.toml").read_text(encoding="utf-8")
    cfg_data = tomllib.loads(cfg_raw)
    assert cfg_data["read_only"] is True
    assert cfg_data["profile"]["read_only"] is True
    assert cfg_data["people"]["read_only"] is True
    assert cfg_data["digest"]["read_only"] is True
    bindings = cfg_data["bindings"]
    assert [b["space_id"] for b in bindings] == ["work", "family", "investing"]
    for b in bindings:
        assert b["read_only"] is True
        assert "<" in b["workspace"] and ">" in b["workspace"]
        assert b["storage_mode"] in {"external", "in_repo"}
        assert "preset" in b
        assert "client" in b
    assert any(b.get("storage_mode") == "in_repo" and b.get("memory_subdir") == ".memdock" for b in bindings)
    for option_name in ("allowed_extra_fields", "guard_command", "guard_timeout_seconds"):
        assert option_name in cfg_raw

    # Workspace plugin checks (unique per-space plugin & MCP server name prevent Antigravity global namespace collision).
    ws_dir = TEMPLATES_DIR / "workspace-plugin"
    assert parsed_json[ws_dir / "plugin.json"] == {"name": "memory-hub-<SPACE_ID>"}
    ws_mcp = parsed_json[ws_dir / "mcp_config.json"]["mcpServers"]["<SPACE_ID>"]
    assert "<MEMDOCK_REPO_PATH>" in ws_mcp["command"]
    assert "python.exe" in ws_mcp["command"]
    assert ws_mcp["args"][:2] == ["-m", "memdock.server"]
    assert ws_mcp["env"] == {"PYTHONUTF8": "1"}
    assert "<MEMORY_HOME>" in ws_mcp["args"]
    assert "<WORKSPACE_ROOT>" in ws_mcp["args"]
    assert "--host-approval-verified" not in ws_mcp["args"]
    assert "--write-policy" not in ws_mcp["args"]

    ws_hooks = parsed_json[ws_dir / "hooks.json"]
    pre_tool = ws_hooks["memory-hub-<SPACE_ID>-gate"]["PreToolUse"][0]
    assert pre_tool["matcher"] == "call_mcp_tool|mem_index|mem_read|mem_write|.*mem_(index|read|write)"
    assert "<MEMDOCK_REPO_PATH>" in pre_tool["hooks"][0]["command"]
    assert "mem_write_gate.py" in pre_tool["hooks"][0]["command"]
    assert '--expected-space "<SPACE_ID>"' in pre_tool["hooks"][0]["command"]
    assert '--expected-server "memory-hub-<SPACE_ID>_<SPACE_ID>"' in pre_tool["hooks"][0]["command"]
    assert '--write-policy "ask_all"' in pre_tool["hooks"][0]["command"]
    assert pre_tool["hooks"][0]["timeout"] == 10

    cjk_re = re.compile(r"[\u4e00-\u9fff]")
    ws_rules = (ws_dir / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    assert cjk_re.search(ws_rules) is None
    for idx in range(1, 12):
        assert f"{idx}." in ws_rules
    assert "diff" in ws_rules.lower()
    assert "Card Authoring Conventions" in ws_rules
    assert "SECRET_DETECTED" in ws_rules

    # Curation plugin checks.
    cur_dir = TEMPLATES_DIR / "curation-plugin"
    assert parsed_json[cur_dir / "plugin.json"] == {"name": "memory-hub-curation"}
    cur_mcp = parsed_json[cur_dir / "mcp_config.json"]["mcpServers"]["curation"]
    assert "<MEMDOCK_REPO_PATH>" in cur_mcp["command"]
    assert "python.exe" in cur_mcp["command"]
    assert cur_mcp["args"][:2] == ["-m", "memdock.server"]
    assert cur_mcp["env"] == {"PYTHONUTF8": "1"}
    assert "profile_curation" in cur_mcp["args"]
    assert "--allowed-spaces" in cur_mcp["args"]
    assert "<SPACE_1,SPACE_2>" in cur_mcp["args"]
    assert "<MEMORY_HOME>" in cur_mcp["args"]

    cur_hooks = parsed_json[cur_dir / "hooks.json"]
    cur_pre = cur_hooks["memory-hub-curation-gate"]["PreToolUse"][0]
    assert cur_pre["matcher"] == "call_mcp_tool|mem_index|mem_read|mem_write|.*mem_(index|read|write)"
    assert "mem_write_gate.py" in cur_pre["hooks"][0]["command"]
    assert "--mode profile_curation" in cur_pre["hooks"][0]["command"]
    assert '--expected-server "memory-hub-curation_curation"' in cur_pre["hooks"][0]["command"]
    assert cur_pre["hooks"][0]["timeout"] == 10

    cur_rules = (cur_dir / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    assert cjk_re.search(cur_rules) is None
    assert "user_profile" in cur_rules
    assert "diff" in cur_rules.lower()

    # Hub plugin checks.
    hub_dir = TEMPLATES_DIR / "hub-plugin"
    assert parsed_json[hub_dir / "plugin.json"] == {"name": "memory-hub-hub"}
    hub_mcp = parsed_json[hub_dir / "mcp_config.json"]["mcpServers"]["hub"]
    assert "<MEMDOCK_REPO_PATH>" in hub_mcp["command"]
    assert "python.exe" in hub_mcp["command"]
    assert hub_mcp["args"][:2] == ["-m", "memdock.server"]
    assert hub_mcp["env"] == {"PYTHONUTF8": "1"}
    assert "--mode" in hub_mcp["args"] and "hub" in hub_mcp["args"]
    assert "--allowed-spaces" in hub_mcp["args"]
    assert "<MEMORY_HOME>" in hub_mcp["args"]

    hub_hooks = parsed_json[hub_dir / "hooks.json"]
    hub_pre = hub_hooks["memory-hub-hub-gate"]["PreToolUse"][0]
    assert hub_pre["matcher"] == "call_mcp_tool|mem_index|mem_read|mem_write|.*mem_(index|read|write)"
    assert "mem_write_gate.py" in hub_pre["hooks"][0]["command"]
    assert "--mode hub" in hub_pre["hooks"][0]["command"]
    assert '--expected-server "memory-hub-hub_hub"' in hub_pre["hooks"][0]["command"]
    assert '--write-policy "ask_all"' in hub_pre["hooks"][0]["command"]
    assert hub_pre["hooks"][0]["timeout"] == 10

    hub_rules = (hub_dir / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    assert cjk_re.search(hub_rules) is None
    assert "4-Step Dream Workflow" in hub_rules
    assert "<space_id>/<card_id>" in hub_rules


def test_work_l0_guard_fenced_code_blocks(sandbox_home: SandboxEnv) -> None:
    """CommonMark fenced code blocks are skipped for todos/no-progress but counted in status bytes."""
    work_root = sandbox_home.spaces["work"]

    fenced_todos = sandbox_home.write_card(
        "work",
        "L0_Active/proj_fenced_todos.md",
        {
            "id": "m_l0_fenced",
            "title": "Fenced Todos",
            "lifecycle": "active",
            "business_fact_as_of": "2026-12-20",
            "updated": "2026-12-20",
        },
        (
            "## 当前待办\n"
            "```markdown\n"
            "- [ ] 示例代码里的待办1\n"
            "- [ ] 示例代码里的待办2\n"
            "- [ ] 示例代码里的待办3\n"
            "- [ ] 示例代码里的待办4\n"
            "```\n"
            "````markdown\n"
            "```markdown\n"
            "- [ ] 四反引号内未关闭的三反引号块\n"
            "```\n"
            "- [ ] 仍在四反引号块内\n"
            "````\n"
            "- [ ] 真正待办｜负责人｜2026-12-25\n"
            "\n"
            "## 资料复核记录\n"
            "```text\n"
            "- 2026-12-20 复核：暂无新进展。\n"
            "```\n"
        ),
    )
    res_fenced = _run_guard("work", work_root, fenced_todos, "update")
    assert res_fenced.returncode == 0, res_fenced.stderr
    assert "[WARN]" not in res_fenced.stderr

    # Backtick info string containing backticks is NOT a fence opening (CommonMark).
    bad_info_fence = sandbox_home.write_card(
        "work",
        "L0_Active/proj_bad_info.md",
        {"id": "m_l0_bi", "title": "Bad Info Fence", "lifecycle": "active", "updated": "2026-12-20"},
        "## 当前待办\n```foo`bar\n- [ ] 非围栏内缺少分隔符\n",
    )
    res_bi = _run_guard("work", work_root, bad_info_fence, "update")
    assert res_bi.returncode == 2
    assert "[ERROR]" in res_bi.stderr

    # ## 当前状态 byte count still includes fenced code block content.
    big_fenced_status = sandbox_home.write_card(
        "work",
        "L0_Active/proj_big_fenced_status.md",
        {"id": "m_l0_bfs", "title": "Big Fenced Status", "lifecycle": "active", "updated": "2026-12-20"},
        "## 当前状态\n```text\n" + ("日志" * 2000) + "\n```\n\n## 当前待办\n无\n",
    )
    res_bfs = _run_guard("work", work_root, big_fenced_status, "update")
    assert res_bfs.returncode == 0
    assert "[WARN]" in res_bfs.stderr


def test_benchmark_reports_cold_and_p50_p95_metrics() -> None:
    """run_benchmark returns timing metrics and consistent results on synthetic data."""
    from memdock.benchmark import build_parser, run_benchmark

    parser = build_parser()
    parsed = parser.parse_args(["--card-count", "40", "--repeats", "5", "--json"])
    assert parsed.card_count == 40
    assert parsed.repeats == 5
    assert parsed.json is True

    report = run_benchmark(card_count=40, repeats=5)
    required_keys = {
        "card_count",
        "active_card_count",
        "query_count",
        "repeats",
        "cold_start_ms",
        "scan_p50_ms",
        "scan_p95_ms",
        "query_p50_ms",
        "query_p95_ms",
        "consistent_results",
    }
    assert set(report.keys()) == required_keys
    assert report["card_count"] == 40
    assert report["active_card_count"] > 0
    assert report["query_count"] == 10
    assert report["repeats"] == 5
    assert report["consistent_results"] is True
    for metric in (
        "cold_start_ms",
        "scan_p50_ms",
        "scan_p95_ms",
        "query_p50_ms",
        "query_p95_ms",
    ):
        assert isinstance(report[metric], float)
        assert report[metric] > 0.0
    assert report["scan_p95_ms"] >= report["scan_p50_ms"]
    assert report["query_p95_ms"] >= report["query_p50_ms"]

    # CLI check via subprocess to verify stdout JSON & stderr [INFO] separation.
    proc = subprocess.run(
        [sys.executable, "-m", "memdock.benchmark", "--card-count", "30", "--repeats", "3", "--json"],
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0
    cli_report = json.loads(proc.stdout)
    assert set(cli_report.keys()) == required_keys
    assert cli_report["card_count"] == 30
    assert "[INFO]" in proc.stderr
