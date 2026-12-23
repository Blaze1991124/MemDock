"""Repository hygiene and open-source release readiness checks."""

from __future__ import annotations

import os
from pathlib import Path
import re
from urllib.parse import unquote

from memdock.secret_scan import format_findings, scan_text


REPO_ROOT = Path(__file__).resolve().parent.parent
THIS_FILE = Path(__file__).resolve()

_WIN_USER_PATH_RE = re.compile(
    r"(?<![A-Za-z])[A-Za-z]:[/\\]Users[/\\]([^/\\<>:\"'\s]+)",
    re.IGNORECASE,
)
_POSIX_USER_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9._-])/(?:Users|home)/([^/\\<>:\"'\s]+)",
)
_ALLOWED_PLACEHOLDER_USERS = frozenset(
    {
        "alice",
        "alice smith",
        "bob",
        "charlie",
        "demo",
        "example",
        "name",
        "placeholder",
        "runner",
        "test",
        "user",
        "username",
        "you",
        "your",
        "your-name",
        "your_name",
        "your-user",
        "your_user",
        "yourname",
    }
)


def _read_utf8_no_bom(path: Path) -> str:
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM found in {path}"
    return raw.decode("utf-8")


_SKIP_SUFFIXES = frozenset(
    {".pyc", ".pyo", ".gif", ".png", ".jpg", ".jpeg", ".webp", ".ico"}
)


def _iter_public_files() -> list[Path]:
    targets: list[Path] = []
    for rel in ("src", "templates", "tests", "docs", ".github"):
        base = REPO_ROOT / rel
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts or path.suffix.lower() in _SKIP_SUFFIXES:
                continue
            if path.resolve() == THIS_FILE:
                continue
            targets.append(path)
    for root_doc in (
        "README.md",
        "README.zh-CN.md",
        "AGENTS.md",
        "SECURITY.md",
        "CONTRIBUTING.md",
        "CHANGELOG.md",
    ):
        doc_path = REPO_ROOT / root_doc
        if doc_path.is_file():
            targets.append(doc_path)
    return targets


def _extra_forbidden_patterns() -> list[str]:
    raw = os.environ.get("MEMDOCK_HYGIENE_EXTRA_PATTERNS", "")
    patterns: list[str] = []
    for token in re.split(r"[,\r\n]+", raw):
        cleaned = token.strip().lower()
        if cleaned:
            patterns.append(cleaned)
    return patterns


def test_oss_files_exist_and_valid() -> None:
    """README.md, LICENSE (Apache 2.0), and cross-platform GitHub Actions CI exist and are valid UTF-8."""
    readme = REPO_ROOT / "README.md"
    assert readme.is_file(), "Missing README.md at repository root"
    readme_text = _read_utf8_no_bom(readme)
    assert len(readme_text.strip()) > 200
    assert "external" in readme_text
    assert "in_repo" in readme_text or "in-repo" in readme_text
    assert "Apache" in readme_text

    readme_zh = REPO_ROOT / "README.zh-CN.md"
    assert readme_zh.is_file(), "Missing README.zh-CN.md at repository root"
    readme_zh_text = _read_utf8_no_bom(readme_zh)
    assert len(readme_zh_text.strip()) > 200
    assert "external" in readme_zh_text
    assert "in_repo" in readme_zh_text or "in-repo" in readme_zh_text
    assert "Apache" in readme_zh_text

    license_file = REPO_ROOT / "LICENSE"
    assert license_file.is_file(), "Missing LICENSE at repository root"
    license_text = _read_utf8_no_bom(license_file)
    assert "Apache License" in license_text
    assert "Version 2.0" in license_text

    ci_file = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    assert ci_file.is_file(), "Missing .github/workflows/ci.yml"
    ci_text = _read_utf8_no_bom(ci_file)
    for required in ("ubuntu-latest", "macos-latest", "windows-latest", "pytest"):
        assert required in ci_text, f"Missing '{required}' in .github/workflows/ci.yml"


def test_no_personal_paths_or_credentials_in_public_files() -> None:
    """Public files contain no non-placeholder user paths, credentials, or local extra patterns."""
    extra_patterns = _extra_forbidden_patterns()
    offenders: list[str] = []

    for path in _iter_public_files():
        text = _read_utf8_no_bom(path)
        rel = path.relative_to(REPO_ROOT).as_posix()

        for pattern, label in (
            (_WIN_USER_PATH_RE, "windows user path"),
            (_POSIX_USER_PATH_RE, "posix user path"),
        ):
            for match in pattern.finditer(text):
                username = unquote(match.group(1)).strip().lower()
                if username not in _ALLOWED_PLACEHOLDER_USERS:
                    offenders.append(f"{rel}: contains non-placeholder {label}")

        findings = scan_text(text)
        if findings:
            offenders.append(f"{rel}: potential credential ({format_findings(findings)})")

        if extra_patterns:
            lowered = text.lower()
            for token in extra_patterns:
                if token in lowered:
                    offenders.append(f"{rel}: matched MEMDOCK_HYGIENE_EXTRA_PATTERNS entry")

    assert not offenders, "Sanitization violations found:\n" + "\n".join(offenders)
