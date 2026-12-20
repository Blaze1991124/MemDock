"""Round-trip UTF-8 YAML-style frontmatter parser and surgical line updater."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Any

from memdock.errors import ErrorCode, MemDockError

_NEWLINE_RE = re.compile(r"\r\n|\n")
_KEY_LINE_RE = re.compile(
    r"""^([^\s:#："'\[{\-][^\r\n:#：]*?)[ \t]*:(?:[ \t]+(.*)|[ \t]*)$"""
)
_LIST_ITEM_RE = re.compile(r"^[ \t]*-(?:[ \t]+(.*)|[ \t]*)$")
_BLOCK_SCALAR_HEADER_RE = re.compile(
    r"^([|>])(?:([+-])([1-9])?|([1-9])([+-])?)?$"
)
_NULL_LITERALS = frozenset({"", "null", "Null", "NULL", "~"})
_TRUE_LITERALS = frozenset({"true", "True", "TRUE"})
_FALSE_LITERALS = frozenset({"false", "False", "FALSE"})
_RESERVED_SCALAR_WORDS = frozenset(
    {
        "null",
        "true",
        "false",
        "~",
    }
)


@dataclass(frozen=True)
class ParsedDoc:
    """Parsed Markdown document preserving original frontmatter lines and EOL style."""

    frontmatter: dict[str, Any]
    body: str
    raw_frontmatter_lines: tuple[str, ...]
    has_frontmatter: bool
    line_ending: str


@dataclass(frozen=True)
class _EntrySpan:
    key: str
    start: int
    end: int
    raw_inline_value: str


def compute_version(raw_bytes: bytes) -> str:
    """Compute canonical optimistic-concurrency version token from raw file bytes."""
    return f"v_{hashlib.sha256(raw_bytes).hexdigest()[:12]}"


def _strip_bom(text: str) -> str:
    return text[1:] if text.startswith("\ufeff") else text


def _detect_line_ending(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _normalize_newlines(text: str, line_ending: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if line_ending != "\n":
        return normalized.replace("\n", line_ending)
    return normalized


def _split_lines_with_endings(text: str) -> list[tuple[str, str]]:
    """Split text on CRLF/LF only (never Unicode line separators)."""
    lines: list[tuple[str, str]] = []
    pos = 0
    length = len(text)
    while pos < length:
        match = _NEWLINE_RE.search(text, pos)
        if match is None:
            lines.append((text[pos:], ""))
            break
        lines.append((text[pos : match.start()], match.group(0)))
        pos = match.end()
    return lines


def _extract_frontmatter_parts(
    text: str,
) -> tuple[bool, str, str, list[str], str, str]:
    """Return (has_fm, open_line, close_line, fm_lines, body, line_ending)."""
    clean = _strip_bom(text)
    line_ending = _detect_line_ending(clean)
    lines = _split_lines_with_endings(clean)
    if not lines or lines[0][0].rstrip(" \t") != "---":
        return (False, "", "", [], clean, line_ending)

    close_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx][0].rstrip(" \t") == "---":
            close_idx = idx
            break

    if close_idx is None:
        return (False, "", "", [], clean, line_ending)

    open_line = lines[0][0] + lines[0][1]
    close_line = lines[close_idx][0] + lines[close_idx][1]
    fm_lines = [content for content, _ in lines[1:close_idx]]
    body = "".join(content + ending for content, ending in lines[close_idx + 1 :])
    return (True, open_line, close_line, fm_lines, body, line_ending)


def _is_token_start(text: str, idx: int) -> bool:
    return idx == 0 or text[idx - 1] in (" ", "\t", ",", "[")


def _strip_inline_comment(value: str) -> str:
    """Strip YAML inline ` # comment` outside quotes and balanced brackets."""
    quote: str | None = None
    bracket_depth = 0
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

        if ch in ('"', "'") and _is_token_start(value, i):
            quote = ch
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif ch == "#" and bracket_depth == 0:
            if i == 0 or value[i - 1] in (" ", "\t"):
                return value[:i].rstrip(" \t")
        i += 1
    return value.rstrip(" \t")


def _unescape_double_quoted(inner: str) -> str:
    escape_map = {
        '"': '"',
        "\\": "\\",
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "/": "/",
    }
    out: list[str] = []
    i = 0
    length = len(inner)
    while i < length:
        ch = inner[i]
        if ch == "\\" and i + 1 < length:
            nxt = inner[i + 1]
            if nxt in escape_map:
                out.append(escape_map[nxt])
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _is_wrapped_wikilink(value: str) -> bool:
    """Return True when value is a single unquoted [[target]] wiki link."""
    if not (value.startswith("[[") and value.endswith("]]") and len(value) >= 4):
        return False
    depth = 0
    for idx, ch in enumerate(value):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0 and idx < len(value) - 1:
                return False
    return depth == 0


def _has_balanced_brackets(text: str) -> bool:
    """Return True when `[` and `]` balance cleanly outside token-start quotes."""
    quote: str | None = None
    depth = 0
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if quote is not None:
            if ch == "\\" and quote == '"' and i + 1 < length:
                i += 2
                continue
            if ch == "'" and quote == "'" and i + 1 < length and text[i + 1] == "'":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue

        if ch in ('"', "'") and _is_token_start(text, i):
            quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0 and quote is None


def _split_flow_list(inner: str) -> list[str]:
    items: list[str] = []
    start = 0
    quote: str | None = None
    bracket_depth = 0
    i = 0
    length = len(inner)
    while i < length:
        ch = inner[i]
        if quote is not None:
            if ch == "\\" and quote == '"' and i + 1 < length:
                i += 2
                continue
            if ch == "'" and quote == "'" and i + 1 < length and inner[i + 1] == "'":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue

        if ch in ('"', "'") and _is_token_start(inner, i):
            quote = ch
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif ch == "," and bracket_depth == 0:
            items.append(inner[start:i].strip())
            start = i + 1
        i += 1
    tail = inner[start:].strip()
    if tail or items:
        items.append(tail)
    return items


def _parse_block_scalar_header(value: str) -> tuple[str, str | None, int | None] | None:
    """Parse YAML block scalar headers (|, |-, |+, >, >-, >+, optional indent)."""
    match = _BLOCK_SCALAR_HEADER_RE.match(value.strip())
    if match is None:
        return None
    style = match.group(1)
    chomp = match.group(2) or match.group(5) or None
    raw_indent = match.group(3) or match.group(4)
    indent = int(raw_indent) if raw_indent is not None else None
    return (style, chomp, indent)


def _strip_block_indent(line: str, indent: int) -> str:
    if len(line) >= indent and line[:indent].strip(" \t") == "":
        return line[indent:]
    if not line.strip():
        return ""
    return line.lstrip(" \t")


def _parse_block_scalar(
    block_lines: list[str],
    *,
    style: str,
    chomp: str | None,
    explicit_indent: int | None,
) -> str:
    """Parse indented YAML block scalar lines into a multi-line string value."""
    if not block_lines:
        return ""

    if explicit_indent is not None:
        indent = explicit_indent
    else:
        non_empty_indents = [
            len(line) - len(line.lstrip(" \t"))
            for line in block_lines
            if line.strip()
        ]
        if not non_empty_indents:
            return "\n" * len(block_lines) if chomp == "+" else ""
        indent = min(non_empty_indents)

    stripped_lines = [_strip_block_indent(line, indent) for line in block_lines]
    last_non_empty = -1
    for idx, line in enumerate(stripped_lines):
        if line != "":
            last_non_empty = idx
    if last_non_empty == -1:
        return "\n" * len(stripped_lines) if chomp == "+" else ""

    core_lines = stripped_lines[: last_non_empty + 1]
    trailing_empty = stripped_lines[last_non_empty + 1 :]

    if style == "|":
        body = "\n".join(core_lines)
    else:
        parts: list[str] = []
        for idx, line in enumerate(core_lines):
            if idx == 0:
                parts.append(line)
                continue
            prev = core_lines[idx - 1]
            prev_indented = bool(prev) and prev[0] in (" ", "\t")
            curr_indented = bool(line) and line[0] in (" ", "\t")
            if line == "":
                parts.append("\n\n" if prev_indented else "\n")
            elif prev == "":
                parts.append(f"\n{line}" if curr_indented else line)
            elif prev_indented or curr_indented:
                parts.append(f"\n{line}")
            else:
                parts.append(f" {line}")
        body = "".join(parts)

    if chomp == "-":
        return body
    if chomp == "+":
        return body + "\n" * (1 + len(trailing_empty))
    return body + "\n"


def _parse_scalar(raw_value: str) -> Any:
    trimmed = raw_value.strip()
    if not trimmed:
        return None

    if len(trimmed) >= 2 and trimmed[0] == '"' and trimmed[-1] == '"':
        return _unescape_double_quoted(trimmed[1:-1])
    if len(trimmed) >= 2 and trimmed[0] == "'" and trimmed[-1] == "'":
        return trimmed[1:-1].replace("''", "'")

    if trimmed in _NULL_LITERALS:
        return None
    if trimmed in _TRUE_LITERALS:
        return True
    if trimmed in _FALSE_LITERALS:
        return False

    if trimmed.startswith("[") and trimmed.endswith("]"):
        if _is_wrapped_wikilink(trimmed):
            return trimmed
        inner = trimmed[1:-1].strip()
        if not inner:
            return []
        if not _has_balanced_brackets(inner):
            return trimmed
        return [_parse_scalar(item) for item in _split_flow_list(inner)]

    return trimmed


def _find_entry_spans(fm_lines: list[str]) -> list[_EntrySpan]:
    """Identify top-level key spans so block values stay attached to their key."""
    key_positions: list[tuple[int, str, str]] = []
    for idx, line in enumerate(fm_lines):
        if not line or line[0] in (" ", "\t", "#"):
            continue
        match = _KEY_LINE_RE.match(line)
        if match is not None:
            key = match.group(1).strip()
            raw_val = match.group(2) if match.group(2) is not None else ""
            key_positions.append((idx, key, raw_val))

    spans: list[_EntrySpan] = []
    for pos_idx, (start, key, raw_val) in enumerate(key_positions):
        limit = (
            key_positions[pos_idx + 1][0]
            if pos_idx + 1 < len(key_positions)
            else len(fm_lines)
        )
        end = start + 1
        val_without_comment = _strip_inline_comment(raw_val.strip())
        block_header = _parse_block_scalar_header(val_without_comment)
        if block_header is not None:
            last_continuation = start
            for scan in range(start + 1, limit):
                line = fm_lines[scan]
                if not line.strip():
                    if block_header[1] == "+":
                        last_continuation = scan
                    continue
                if line[0] in (" ", "\t"):
                    last_continuation = scan
                else:
                    break
            end = last_continuation + 1
        elif not val_without_comment:
            last_continuation = start
            for scan in range(start + 1, limit):
                stripped = fm_lines[scan].strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if fm_lines[scan][0] in (" ", "\t") or _LIST_ITEM_RE.match(
                    fm_lines[scan]
                ):
                    last_continuation = scan
                else:
                    break
            end = last_continuation + 1
        spans.append(_EntrySpan(key=key, start=start, end=end, raw_inline_value=raw_val))
    return spans


def _parse_block_value(block_lines: list[str]) -> Any:
    meaningful = [
        line for line in block_lines if line.strip() and not line.strip().startswith("#")
    ]
    if not meaningful:
        return None

    if all(_LIST_ITEM_RE.match(line) is not None for line in meaningful):
        items: list[Any] = []
        for line in meaningful:
            match = _LIST_ITEM_RE.match(line)
            assert match is not None
            raw_item = match.group(1) if match.group(1) is not None else ""
            items.append(_parse_scalar(_strip_inline_comment(raw_item)))
        return items

    nested: dict[str, Any] = {}
    all_nested_kv = True
    for line in meaningful:
        dedented = line.lstrip(" \t")
        match = _KEY_LINE_RE.match(dedented)
        if match is None:
            all_nested_kv = False
            break
        nested_key = match.group(1).strip()
        raw_val = match.group(2) if match.group(2) is not None else ""
        nested[nested_key] = _parse_scalar(_strip_inline_comment(raw_val))
    if all_nested_kv:
        return nested

    return "\n".join(line.strip() for line in meaningful)


def parse_document(text: str) -> ParsedDoc:
    """Parse a Markdown document with optional top-level YAML-style frontmatter."""
    has_fm, _open_line, _close_line, fm_lines, body, line_ending = (
        _extract_frontmatter_parts(text)
    )
    if not has_fm:
        return ParsedDoc(
            frontmatter={},
            body=body,
            raw_frontmatter_lines=(),
            has_frontmatter=False,
            line_ending=line_ending,
        )

    frontmatter: dict[str, Any] = {}
    for span in _find_entry_spans(fm_lines):
        val_clean = _strip_inline_comment(span.raw_inline_value.strip())
        block_header = _parse_block_scalar_header(val_clean)
        if block_header is not None:
            style, chomp, explicit_indent = block_header
            frontmatter[span.key] = _parse_block_scalar(
                fm_lines[span.start + 1 : span.end],
                style=style,
                chomp=chomp,
                explicit_indent=explicit_indent,
            )
        elif val_clean:
            frontmatter[span.key] = _parse_scalar(val_clean)
        elif span.end > span.start + 1:
            frontmatter[span.key] = _parse_block_value(
                fm_lines[span.start + 1 : span.end]
            )
        else:
            frontmatter[span.key] = None

    return ParsedDoc(
        frontmatter=frontmatter,
        body=body,
        raw_frontmatter_lines=tuple(fm_lines),
        has_frontmatter=True,
        line_ending=line_ending,
    )


def _validate_key(key: str) -> str:
    if (
        not isinstance(key, str)
        or not key
        or key != key.strip()
        or "\n" in key
        or "\r" in key
        or ":" in key
        or "：" in key
    ):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Invalid frontmatter key: {key!r}",
        )
    return key


def _escape_double_quoted(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _needs_quotes(text: str, *, in_flow_list: bool) -> bool:
    if text == "":
        return True
    if text != text.strip():
        return True
    if text.lower() in _RESERVED_SCALAR_WORDS:
        return True
    if "\n" in text or "\r" in text or "\t" in text:
        return True
    if " #" in text or "\t#" in text or ": " in text:
        return True
    if text[0] in ('"', "'", "[", "{", "]", "}", ">", "|", "!", "&", "*", "?", "#", "@", "`", "%"):
        return True
    if text.startswith("- ") or text == "-":
        return True
    if in_flow_list and any(ch in text for ch in (",", "[", "]")):
        return True
    return False


def _format_value(value: Any, *, in_flow_list: bool = False) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        items = ", ".join(_format_value(item, in_flow_list=True) for item in value)
        return f"[{items}]"
    text = str(value)
    if _needs_quotes(text, in_flow_list=in_flow_list):
        return _escape_double_quoted(text)
    return text


def _format_entry(key: str, value: Any) -> str:
    return f"{_validate_key(key)}: {_format_value(value)}"


def update_frontmatter_lines(
    raw_text: str,
    updates: dict[str, Any],
    new_body: str | None = None,
    *,
    remove_keys: set[str] | None = None,
) -> str:
    """Surgically update frontmatter keys while preserving untouched lines byte-identically."""
    for key in updates:
        _validate_key(key)
    for key in remove_keys or ():
        _validate_key(key)

    has_fm, open_line, close_line, fm_lines, body, line_ending = (
        _extract_frontmatter_parts(raw_text)
    )
    keys_to_remove = set(remove_keys or ()) | {
        key for key, value in updates.items() if value is None
    }
    keys_to_set = {
        key: value for key, value in updates.items() if key not in keys_to_remove
    }

    target_body = (
        _normalize_newlines(new_body, line_ending) if new_body is not None else body
    )

    if not has_fm:
        if not keys_to_set:
            return target_body
        new_fm = [_format_entry(key, value) for key, value in keys_to_set.items()]
        header = (
            f"---{line_ending}"
            + line_ending.join(new_fm)
            + f"{line_ending}---{line_ending}"
        )
        return header + target_body

    spans = _find_entry_spans(fm_lines)
    replace_by_start: dict[int, list[str]] = {}
    skip_ranges: set[int] = set()
    updated_keys: set[str] = set()

    for span in spans:
        if span.key in keys_to_remove:
            replace_by_start[span.start] = []
            skip_ranges.add(span.start)
        elif span.key in keys_to_set:
            if span.key in updated_keys:
                replace_by_start[span.start] = []
            else:
                replace_by_start[span.start] = [
                    _format_entry(span.key, keys_to_set[span.key])
                ]
                updated_keys.add(span.key)
            skip_ranges.add(span.start)

    spans_by_start = {span.start: span for span in spans}
    out_fm_lines: list[str] = []
    idx = 0
    while idx < len(fm_lines):
        if idx in skip_ranges:
            span = spans_by_start[idx]
            out_fm_lines.extend(replace_by_start[idx])
            idx = span.end
            continue
        out_fm_lines.append(fm_lines[idx])
        idx += 1

    for key, value in keys_to_set.items():
        if key not in updated_keys:
            out_fm_lines.append(_format_entry(key, value))

    if out_fm_lines:
        fm_block = line_ending.join(out_fm_lines) + line_ending
    else:
        fm_block = ""

    # Preserve exact closing delimiter newline when body exists or original had it.
    effective_close = close_line if close_line else f"---{line_ending}"
    if target_body and not effective_close.endswith(("\n", "\r\n")):
        effective_close = f"{effective_close}{line_ending}"
    return open_line + fm_block + effective_close + target_body


def render_new_card(frontmatter: dict[str, Any], body: str) -> str:
    """Render a clean UTF-8 Markdown card with LF line endings and trailing newline."""
    fm_lines = [_format_entry(key, value) for key, value in frontmatter.items()]
    fm_block = "\n".join(fm_lines) + "\n" if fm_lines else ""
    clean_body = _normalize_newlines(_strip_bom(body), "\n")
    result = f"---\n{fm_block}---\n{clean_body}"
    if not result.endswith("\n"):
        result += "\n"
    return result
