"""Antigravity PreToolUse hook for deterministic workspace-space alignment and tiered write approval.

Uses Python 3.11+ standard library only and emits STRICT Antigravity PreToolUse
protojson containing only valid keys (`decision` and `reason`) or `{}`.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tomllib
from typing import Any

_MAX_FIELD_LEN = 160
_MAX_REPLACE_SIDE_LEN = 140
_MAX_PREVIEW_KEYS = 6
_MAX_REASON_LEN = 1000
_MEMORY_TOOLS = frozenset({"mem_index", "mem_read", "mem_write"})
_PARSE_ERROR_REASON = (
    "Memory Hub write requires explicit confirmation (unable to parse hook payload)."
)


def _emit(payload: dict[str, Any]) -> int:
    data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    return 0


def _canonical_key(raw_path: str) -> str:
    resolved = os.path.realpath(raw_path)
    normed = os.path.normcase(resolved)
    drive, tail = os.path.splitdrive(normed)
    if tail not in ("", os.sep, "/"):
        normed = normed.rstrip("\\/")
    return normed


def _collapse_and_truncate(value: Any, max_len: int) -> str:
    if value is None:
        return "null"
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    single = " ".join(text.split())
    if len(single) <= max_len:
        return single
    return single[: max(1, max_len - 3)] + "..."


def _workspace_label(payload: dict[str, Any]) -> str:
    raw_cwd = payload.get("cwd")
    if isinstance(raw_cwd, str) and raw_cwd.strip():
        name = Path(raw_cwd.replace("\\", "/")).name
        if name:
            return name
        return _collapse_and_truncate(raw_cwd, 60)

    workspace_paths = payload.get("workspacePaths")
    if isinstance(workspace_paths, list) and workspace_paths:
        first = workspace_paths[0]
        if isinstance(first, str) and first.strip():
            name = Path(first.replace("\\", "/")).name
            if name:
                return name
            return _collapse_and_truncate(first, 60)

    return "unknown-workspace"


def _match_memory_tool_name(name: str) -> str | None:
    """Return canonical memory tool name ('mem_index'|'mem_read'|'mem_write') if matched."""
    for target in _MEMORY_TOOLS:
        if name == target or name.endswith(f"_{target}") or name.endswith(f":{target}") or name.endswith(f"/{target}"):
            return target
    return None


def _extract_server_from_direct_name(name: str, inner_tool: str) -> str | None:
    for sep in ("/", ":"):
        suffix = f"{sep}{inner_tool}"
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    suffix = f"_{inner_tool}"
    if name.endswith(suffix) and len(name) > len(suffix):
        prefix = name[: -len(suffix)]
        if prefix.startswith("mcp_"):
            prefix = prefix[4:]
        return prefix if prefix else None
    return None


def _format_changes_preview(changes: Any) -> str:
    if changes is None:
        return "none"
    if not isinstance(changes, dict):
        return _collapse_and_truncate(changes, _MAX_FIELD_LEN)
    if not changes:
        return "none"

    parts: list[str] = []
    replace_spec = changes.get("replace")
    if isinstance(replace_spec, dict) and ("before" in replace_spec or "after" in replace_spec):
        before = _collapse_and_truncate(replace_spec.get("before", ""), _MAX_REPLACE_SIDE_LEN)
        after = _collapse_and_truncate(replace_spec.get("after", ""), _MAX_REPLACE_SIDE_LEN)
        parts.append(f"replace: {before} -> {after}")

    other_keys = [k for k in changes if k != "replace"]
    for key in other_keys[:_MAX_PREVIEW_KEYS]:
        val_preview = _collapse_and_truncate(changes[key], 80)
        parts.append(f"{key}={val_preview}")
    if len(other_keys) > _MAX_PREVIEW_KEYS:
        parts.append(f"+{len(other_keys) - _MAX_PREVIEW_KEYS} more fields")

    return "; ".join(parts) if parts else "none"


def _build_reason(payload: dict[str, Any], write_args: dict[str, Any]) -> str:
    workspace = _workspace_label(payload)
    action = _collapse_and_truncate(write_args.get("action", "unknown"), 32)
    layer = write_args.get("layer")
    target_id = write_args.get("id")
    target_parts: list[str] = []
    if layer:
        target_parts.append(f"layer={_collapse_and_truncate(layer, 24)}")
    if target_id:
        target_parts.append(f"id={_collapse_and_truncate(target_id, 64)}")
    target_desc = ", ".join(target_parts) if target_parts else "target=unspecified"

    summary = _collapse_and_truncate(write_args.get("summary", ""), _MAX_FIELD_LEN)
    evidence = _collapse_and_truncate(write_args.get("evidence", ""), _MAX_FIELD_LEN)
    changes_preview = _format_changes_preview(write_args.get("changes"))

    reason = (
        f"Memory Hub write confirmation [{workspace}] | "
        f"action={action} | {target_desc} | "
        f"summary={summary} | evidence={evidence} | "
        f"changes={changes_preview}"
    )
    if len(reason) > _MAX_REASON_LEN:
        reason = reason[: _MAX_REASON_LEN - 3] + "..."
    return reason


def _load_workspace_bindings(memory_home: Path) -> dict[str, str] | None:
    cfg_path = memory_home / "config.toml"
    try:
        data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    raw_bindings = data.get("bindings")
    if not isinstance(raw_bindings, list):
        return None
    mapping: dict[str, str] = {}
    for item in raw_bindings:
        if not isinstance(item, dict):
            continue
        ws = item.get("workspace")
        sid = item.get("space_id")
        if isinstance(ws, str) and ws.strip() and isinstance(sid, str) and sid.strip():
            key = _canonical_key(ws)
            if key in mapping:
                return None
            mapping[key] = sid.strip()
    return mapping


def _is_global_entity_write(write_args: dict[str, Any]) -> bool:
    """Return True if mem_write targets cross-space global entities (people, digest, profile)."""
    layer = write_args.get("layer")
    if isinstance(layer, str) and layer.strip().lower() in {"people", "digest", "profile"}:
        return True
    card_id = write_args.get("id")
    if isinstance(card_id, str):
        cleaned_id = card_id.strip()
        if cleaned_id == "user_profile" or cleaned_id.startswith(("p_", "d_")):
            return True
    return False


def _check_workspace_alignment(
    payload: dict[str, Any],
    *,
    server_name: str | None,
    memory_home: str | None,
    expected_space: str | None,
    expected_server: str | None,
    allow_read_only_servers: frozenset[str] = frozenset(),
    mode: str = "normal",
) -> str | None:
    """Return a deny reason string if workspace/server alignment fails, else None."""
    if expected_server:
        if server_name != expected_server and server_name not in allow_read_only_servers:
            actual_desc = f"'{server_name}'" if server_name is not None else "<missing>"
            return (
                f"Memory Hub alignment mismatch: MCP server {actual_desc} "
                f"does not match expected server '{expected_server}' for this workspace."
            )

    if mode in {"profile_curation", "hub"}:
        return None

    if not memory_home or not expected_space:
        return None

    bindings = _load_workspace_bindings(Path(memory_home))
    if bindings is None:
        return "Memory Hub alignment check failed: unable to read or validate MemoryHome config.toml."

    ws_paths_raw = payload.get("workspacePaths")
    candidates: list[str] = []
    using_workspace_paths = False
    if isinstance(ws_paths_raw, list):
        candidates = [p for p in ws_paths_raw if isinstance(p, str) and p.strip()]
        if candidates:
            using_workspace_paths = True
    if not candidates:
        raw_cwd = payload.get("cwd")
        if isinstance(raw_cwd, str) and raw_cwd.strip():
            candidates = [raw_cwd]

    if not candidates:
        return (
            f"Memory Hub alignment check failed: missing workspacePaths/cwd "
            f"for expected space '{expected_space}'."
        )

    matched_spaces: set[str] = set()
    for raw_ws in candidates:
        key = _canonical_key(raw_ws)
        if key in bindings:
            matched_spaces.add(bindings[key])
            continue
        if using_workspace_paths:
            # Strict exact canonical match on workspacePaths: unbound nested subfolders never inherit parent space.
            continue
        # When only cwd is available (subdirectory inside a bound workspace), check ancestor roots.
        cur = Path(key)
        for parent in cur.parents:
            pkey = _canonical_key(str(parent))
            if pkey in bindings:
                matched_spaces.add(bindings[pkey])
                break

    if matched_spaces != {expected_space}:
        found_desc = ", ".join(sorted(matched_spaces)) if matched_spaces else "unbound"
        return (
            f"Memory Hub workspace alignment mismatch: active workspace maps to "
            f"[{found_desc}], expected '{expected_space}'."
        )
    return None


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--memory-home", default=None)
    parser.add_argument("--expected-space", default=None)
    parser.add_argument("--expected-server", default=None)
    parser.add_argument(
        "--allow-read-only-server",
        action="append",
        default=None,
    )
    parser.add_argument(
        "--mode",
        choices=("normal", "profile_curation", "hub"),
        default="normal",
    )
    parser.add_argument(
        "--write-policy",
        choices=("ask_all", "ask_delete_only", "auto"),
        default="ask_all",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Evaluate PreToolUse hook payload from stdin and emit strict protojson."""
    args, _ = _build_parser().parse_known_args(argv)
    allow_ro_servers = frozenset(
        srv.strip()
        for srv in (args.allow_read_only_server or [])
        if isinstance(srv, str) and srv.strip()
    )

    try:
        raw_bytes = sys.stdin.buffer.read()
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return _emit({"decision": "force_ask", "reason": _PARSE_ERROR_REASON})

    if not isinstance(payload, dict):
        return _emit({"decision": "force_ask", "reason": _PARSE_ERROR_REASON})

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return _emit({})

    tool_name = tool_call.get("name")
    if not isinstance(tool_name, str):
        return _emit({})

    raw_args = tool_call.get("args")
    inner_tool: str | None = None
    server_name: str | None = None
    tool_args: Any = None

    direct_match = _match_memory_tool_name(tool_name)
    if direct_match is not None:
        inner_tool = direct_match
        server_name = _extract_server_from_direct_name(tool_name, direct_match)
        tool_args = raw_args
    elif tool_name == "call_mcp_tool":
        if not isinstance(raw_args, dict):
            return _emit(
                {
                    "decision": "force_ask",
                    "reason": (
                        "Memory Hub write requires explicit confirmation "
                        "(unable to parse call_mcp_tool args)."
                    ),
                }
            )
        tool_name_arg = raw_args.get("ToolName")
        if isinstance(tool_name_arg, str):
            matched = _match_memory_tool_name(tool_name_arg)
            if matched is not None:
                inner_tool = matched
                srv = raw_args.get("ServerName")
                server_name = srv if isinstance(srv, str) and srv.strip() else None
                tool_args = raw_args.get("Arguments")

    if inner_tool is None:
        return _emit({})

    # 1. Deterministic workspace-space alignment guard across ALL 3 memory tools.
    deny_reason = _check_workspace_alignment(
        payload,
        server_name=server_name,
        memory_home=args.memory_home,
        expected_space=args.expected_space,
        expected_server=args.expected_server,
        allow_read_only_servers=allow_ro_servers,
        mode=args.mode,
    )
    if deny_reason is not None:
        return _emit({"decision": "deny", "reason": deny_reason})

    # Attached read-only hub server: allow reads, deny all writes.
    if (
        server_name is not None
        and server_name in allow_ro_servers
        and server_name != args.expected_server
    ):
        if inner_tool == "mem_write":
            return _emit(
                {
                    "decision": "deny",
                    "reason": (
                        f"Memory Hub attached read-only server '{server_name}' "
                        "does not permit mem_write."
                    ),
                }
            )
        return _emit({})

    # Read tools pass through once alignment is verified.
    if inner_tool != "mem_write":
        return _emit({})

    # 2. Tiered write approval policy for mem_write.
    if not isinstance(tool_args, dict):
        return _emit(
            {
                "decision": "force_ask",
                "reason": (
                    "Memory Hub write requires explicit confirmation "
                    "(unable to parse mem_write arguments)."
                ),
            }
        )

    if args.mode == "profile_curation" or args.write_policy == "ask_all":
        return _emit({"decision": "force_ask", "reason": _build_reason(payload, tool_args)})

    action = tool_args.get("action")
    if args.write_policy == "ask_delete_only":
        if _is_global_entity_write(tool_args):
            return _emit({"decision": "force_ask", "reason": _build_reason(payload, tool_args)})
        if action in {"create", "update"}:
            return _emit({"decision": "allow"})
        return _emit({"decision": "force_ask", "reason": _build_reason(payload, tool_args)})

    # args.write_policy == "auto"
    if action in {"create", "update", "delete"}:
        return _emit({"decision": "allow"})
    return _emit({"decision": "force_ask", "reason": _build_reason(payload, tool_args)})


if __name__ == "__main__":
    raise SystemExit(main())
