"""Ensure bundled runtime scripts stay byte-for-byte in sync with templates/."""

from __future__ import annotations

from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent

SYNC_PAIRS = (
    (
        "src/memdock/bundled/mem_write_gate.py",
        "templates/workspace-plugin/hooks/mem_write_gate.py",
    ),
    (
        "src/memdock/bundled/work_l0_guard.py",
        "templates/guards/work_l0_guard.py",
    ),
)


@pytest.mark.parametrize(("bundled_rel", "template_rel"), SYNC_PAIRS)
def test_bundled_script_matches_template_bytes(bundled_rel: str, template_rel: str) -> None:
    bundled_path = REPO_ROOT / bundled_rel
    template_path = REPO_ROOT / template_rel

    assert bundled_path.is_file(), f"Missing bundled script: {bundled_rel}"
    assert template_path.is_file(), f"Missing template script: {template_rel}"

    assert bundled_path.read_bytes() == template_path.read_bytes(), (
        f"Byte drift detected between {bundled_rel} and {template_rel}. "
        "Update both files together."
    )
