"""Pure-stdlib high-confidence secret scanner for MemDock cards and imports.

NEVER echoes matched secret text (not even masked fragments) in findings,
formatted messages, or exceptions.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from dataclasses import dataclass
import re

from memdock.frontmatter import _extract_frontmatter_parts

_NEWLINE_RE = re.compile(r"\r\n|\n")

# Multiline PEM private key header and base64 body / Proc-Type confirmation
_PEM_HEADER_RE = re.compile(
    r"^[ \t]*-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----[ \t]*$"
)
_PEM_END_RE = re.compile(
    r"^[ \t]*-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----[ \t]*$"
)
_PEM_BODY_CONFIRM_RE = re.compile(r"^[ \t]*(?:[A-Za-z0-9+/=]{40,}|Proc-Type:)")

# Single-line high-confidence credential patterns (ordered by specificity)
_AWS_KEY_RE = re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")
_GITHUB_TOKEN_RE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{60,255})\b"
)
_GITLAB_TOKEN_RE = re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")
_ANTHROPIC_KEY_RE = re.compile(r"\bsk-ant-[a-z]+\d{2}-[A-Za-z0-9_-]{40,}\b")
_OPENAI_KEY_RE = re.compile(
    r"\bsk-(?:proj-|svcacct-|admin-)?([A-Za-z0-9_-]{32,})\b"
)
_GOOGLE_API_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")
_SLACK_TOKEN_RE = re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")
_STRIPE_LIVE_KEY_RE = re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{24,}\b")
_HTTP_AUTH_RE = re.compile(r"\b(Bearer|Basic)[ \t]+([A-Za-z0-9._~+/-]{20,}=*)")
_DB_URI_RE = re.compile(
    r"\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|rediss?|amqps?|mssql|sqlserver)"
    r"://[^\s:/@]+:([^\s@/]+)@"
)

# Placeholder detection for URI passwords, Basic auth passwords, and Bearer tokens
_PLACEHOLDER_WORDS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "pass",
        "secret",
        "changeme",
        "example",
        "dummy",
        "placeholder",
        "redacted",
    }
)
_ENV_DOLLAR_RE = re.compile(r"^\$[A-Za-z_][A-Za-z0-9_]*$")
_ENV_PERCENT_RE = re.compile(r"^%[A-Za-z_][A-Za-z0-9_]*%$")
_PY_PERCENT_FMT_RE = re.compile(r"^%\([A-Za-z_][A-Za-z0-9_]*\)s$")


@dataclass(frozen=True)
class SecretFinding:
    """Metadata-only finding; never stores matched secret text."""

    rule_id: str
    region: str  # "frontmatter" | "body" | "text"
    line: int  # 1-based line number within region


def _split_lines_keep_endings(text: str) -> list[str]:
    lines: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        match = _NEWLINE_RE.search(text, pos)
        if match is None:
            lines.append(text[pos:])
            break
        lines.append(text[pos : match.end()])
        pos = match.end()
    return lines


def _is_placeholder(value: str) -> bool:
    stripped = value.strip()
    if not stripped:
        return True
    lower = stripped.lower()
    if lower in _PLACEHOLDER_WORDS:
        return True
    if lower.startswith(("your_", "your-")):
        return True
    if all(ch == "*" for ch in stripped):
        return True
    if len(lower) >= 3 and all(ch == "x" for ch in lower):
        return True
    if stripped == "..." or all(ch == "." for ch in stripped):
        return True
    if stripped.startswith("<") and stripped.endswith(">"):
        return True
    if stripped.startswith("${") and stripped.endswith("}"):
        return True
    if stripped.startswith("{{") and stripped.endswith("}}"):
        return True
    if _ENV_DOLLAR_RE.match(stripped) is not None:
        return True
    if _ENV_PERCENT_RE.match(stripped) is not None:
        return True
    if _PY_PERCENT_FMT_RE.match(stripped) is not None:
        return True
    return False


def _has_letter_and_digit(value: str) -> bool:
    has_alpha = False
    has_digit = False
    for ch in value:
        if ch.isascii() and ch.isalpha():
            has_alpha = True
        elif ch.isascii() and ch.isdigit():
            has_digit = True
        if has_alpha and has_digit:
            return True
    return False


def _is_confirmed_pem_block(lines_no_eol: list[str], header_idx: int) -> bool:
    checked = 0
    for idx in range(header_idx + 1, len(lines_no_eol)):
        candidate = lines_no_eol[idx].strip()
        if not candidate:
            continue
        if _PEM_END_RE.match(lines_no_eol[idx]) is not None:
            return False
        if _PEM_BODY_CONFIRM_RE.match(lines_no_eol[idx]) is not None:
            return True
        checked += 1
        if checked >= 3:
            break
    return False


def _find_line_matches(line: str) -> list[tuple[int, int, str]]:
    """Return non-overlapping (start, end, rule_id) matches on a single line."""
    claimed: list[tuple[int, int, str]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(s < end and e > start for s, e, _ in claimed)

    def _try_add(start: int, end: int, rule_id: str) -> None:
        if not _overlaps(start, end):
            claimed.append((start, end, rule_id))

    # 1. AWS Access Key ID
    for m in _AWS_KEY_RE.finditer(line):
        if m.group(0).endswith("EXAMPLE"):
            continue
        _try_add(m.start(), m.end(), "aws_access_key_id")

    # 2. GitHub PAT
    for m in _GITHUB_TOKEN_RE.finditer(line):
        _try_add(m.start(), m.end(), "github_token")

    # 3. GitLab PAT
    for m in _GITLAB_TOKEN_RE.finditer(line):
        _try_add(m.start(), m.end(), "gitlab_token")

    # 4. Anthropic API Key (must run before OpenAI to win overlapping sk-ant-* spans)
    for m in _ANTHROPIC_KEY_RE.finditer(line):
        _try_add(m.start(), m.end(), "anthropic_api_key")

    # 5. OpenAI API Key
    for m in _OPENAI_KEY_RE.finditer(line):
        body = m.group(1)
        if "---" in body or not _has_letter_and_digit(body) or _is_placeholder(body):
            continue
        _try_add(m.start(), m.end(), "openai_api_key")

    # 6. Google API Key
    for m in _GOOGLE_API_KEY_RE.finditer(line):
        _try_add(m.start(), m.end(), "google_api_key")

    # 7. Slack Token
    for m in _SLACK_TOKEN_RE.finditer(line):
        _try_add(m.start(), m.end(), "slack_token")

    # 8. Stripe Live Key (_test_ intentionally ignored)
    for m in _STRIPE_LIVE_KEY_RE.finditer(line):
        _try_add(m.start(), m.end(), "stripe_live_key")

    # 9. HTTP Authorization Bearer / Basic
    for m in _HTTP_AUTH_RE.finditer(line):
        scheme = m.group(1)
        token = m.group(2)
        if _is_placeholder(token):
            continue
        if scheme == "Bearer":
            if not _has_letter_and_digit(token):
                continue
        else:
            try:
                decoded = base64.b64decode(token, validate=True).decode("utf-8")
            except Exception:
                continue
            if ":" not in decoded:
                continue
            _user, password = decoded.split(":", 1)
            if not password or _is_placeholder(password):
                continue
        _try_add(m.start(), m.end(), "http_auth_credential")

    # 10. Database / broker URI with plaintext password
    for m in _DB_URI_RE.finditer(line):
        password = m.group(1)
        if _is_placeholder(password):
            continue
        _try_add(m.start(), m.end(), "db_uri_password")

    claimed.sort(key=lambda item: item[0])
    return claimed


def scan_text(text: str, *, region: str = "text") -> list[SecretFinding]:
    """Scan raw text and return deduplicated metadata-only findings."""
    if not text:
        return []

    raw_lines = _split_lines_keep_endings(text)
    lines_no_eol = [line.rstrip("\r\n") for line in raw_lines]
    findings: list[SecretFinding] = []
    seen: set[tuple[str, int, str]] = set()

    for idx, line in enumerate(lines_no_eol):
        line_num = idx + 1
        if _PEM_HEADER_RE.match(line) is not None and _is_confirmed_pem_block(
            lines_no_eol, idx
        ):
            key = (region, line_num, "private_key_block")
            if key not in seen:
                seen.add(key)
                findings.append(
                    SecretFinding(
                        rule_id="private_key_block",
                        region=region,
                        line=line_num,
                    )
                )

        for _start, _end, rule_id in _find_line_matches(line):
            key = (region, line_num, rule_id)
            if key not in seen:
                seen.add(key)
                findings.append(
                    SecretFinding(
                        rule_id=rule_id,
                        region=region,
                        line=line_num,
                    )
                )

    return findings


def scan_card_text(text: str) -> list[SecretFinding]:
    """Scan a full Markdown card, separating frontmatter and body line numbers."""
    has_fm, _open_line, _close_line, fm_lines, body, _eol = _extract_frontmatter_parts(
        text
    )
    findings: list[SecretFinding] = []
    if has_fm and fm_lines:
        # Frontmatter lines start at line 2 of the file (after opening '---'),
        # so keep 1-based line numbers within the frontmatter block (line 1 = first key).
        fm_text = "\n".join(fm_lines) + "\n"
        findings.extend(scan_text(fm_text, region="frontmatter"))
    findings.extend(scan_text(body, region="body"))
    return findings


def format_findings(findings: Sequence[SecretFinding], *, limit: int = 10) -> str:
    """Format findings as safe metadata-only summary without echoing any secret text."""
    deduped: list[SecretFinding] = []
    seen: set[tuple[str, int, str]] = set()
    for item in findings:
        key = (item.region, item.line, item.rule_id)
        if key not in seen:
            seen.add(key)
            deduped.append(item)

    shown = deduped[: max(1, limit)]
    parts = [f"{item.region} L{item.line} ({item.rule_id})" for item in shown]
    remainder = len(deduped) - len(shown)
    if remainder > 0:
        parts.append(f"and {remainder} more")
    return ", ".join(parts)


def redact_text(text: str, placeholder: str = "[redacted]") -> str:
    """Replace matched secrets in text with placeholder (used for mem_index snippets)."""
    if not text:
        return ""

    raw_lines = _split_lines_keep_endings(text)
    lines_no_eol = [line.rstrip("\r\n") for line in raw_lines]
    out: list[str] = []
    in_pem_until = -1

    for idx, raw_line in enumerate(raw_lines):
        line = lines_no_eol[idx]
        eol = raw_line[len(line) :]

        if idx <= in_pem_until:
            if _PEM_END_RE.match(line) is not None:
                in_pem_until = -1
            continue

        if _PEM_HEADER_RE.match(line) is not None and _is_confirmed_pem_block(
            lines_no_eol, idx
        ):
            out.append(placeholder + eol)
            # Redact up to matching END line (or at most 64 lines if unclosed)
            end_idx = min(len(raw_lines) - 1, idx + 64)
            for scan_i in range(idx + 1, end_idx + 1):
                if _PEM_END_RE.match(lines_no_eol[scan_i]) is not None:
                    end_idx = scan_i
                    break
            in_pem_until = end_idx
            continue

        matches = _find_line_matches(line)
        if not matches:
            out.append(raw_line)
            continue

        rebuilt: list[str] = []
        pos = 0
        for start, end, _rule_id in matches:
            rebuilt.append(line[pos:start])
            rebuilt.append(placeholder)
            pos = end
        rebuilt.append(line[pos:])
        out.append("".join(rebuilt) + eol)

    return "".join(out)
