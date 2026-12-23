"""Repository hygiene and open-source release readiness checks."""

from __future__ import annotations

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
THIS_FILE = Path(__file__).resolve()


def _read_utf8_no_bom(path: Path) -> str:
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM found in {path}"
    return raw.decode("utf-8")


def _iter_public_files() -> list[Path]:
    targets: list[Path] = []
    for rel in ("src", "templates", "tests", "docs", ".github"):
        base = REPO_ROOT / rel
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
                continue
            if path.resolve() == THIS_FILE:
                continue
            targets.append(path)
    readme = REPO_ROOT / "README.md"
    if readme.is_file():
        targets.append(readme)
    return targets


def test_oss_files_exist_and_valid() -> None:
    """README.md, LICENSE (Apache 2.0), and cross-platform GitHub Actions CI exist and are valid UTF-8."""
    readme = REPO_ROOT / "README.md"
    assert readme.is_file(), "Missing README.md at repository root"
    readme_text = _read_utf8_no_bom(readme)
    assert len(readme_text.strip()) > 200
    assert "external" in readme_text
    assert "in_repo" in readme_text or "in-repo" in readme_text
    assert "Apache" in readme_text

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


def test_no_personal_paths_or_private_names_in_public_files() -> None:
    """Public source, template, test, CI, and README files contain zero personal paths or private names."""
    personal_user = "156" + "80"
    forbidden_exact = (
        personal_user,
        f"C:\\Users\\{personal_user}",
        f"C:/Users/{personal_user}",
    )
    forbidden_case_insensitive = (
        "blaze" + "brain",
    )

    offenders: list[str] = []
    for path in _iter_public_files():
        text = _read_utf8_no_bom(path)
        rel = path.relative_to(REPO_ROOT).as_posix()
        for token in forbidden_exact:
            if token in text:
                offenders.append(f"{rel}: contains forbidden token '{token}'")
        lowered = text.lower()
        for token in forbidden_case_insensitive:
            if token in lowered:
                offenders.append(f"{rel}: contains forbidden private name '{token}'")

    assert not offenders, "Sanitization violations found:\n" + "\n".join(offenders)
