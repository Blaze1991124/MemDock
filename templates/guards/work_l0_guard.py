"""Optional standalone L0 invariant guard compatible with memdock.guards.

Uses Python 3.11+ standard library only. Emits [INFO]/[WARN]/[ERROR] logs to
sys.stderr only, returning exit code 0 on pass (including soft warnings) and
exit code 2 on hard invariant failures.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import sys

_L0_DIRS = frozenset({"L0", "L0_Active", "L0_Closed"})
_CLOSED_LIFECYCLES = frozenset({"closed", "archived"})
_MAX_CARD_BYTES = 15 * 1024
_MAX_STATUS_BYTES = 5 * 1024
_MAX_OPEN_TODOS = 3

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_KEY_LINE_RE = re.compile(
    r"""^([^\s:#："'\[{\-][^\r\n:#：]*?)[ \t]*:(?:[ \t]+(.*)|[ \t]*)$"""
)
_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
_ATX_HEADING_RE = re.compile(r"^[ ]{0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_OPEN_TODO_RE = re.compile(r"^[ \t]*[-*][ \t]+\[ \](?:[ \t]|$)")
_NO_PROGRESS_RE = re.compile(r"无新进展|无变动|继续维持暂停|暂无新进展")


def _configure_stderr() -> None:
    reconfigure = getattr(sys.stderr, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(encoding="utf-8", errors="replace")


def _log(level: str, message: str) -> None:
    sys.stderr.write(f"[{level}] {message}\n")


def _strip_inline_comment(value: str) -> str:
    quote: str | None = None
    i = 0
    length = len(value)
    while i < length:
        ch = value[i]
        if quote is not None:
            if ch == "\\" and quote == '"' and i + 1 < length:
                i += 2
                continue
            if ch == "'" and quote == "'" and i + 1 < length and value[i + 1] == "'":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == "#" and (i == 0 or value[i - 1] in (" ", "\t")):
            return value[:i].rstrip(" \t")
        i += 1
    return value.rstrip(" \t")


def _unquote(raw: str) -> str:
    val = _strip_inline_comment(raw).strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        return val[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        return val[1:-1].replace("''", "'")
    return val


def _parse_frontmatter_and_body(text: str) -> tuple[dict[str, str], str]:
    clean = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = clean.split("\n")
    if not lines or lines[0].rstrip(" \t") != "---":
        return {}, clean

    close_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].rstrip(" \t") == "---":
            close_idx = idx
            break
    if close_idx is None:
        return {}, clean

    fm: dict[str, str] = {}
    for line in lines[1:close_idx]:
        if not line or line[0] in (" ", "\t", "#"):
            continue
        match = _KEY_LINE_RE.match(line)
        if match is None:
            continue
        key = match.group(1).strip()
        raw_val = match.group(2) if match.group(2) is not None else ""
        fm[key] = _unquote(raw_val)
    body = "\n".join(lines[close_idx + 1 :])
    return fm, body


def _update_fence_state(
    line: str, fence_char: str | None, fence_len: int
) -> tuple[str | None, int, bool]:
    """Track CommonMark fenced code block boundaries; return (next_char, next_len, is_fence_line)."""
    if fence_char is None:
        match = _FENCE_OPEN_RE.match(line)
        if match is not None:
            marker = match.group(1)
            info = match.group(2)
            # CommonMark forbids backticks in the info string of a backtick fence.
            if marker[0] == "`" and "`" in info:
                return (None, 0, False)
            return (marker[0], len(marker), True)
        return (None, 0, False)

    close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$")
    if close_re.match(line) is not None:
        return (None, 0, True)
    return (fence_char, fence_len, False)


def _extract_h2_sections(body: str) -> dict[str, list[tuple[str, bool]]]:
    """Collect (line, in_fenced_code_block) entries under each `## Heading` section."""
    sections: dict[str, list[tuple[str, bool]]] = {}
    current_heading: str | None = None
    fence_char: str | None = None
    fence_len = 0

    for line in body.split("\n"):
        was_in_fence = fence_char is not None
        fence_char, fence_len, is_fence_line = _update_fence_state(
            line, fence_char, fence_len
        )
        if was_in_fence or is_fence_line:
            if current_heading is not None:
                sections[current_heading].append((line, True))
            continue

        heading_match = _ATX_HEADING_RE.match(line)
        if heading_match is not None:
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            if level == 2:
                current_heading = title
                sections.setdefault(current_heading, [])
                continue
            if level < 2:
                current_heading = None
                continue

        if current_heading is not None:
            sections[current_heading].append((line, False))

    return sections


def _check_active_todos(label: str, open_todos: list[str]) -> list[str]:
    errors: list[str] = []
    if len(open_todos) > _MAX_OPEN_TODOS:
        errors.append(
            f"{label} card exceeds open todo limit ({len(open_todos)} > {_MAX_OPEN_TODOS})."
        )
    for idx, line in enumerate(open_todos, start=1):
        sep_count = line.count("｜") + line.count("|")
        if sep_count < 2:
            errors.append(
                f"Open todo #{idx} in '## 当前待办' must contain at least 2 separators ('｜' or '|')."
            )
    return errors


def _check_card(
    managed_dir: str,
    raw_bytes: bytes,
    frontmatter: dict[str, str],
    body: str,
) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    sections = _extract_h2_sections(body)
    lifecycle = frontmatter.get("lifecycle", "").strip().lower()
    todo_entries = sections.get("当前待办", [])
    open_todos = [
        line for line, in_code in todo_entries if not in_code and _OPEN_TODO_RE.match(line)
    ]

    if managed_dir == "L0_Closed":
        if open_todos:
            errors.append(
                f"L0_Closed card must have 0 open todos in '## 当前待办' (found {len(open_todos)})."
            )
    elif managed_dir == "L0_Active":
        if lifecycle in _CLOSED_LIFECYCLES:
            errors.append(
                f"L0_Active card cannot have lifecycle '{lifecycle}'."
            )
        errors.extend(_check_active_todos("L0_Active", open_todos))
    elif managed_dir == "L0":
        if lifecycle in _CLOSED_LIFECYCLES:
            if open_todos:
                errors.append(
                    f"Closed L0 card must have 0 open todos in '## 当前待办' (found {len(open_todos)})."
                )
        else:
            errors.extend(_check_active_todos("Active L0", open_todos))

    # Soft warnings (do not block writes).
    if len(raw_bytes) > _MAX_CARD_BYTES:
        warnings.append(
            f"L0 card size ({len(raw_bytes)} bytes) exceeds recommended {_MAX_CARD_BYTES} bytes budget."
        )

    status_entries = sections.get("当前状态", [])
    status_bytes = len("\n".join(line for line, _ in status_entries).encode("utf-8"))
    if status_bytes > _MAX_STATUS_BYTES:
        warnings.append(
            f"'## 当前状态' section ({status_bytes} bytes) exceeds recommended {_MAX_STATUS_BYTES} bytes budget."
        )

    fact_date = frontmatter.get("business_fact_as_of", "").strip()
    updated_date = frontmatter.get("updated", "").strip()
    if (
        _ISO_DATE_RE.fullmatch(fact_date)
        and _ISO_DATE_RE.fullmatch(updated_date)
        and fact_date == updated_date
    ):
        review_entries = sections.get("资料复核记录", [])
        for line, in_code in review_entries:
            if in_code:
                continue
            if updated_date in line and _NO_PROGRESS_RE.search(line):
                warnings.append(
                    f"business_fact_as_of equals updated ({updated_date}) alongside a same-day no-progress review note."
                )
                break

    return errors, warnings


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for work_l0_guard."""
    parser = argparse.ArgumentParser(
        prog="work_l0_guard",
        description="Optional L0 invariant guard for MemDock work spaces.",
    )
    parser.add_argument("--space-id", required=True, help="Target space identifier.")
    parser.add_argument("--space-root", required=True, help="Path to the space root directory.")
    parser.add_argument("--card", required=True, help="Path to the card file being validated.")
    parser.add_argument(
        "--action",
        required=True,
        choices=("create", "update", "delete"),
        help="Write action being guarded.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for work_l0_guard."""
    _configure_stderr()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.action == "delete":
        _log("INFO", f"Skipping L0 guard for delete action on space '{args.space_id}'.")
        return 0

    space_root = Path(os.path.realpath(args.space_root))
    card_path = Path(os.path.realpath(args.card))
    try:
        rel_path = card_path.relative_to(space_root)
    except ValueError:
        _log("ERROR", "Card path is outside the provided space root.")
        return 2

    if len(rel_path.parts) < 2 or rel_path.parts[0] not in _L0_DIRS:
        _log("INFO", "Card is outside managed L0 directories; guard skipped.")
        return 0

    managed_dir = rel_path.parts[0]
    try:
        raw_bytes = card_path.read_bytes()
        text = raw_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        _log("ERROR", f"Unable to read card as UTF-8: {type(exc).__name__}.")
        return 2

    frontmatter, body = _parse_frontmatter_and_body(text)
    errors, warnings = _check_card(managed_dir, raw_bytes, frontmatter, body)

    for warning in warnings:
        _log("WARN", warning)
    if errors:
        for err in errors:
            _log("ERROR", err)
        return 2

    _log("INFO", f"L0 guard passed for '{managed_dir}' ({len(warnings)} warning(s)).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
