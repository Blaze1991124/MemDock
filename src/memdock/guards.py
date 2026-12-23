"""Core invariant guard and fail-closed external guard runner."""

from __future__ import annotations

from pathlib import Path
import subprocess

from memdock.cards import L1_VALID_VALIDITY, load_card, scan_space_cards
from memdock.config import SpaceBinding
from memdock.errors import ErrorCode, MemDockError
from memdock.security import assert_within_root

_UTF8_BOM = b"\xef\xbb\xbf"


def run_core_guard(
    space_id: str,
    space_root: Path,
    card_path: Path,
    memory_home: Path,
) -> None:
    """Verify structural, encoding, layer, parent, and uniqueness invariants for a card."""
    try:
        resolved_card_path = assert_within_root(card_path, space_root)
    except MemDockError as exc:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Card failed schema or containment verification.",
        ) from exc

    try:
        raw_bytes = resolved_card_path.read_bytes()
    except OSError as exc:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Card file could not be read for verification.",
        ) from exc

    if raw_bytes.startswith(_UTF8_BOM):
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Card file must be UTF-8 without BOM.",
        )

    try:
        raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Card file is not valid UTF-8.",
        ) from exc

    try:
        card = load_card(space_id, space_root, resolved_card_path)
    except MemDockError as exc:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Card failed schema or containment verification.",
        ) from exc

    if not card.id:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Card must have a non-empty id.",
        )

    if card.layer_conflict:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Card frontmatter layer conflicts with its managed directory.",
        )

    if card.layer == "L1" and card.validity not in L1_VALID_VALIDITY:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            f"L1 card validity must be one of: {', '.join(sorted(L1_VALID_VALIDITY))}.",
        )

    try:
        space_cards = scan_space_cards(memory_home, space_id, space_root=space_root)
    except MemDockError as exc:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Failed to scan space cards during verification.",
        ) from exc

    seen_ids: set[str] = set()
    for item in space_cards:
        if not item.id:
            continue
        if item.id in seen_ids:
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                f"Duplicate card ID '{item.id}' detected in space.",
            )
        seen_ids.add(item.id)

    if card.layer == "L2" and card.parent_id and card.parent_id not in seen_ids:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "L2 card parent_id does not resolve to an existing card in this space.",
        )


def run_external_guard(
    binding: SpaceBinding,
    space_root: Path,
    card_path: Path,
    action: str,
) -> None:
    """Run an optional external guard command in fail-closed mode."""
    if binding.guard_command is None:
        return

    cmd = [
        *binding.guard_command,
        "--space-id",
        binding.space_id,
        "--space-root",
        str(space_root),
        "--card",
        str(card_path),
        "--action",
        action,
    ]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=binding.guard_timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "External guard timed out.",
        ) from None
    except (FileNotFoundError, OSError, UnicodeDecodeError):
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "External guard could not be executed cleanly.",
        ) from None

    if result.returncode != 0:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            f"External guard rejected the {action} operation (exit code {result.returncode}).",
        )
