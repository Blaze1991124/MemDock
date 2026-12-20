"""Antigravity PreToolUse hook enforcing force_ask on every mem_write call.

Uses Python 3.11+ standard library only and emits STRICT Antigravity PreToolUse
protojson containing only valid keys (`decision` and `reason`) or `{}`.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

_MAX_FIELD_LEN = 160
_MAX_REPLACE_SIDE_LEN = 140
_MAX_PREVIEW_KEYS = 6
_MAX_REASON_LEN = 1000
_PARSE_ERROR_REASON = (
    "Memory Hub write requires explicit confirmation (unable to parse hook payload)."
)


def _emit(payload: dict[str, Any]) -> int:
    data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    return 0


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


def _is_direct_mem_write(tool_name: str) -> bool:
    return (
        tool_name == "mem_write"
        or tool_name.endswith("_mem_write")
        or tool_name.endswith(":mem_write")
    )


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


def main() -> int:
    """Evaluate PreToolUse hook payload from stdin and emit strict protojson."""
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
    if _is_direct_mem_write(tool_name):
        if not isinstance(raw_args, dict):
            return _emit(
                {
                    "decision": "force_ask",
                    "reason": (
                        "Memory Hub write requires explicit confirmation "
                        "(unable to parse mem_write arguments)."
                    ),
                }
            )
        return _emit({"decision": "force_ask", "reason": _build_reason(payload, raw_args)})

    if tool_name == "call_mcp_tool":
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
        if isinstance(tool_name_arg, str) and (
            tool_name_arg == "mem_write" or _is_direct_mem_write(tool_name_arg)
        ):
            nested_args = raw_args.get("Arguments")
            if not isinstance(nested_args, dict):
                return _emit(
                    {
                        "decision": "force_ask",
                        "reason": (
                            "Memory Hub write requires explicit confirmation "
                            "(unable to parse mem_write Arguments)."
                        ),
                    }
                )
            return _emit(
                {"decision": "force_ask", "reason": _build_reason(payload, nested_args)}
            )

    return _emit({})


if __name__ == "__main__":
    raise SystemExit(main())
