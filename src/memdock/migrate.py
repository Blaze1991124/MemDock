"""Offline read-only inspection, staging, and Markdown/Obsidian import CLI."""

from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import nullcontext, suppress
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
from typing import Any

from memdock.cards import (
    L1_VALID_VALIDITY,
    MANAGED_DIR_TO_LAYER,
    VALID_VISIBILITIES,
    Card,
    load_card,
    scan_space_cards,
)
from memdock.errors import ErrorCode, MemDockError
from memdock.frontmatter import parse_document, update_frontmatter_lines
from memdock.index import ScanIndexBackend
from memdock.secret_scan import format_findings, scan_card_text
from memdock.writer import FileLock

INDEX_FILENAMES: frozenset[str] = frozenset({"MEMORY_INDEX.md", "L1_CATALOG.md"})
_INDEX_FILENAMES_UPPER: frozenset[str] = frozenset(name.upper() for name in INDEX_FILENAMES)
_SPACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_UTF8_BOM = b"\xef\xbb\xbf"


def _log(level: str, message: str) -> None:
    line = f"[{level}] {message}\n"
    buf = getattr(sys.stderr, "buffer", None)
    if buf is not None:
        buf.write(line.encode("utf-8", errors="replace"))
        buf.flush()
    else:
        sys.stderr.write(line)
        sys.stderr.flush()


def _emit_text(text: str) -> None:
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        buf.write(text.encode("utf-8"))
        buf.flush()
    else:
        sys.stdout.write(text)
        sys.stdout.flush()


def _validate_source_dir(source_dir: Path) -> Path:
    if not source_dir.is_dir():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Source directory does not exist or is not a directory.",
        )
    return Path(os.path.realpath(os.fspath(source_dir)))


def _validate_space_id(space_id: str) -> str:
    if not isinstance(space_id, str) or not _SPACE_ID_RE.fullmatch(space_id):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Invalid space_id: {space_id!r}",
        )
    return space_id


def _is_inside_or_equal(candidate: Path, root: Path) -> bool:
    cand_norm = os.path.normcase(os.path.realpath(os.fspath(candidate)))
    root_norm = os.path.normcase(os.path.realpath(os.fspath(root)))
    try:
        return os.path.commonpath([cand_norm, root_norm]) == root_norm
    except ValueError:
        return False


def _is_in_private_subdir(rel: Path) -> bool:
    return any(part.lower() == "private" for part in rel.parts[1:-1])


def _allocate_card_id(space_id: str, rel_posix: str, used_ids: set[str]) -> str:
    digest = hashlib.sha256(f"{space_id}:{rel_posix}".encode("utf-8")).hexdigest()
    for length in range(8, len(digest) + 1):
        candidate = f"m_{digest[:length]}"
        if candidate not in used_ids:
            used_ids.add(candidate)
            return candidate
    suffix = 2
    while True:
        candidate = f"m_{digest}_{suffix}"
        if candidate not in used_ids:
            used_ids.add(candidate)
            return candidate
        suffix += 1


def _collect_all_active_ids(
    backend: ScanIndexBackend,
    space_id: str,
    layer: str,
) -> set[str]:
    found: set[str] = set()
    cursor: str | None = None
    while True:
        page = backend.search(space_id, layer=layer, limit=10, cursor=cursor)
        for entry in page.items:
            found.add(entry.id)
        if page.next_cursor is None:
            return found
        cursor = page.next_cursor


def inspect_legacy_memory(source_dir: Path) -> dict[str, Any]:
    """Perform a strictly read-only schema and count audit of a legacy memory directory."""
    resolved_source = _validate_source_dir(source_dir)

    total_markdown_files = 0
    l0_active_count = 0
    l0_closed_count = 0
    l0_standard_count = 0
    l1_total_count = 0
    l1_current_count = 0
    l1_non_current_count = 0
    l1_validity_breakdown: dict[str, int] = defaultdict(int)
    l2_count = 0
    index_files: list[str] = []
    unclassified_files: list[str] = []
    missing_id_count = 0
    missing_business_fact_as_of_count = 0
    layer_conflict_files: list[str] = []
    error_files: list[dict[str, str]] = []
    stem_to_paths: dict[str, list[str]] = defaultdict(list)
    id_to_paths: dict[str, list[str]] = defaultdict(list)

    for current_root, dirnames, filenames in os.walk(resolved_source, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        current_dir = Path(current_root)
        for filename in sorted(filenames):
            if filename.startswith(".") or not filename.lower().endswith(".md"):
                continue

            file_path = current_dir / filename
            rel = file_path.relative_to(resolved_source)
            rel_posix = rel.as_posix()
            total_markdown_files += 1

            if len(rel.parts) == 1 and filename.upper() in _INDEX_FILENAMES_UPPER:
                index_files.append(filename)
                continue

            is_managed_card = (
                len(rel.parts) >= 2
                and rel.parts[0] in MANAGED_DIR_TO_LAYER
                and filename.upper() not in _INDEX_FILENAMES_UPPER
                and not _is_in_private_subdir(rel)
            )
            if not is_managed_card:
                unclassified_files.append(rel_posix)
                continue

            try:
                card = load_card(
                    space_id="__inspect__",
                    space_root=resolved_source,
                    file_path=file_path,
                )
            except MemDockError as exc:
                error_files.append({"path": rel_posix, "error": f"{exc.code}: {exc.message}"})
                continue
            except (OSError, UnicodeDecodeError) as exc:
                error_files.append({"path": rel_posix, "error": f"{type(exc).__name__}: {exc}"})
                continue

            if card.layer == "L0":
                if card.managed_dir == "L0_Active":
                    l0_active_count += 1
                elif card.managed_dir == "L0_Closed":
                    l0_closed_count += 1
                else:
                    l0_standard_count += 1
            elif card.layer == "L1":
                l1_total_count += 1
                validity_key = (card.validity or "").lower() or "<missing>"
                l1_validity_breakdown[validity_key] += 1
                if card.is_active:
                    l1_current_count += 1
                else:
                    l1_non_current_count += 1
            elif card.layer == "L2":
                l2_count += 1

            if card.id is None:
                missing_id_count += 1
            else:
                id_to_paths[card.id].append(rel_posix)

            if card.business_fact_as_of is None:
                missing_business_fact_as_of_count += 1

            if card.layer_conflict:
                layer_conflict_files.append(rel_posix)

            stem_to_paths[file_path.stem].append(rel_posix)

    return {
        "total_markdown_files": total_markdown_files,
        "l0_active_count": l0_active_count,
        "l0_closed_count": l0_closed_count,
        "l0_standard_count": l0_standard_count,
        "l0_total_count": l0_active_count + l0_closed_count + l0_standard_count,
        "l1_total_count": l1_total_count,
        "l1_current_count": l1_current_count,
        "l1_non_current_count": l1_non_current_count,
        "l1_validity_breakdown": dict(sorted(l1_validity_breakdown.items())),
        "l2_count": l2_count,
        "index_files": sorted(index_files),
        "unclassified_files": sorted(unclassified_files),
        "missing_id_count": missing_id_count,
        "missing_business_fact_as_of_count": missing_business_fact_as_of_count,
        "layer_conflict_files": sorted(layer_conflict_files),
        "error_files": sorted(error_files, key=lambda item: item["path"]),
        "duplicate_stems": sorted(
            stem for stem, paths in stem_to_paths.items() if len(paths) > 1
        ),
        "duplicate_ids": sorted(
            cid for cid, paths in id_to_paths.items() if len(paths) > 1
        ),
    }


def _collect_stage_candidates(
    resolved_source: Path,
    space_id: str,
) -> tuple[list[tuple[str, Path, Card]], list[str]]:
    skipped_index_files: list[str] = []
    for entry in sorted(resolved_source.iterdir(), key=lambda p: p.name):
        if entry.is_file() and entry.name.upper() in _INDEX_FILENAMES_UPPER:
            skipped_index_files.append(entry.name)

    candidates: list[tuple[str, Path, Card]] = []
    for managed_dir in sorted(MANAGED_DIR_TO_LAYER):
        managed_path = resolved_source / managed_dir
        if not managed_path.is_dir():
            continue
        for current_root, dirnames, filenames in os.walk(managed_path, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames if not d.startswith(".") and d.lower() != "private"
            )
            current_dir = Path(current_root)
            for filename in sorted(filenames):
                if filename.startswith(".") or not filename.lower().endswith(".md"):
                    continue
                file_path = current_dir / filename
                rel = file_path.relative_to(resolved_source)
                if filename.upper() in _INDEX_FILENAMES_UPPER:
                    skipped_index_files.append(rel.as_posix())
                    continue
                card = load_card(
                    space_id=space_id,
                    space_root=resolved_source,
                    file_path=file_path,
                )
                candidates.append((rel.as_posix(), file_path, card))

    candidates.sort(key=lambda item: item[0])
    return candidates, sorted(skipped_index_files)


def _verify_staged_space(
    resolved_target: Path,
    space_id: str,
    staged_rel_paths: list[str],
    expected_counts: dict[str, int],
    expected_active_ids: dict[str, set[str]],
    *,
    verify_index: bool | None = None,
) -> None:
    seen_ids: set[str] = set()
    actual_l0_active = 0
    actual_l0_closed = 0
    actual_l1_current = 0
    actual_l1_non_current = 0

    for rel_posix in staged_rel_paths:
        staged_path = resolved_target / Path(*rel_posix.split("/"))
        card = load_card(space_id=space_id, space_root=resolved_target, file_path=staged_path)
        if not card.id:
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                f"Staged card is missing an ID: {rel_posix}",
            )
        if card.id in seen_ids:
            raise MemDockError(
                ErrorCode.DUPLICATE_ID,
                f"Duplicate card ID '{card.id}' found in staged space '{space_id}'.",
            )
        seen_ids.add(card.id)

        if card.layer == "L0":
            if card.managed_dir == "L0_Active":
                actual_l0_active += 1
            elif card.managed_dir == "L0_Closed":
                actual_l0_closed += 1
        elif card.layer == "L1":
            if card.is_active:
                actual_l1_current += 1
            else:
                actual_l1_non_current += 1

    actual_counts = {
        "staged_card_count": len(staged_rel_paths),
        "l0_active_count": actual_l0_active,
        "l0_closed_count": actual_l0_closed,
        "l1_current_count": actual_l1_current,
        "l1_non_current_count": actual_l1_non_current,
    }
    if actual_counts != expected_counts:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            f"Staged card counts mismatch: expected {expected_counts}, got {actual_counts}.",
        )

    should_verify_index = (
        verify_index
        if verify_index is not None
        else (resolved_target.parent.name == "spaces" and resolved_target.name == space_id)
    )
    if should_verify_index:
        backend = ScanIndexBackend(resolved_target.parent.parent)
        for layer in ("L0", "L1", "L2"):
            indexed_ids = _collect_all_active_ids(backend, space_id, layer)
            if indexed_ids != expected_active_ids[layer]:
                raise MemDockError(
                    ErrorCode.GUARD_FAILED,
                    f"Index verification mismatch for layer {layer} in space '{space_id}'.",
                )


def stage_legacy_memory(
    source_dir: Path,
    target_space_dir: Path,
    *,
    space_id: str = "work",
    dry_run: bool = False,
    allow_secrets: bool = False,
) -> dict[str, Any]:
    """Copy managed cards from source_dir into an empty target space without modifying source."""
    resolved_source = _validate_source_dir(source_dir)
    _validate_space_id(space_id)

    resolved_target = Path(os.path.realpath(os.fspath(target_space_dir)))
    if _is_inside_or_equal(resolved_target, resolved_source):
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Target space directory must not be equal to or inside source directory.",
        )

    target_lexists = os.path.lexists(target_space_dir)
    existed_empty_dir = False
    if not dry_run and target_lexists:
        if (
            os.path.islink(target_space_dir)
            or not target_space_dir.is_dir()
            or any(target_space_dir.iterdir())
        ):
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "Target space directory must be empty before staging.",
            )
        existed_empty_dir = True

    candidates, skipped_index_files = _collect_stage_candidates(resolved_source, space_id)
    used_ids: set[str] = set()
    for _rel_posix, _src_path, card in candidates:
        if card.id is not None:
            if card.id in used_ids:
                raise MemDockError(
                    ErrorCode.DUPLICATE_ID,
                    f"Duplicate card ID '{card.id}' found in source directory.",
                )
            used_ids.add(card.id)

    ids_assigned_count = 0
    l0_active_count = 0
    l0_closed_count = 0
    l1_current_count = 0
    l1_non_current_count = 0
    expected_active_ids: dict[str, set[str]] = {"L0": set(), "L1": set(), "L2": set()}
    staged_rel_paths: list[str] = []
    skipped_secrets = 0
    secret_findings_report: list[dict[str, Any]] = []
    allowed_secret_files: list[str] = []
    verified = False
    should_verify_index = (
        resolved_target.parent.name == "spaces" and resolved_target.name == space_id
    )

    stage_root: Path | None = None
    try:
        stage_space: Path | None = None
        if not dry_run:
            resolved_target.parent.mkdir(parents=True, exist_ok=True)
            stage_root = resolved_target.parent / f".memdock_stage_{secrets.token_hex(6)}"
            stage_space = stage_root / "spaces" / space_id
            stage_space.mkdir(parents=True, exist_ok=False)

        for rel_posix, src_path, card in candidates:
            raw_src_bytes = src_path.read_bytes()
            clean_src_bytes = (
                raw_src_bytes[3:] if raw_src_bytes.startswith(_UTF8_BOM) else raw_src_bytes
            )
            src_text = clean_src_bytes.decode("utf-8")
            findings = scan_card_text(src_text)
            if findings:
                summary = format_findings(findings)
                secret_findings_report.append(
                    {
                        "source": rel_posix,
                        "findings": [
                            {"rule": f.rule_id, "region": f.region, "line": f.line}
                            for f in findings
                        ],
                    }
                )
                if not allow_secrets:
                    skipped_secrets += 1
                    _log(
                        "WARN",
                        f"{rel_posix}: skipped, potential credential at {summary}.",
                    )
                    continue
                allowed_secret_files.append(rel_posix)
                _log(
                    "WARN",
                    f"{rel_posix}: allowed via --allow-secrets, potential credential at {summary}.",
                )

            effective_id = card.id
            out_bytes: bytes | None = None
            if effective_id is None:
                effective_id = _allocate_card_id(space_id, rel_posix, used_ids)
                ids_assigned_count += 1
                if not dry_run:
                    updated_text = update_frontmatter_lines(src_text, {"id": effective_id})
                    out_bytes = updated_text.encode("utf-8")
            elif not dry_run:
                out_bytes = clean_src_bytes

            if not dry_run and stage_space is not None and out_bytes is not None:
                dst_path = stage_space / Path(*rel_posix.split("/"))
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                dst_path.write_bytes(out_bytes)

            staged_rel_paths.append(rel_posix)
            if card.layer == "L0":
                if card.managed_dir == "L0_Active":
                    l0_active_count += 1
                elif card.managed_dir == "L0_Closed":
                    l0_closed_count += 1
            elif card.layer == "L1":
                if card.is_active:
                    l1_current_count += 1
                else:
                    l1_non_current_count += 1
            if card.is_active and card.layer in expected_active_ids:
                expected_active_ids[card.layer].add(effective_id)

        expected_counts = {
            "staged_card_count": len(staged_rel_paths),
            "l0_active_count": l0_active_count,
            "l0_closed_count": l0_closed_count,
            "l1_current_count": l1_current_count,
            "l1_non_current_count": l1_non_current_count,
        }

        if not dry_run and stage_space is not None:
            _verify_staged_space(
                stage_space,
                space_id,
                staged_rel_paths,
                expected_counts,
                expected_active_ids,
                verify_index=should_verify_index,
            )
            verified = True
            if existed_empty_dir:
                resolved_target.rmdir()
                try:
                    os.replace(stage_space, resolved_target)
                except OSError:
                    resolved_target.mkdir(exist_ok=True)
                    raise
            else:
                os.replace(stage_space, resolved_target)
    finally:
        if stage_root is not None:
            shutil.rmtree(stage_root, ignore_errors=True)

    report: dict[str, Any] = {
        "space_id": space_id,
        "dry_run": dry_run,
        "staged_card_count": len(staged_rel_paths),
        "ids_assigned_count": ids_assigned_count,
        "skipped_index_files": skipped_index_files,
        "l0_active_count": l0_active_count,
        "l0_closed_count": l0_closed_count,
        "l1_current_count": l1_current_count,
        "l1_non_current_count": l1_non_current_count,
        "verified": verified,
    }
    if secret_findings_report or allow_secrets:
        report["skipped_secrets"] = skipped_secrets
        report["secret_findings"] = secret_findings_report
        report["allowed_secret_files"] = allowed_secret_files
    return report


def _clean_import_str(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text if text else None


def _derive_import_filename(
    rel: Path,
    rel_posix: str,
    basename_counts: dict[str, int],
    used_filenames: set[str],
) -> str:
    """Derive a deterministic, non-colliding flat `.md` filename inside target_layer."""
    ext = ".md"
    stem = rel.stem
    norm_base = os.path.normcase(rel.name)
    if basename_counts.get(norm_base, 0) == 1 and norm_base not in used_filenames:
        candidate = f"{stem}{ext}"
    elif len(rel.parts) > 1:
        parent_prefix = "__".join(rel.parts[:-1])
        candidate = f"{parent_prefix}__{stem}{ext}"
    else:
        candidate = f"{stem}{ext}"

    if os.path.normcase(candidate) in used_filenames:
        short_hash = hashlib.sha256(rel_posix.encode("utf-8")).hexdigest()[:6]
        base_stem = candidate[:-3]
        candidate = f"{base_stem}_{short_hash}{ext}"
        counter = 2
        while os.path.normcase(candidate) in used_filenames:
            candidate = f"{base_stem}_{short_hash}_{counter}{ext}"
            counter += 1

    used_filenames.add(os.path.normcase(candidate))
    return candidate


def import_markdown_directory(
    *,
    source_dir: Path,
    target_space_root: Path,
    memory_home: Path,
    space_id: str,
    target_layer: str = "L1",
    dry_run: bool = False,
    allow_secrets: bool = False,
) -> dict[str, Any]:
    """Import generic Markdown/Obsidian notes into an initialized or new space.

    Never modifies source_dir or overwrites existing cards. Conflicting frontmatter
    (id/layer/validity) is losslessly backed up to imported_* fields on copied files.
    """
    if target_layer not in {"L1", "L2"}:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Invalid target_layer {target_layer!r}: expected 'L1' or 'L2'.",
        )
    _validate_space_id(space_id)
    if space_id.lower() == "private":
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Reserved space_id 'private' is not allowed.",
        )

    resolved_source = _validate_source_dir(source_dir)
    resolved_target = Path(os.path.realpath(os.fspath(target_space_root)))
    resolved_home = Path(os.path.realpath(os.fspath(memory_home)))

    if _is_inside_or_equal(resolved_target, resolved_source) or _is_inside_or_equal(
        resolved_source, resolved_target
    ):
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Source directory and target space directory must not overlap.",
        )

    # Recursively collect non-hidden, non-symlink .md files under source_dir.
    source_files: list[tuple[Path, str, Path]] = []
    skipped_hidden = 0
    skipped_count = 0

    for current_root, dirnames, filenames in os.walk(resolved_source, followlinks=False):
        current_dir = Path(current_root)
        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            dir_path = current_dir / dirname
            if dirname.startswith("."):
                skipped_hidden += 1
                skipped_count += 1
                continue
            if dir_path.is_symlink():
                skipped_count += 1
                continue
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            file_path = current_dir / filename
            if filename.startswith("."):
                skipped_hidden += 1
                skipped_count += 1
                continue
            if file_path.is_symlink():
                skipped_count += 1
                continue
            if not filename.lower().endswith(".md"):
                skipped_count += 1
                continue
            rel = file_path.relative_to(resolved_source)
            source_files.append((rel, rel.as_posix(), file_path))

    source_files.sort(key=lambda item: item[1])

    basename_counts: dict[str, int] = defaultdict(int)
    for rel, _rel_posix, _src_path in source_files:
        basename_counts[os.path.normcase(rel.name)] += 1

    if dry_run:
        lock_ctx: Any = nullcontext()
    else:
        locks_dir = resolved_home / "private" / "locks"
        locks_dir.mkdir(parents=True, exist_ok=True)
        lock_ctx = FileLock(locks_dir / f"space_{space_id}.lock")

    today_str = date.today().isoformat()
    warnings: list[str] = []
    skipped_secrets = 0
    secret_findings_report: list[dict[str, Any]] = []
    allowed_secret_files: list[str] = []
    planned_items: list[tuple[Path, str, bytes]] = []

    with lock_ctx:
        used_ids: set[str] = set()
        if resolved_target.is_dir():
            existing_cards = scan_space_cards(
                resolved_home, space_id, space_root=resolved_target
            )
            for card in existing_cards:
                if card.id:
                    used_ids.add(card.id)

        layer_dir = resolved_target / target_layer
        used_filenames: set[str] = set()
        if layer_dir.is_dir():
            for entry in layer_dir.iterdir():
                used_filenames.add(os.path.normcase(entry.name))

        for rel, rel_posix, src_path in source_files:
            raw_bytes = src_path.read_bytes()
            if raw_bytes.startswith(_UTF8_BOM):
                raw_bytes = raw_bytes[3:]
            try:
                raw_text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Source file is not valid UTF-8: {rel_posix}",
                ) from exc

            findings = scan_card_text(raw_text)
            if findings:
                summary = format_findings(findings)
                secret_findings_report.append(
                    {
                        "source": rel_posix,
                        "findings": [
                            {"rule": f.rule_id, "region": f.region, "line": f.line}
                            for f in findings
                        ],
                    }
                )
                if not allow_secrets:
                    skipped_secrets += 1
                    skipped_count += 1
                    msg = f"{rel_posix}: skipped, potential credential at {summary}."
                    warnings.append(msg)
                    _log("WARN", msg)
                    continue
                allowed_secret_files.append(rel_posix)
                msg = (
                    f"{rel_posix}: allowed via --allow-secrets, "
                    f"potential credential at {summary}."
                )
                warnings.append(msg)
                _log("WARN", msg)

            parsed = parse_document(raw_text)
            fm = dict(parsed.frontmatter) if isinstance(parsed.frontmatter, dict) else {}
            updates: dict[str, Any] = {}

            # 1. id normalization & collision backup
            orig_id = _clean_import_str(fm.get("id"))
            if orig_id is None:
                new_id = _allocate_card_id(space_id, rel_posix, used_ids)
                updates["id"] = new_id
            elif orig_id in used_ids:
                updates["imported_id"] = orig_id
                new_id = _allocate_card_id(space_id, rel_posix, used_ids)
                updates["id"] = new_id
                msg = (
                    f"{rel_posix}: colliding id '{orig_id}' backed up to "
                    f"imported_id and reassigned '{new_id}'."
                )
                warnings.append(msg)
                _log("WARN", msg)
            else:
                used_ids.add(orig_id)

            # 2. layer normalization & conflict backup
            orig_layer = _clean_import_str(fm.get("layer"))
            if orig_layer is not None and orig_layer != target_layer:
                updates["imported_layer"] = orig_layer
                msg = (
                    f"{rel_posix}: conflicting layer '{orig_layer}' backed up to "
                    f"imported_layer and normalized to '{target_layer}'."
                )
                warnings.append(msg)
                _log("WARN", msg)
            if orig_layer != target_layer:
                updates["layer"] = target_layer

            # 3. validity normalization & invalid backup
            orig_validity = _clean_import_str(fm.get("validity"))
            if orig_validity is None:
                updates["validity"] = "current"
            elif orig_validity.lower() not in L1_VALID_VALIDITY:
                updates["imported_validity"] = orig_validity
                updates["validity"] = "current"
                msg = (
                    f"{rel_posix}: invalid validity '{orig_validity}' backed up to "
                    "imported_validity and normalized to 'current'."
                )
                warnings.append(msg)
                _log("WARN", msg)

            # 4. title, visibility, updated defaults
            if _clean_import_str(fm.get("title")) is None:
                updates["title"] = src_path.stem

            orig_vis = _clean_import_str(fm.get("visibility"))
            if orig_vis is None or orig_vis.lower() not in VALID_VISIBILITIES:
                updates["visibility"] = "private"

            if _clean_import_str(fm.get("updated")) is None:
                updates["updated"] = today_str

            out_text = update_frontmatter_lines(raw_text, updates)
            if not out_text.endswith("\n"):
                out_text += "\n"
            out_bytes = out_text.encode("utf-8")

            dst_filename = _derive_import_filename(
                rel, rel_posix, basename_counts, used_filenames
            )
            dst_path = layer_dir / dst_filename
            planned_items.append((dst_path, f"{target_layer}/{dst_filename}", out_bytes))

        if dry_run:
            return {
                "space_id": space_id,
                "target_layer": target_layer,
                "target_space_root": str(resolved_target),
                "dry_run": True,
                "imported_count": len(planned_items),
                "planned_files": [rel_dst for _dst, rel_dst, _data in planned_items],
                "skipped_count": skipped_count,
                "skipped_hidden": skipped_hidden,
                "skipped_secrets": skipped_secrets,
                "secret_findings": secret_findings_report,
                "allowed_secret_files": allowed_secret_files,
                "warning_count": len(warnings),
                "warnings": warnings,
            }

        created_paths: list[Path] = []
        created_layer_dir = not layer_dir.exists()
        try:
            layer_dir.mkdir(parents=True, exist_ok=True)
            for dst_path, _rel_dst, out_bytes in planned_items:
                if dst_path.exists():
                    raise MemDockError(
                        ErrorCode.GUARD_FAILED,
                        f"Refusing to overwrite existing card: {dst_path.name}",
                    )
                dst_path.write_bytes(out_bytes)
                created_paths.append(dst_path)

            # Post-write verification: every created card loads cleanly and space has zero duplicate IDs.
            for created_path in created_paths:
                card = load_card(space_id, resolved_target, created_path)
                if not card.id:
                    raise MemDockError(
                        ErrorCode.GUARD_FAILED,
                        f"Imported card is missing an ID: {created_path.name}",
                    )

            all_cards = scan_space_cards(
                resolved_home, space_id, space_root=resolved_target
            )
            seen_ids: set[str] = set()
            for card in all_cards:
                if card.id is None:
                    continue
                if card.id in seen_ids:
                    raise MemDockError(
                        ErrorCode.DUPLICATE_ID,
                        f"Duplicate card ID '{card.id}' detected after import into '{space_id}'.",
                    )
                seen_ids.add(card.id)
        except Exception:
            for created_path in reversed(created_paths):
                with suppress(OSError):
                    created_path.unlink(missing_ok=True)
            if created_layer_dir:
                with suppress(OSError):
                    layer_dir.rmdir()
            raise

    return {
        "space_id": space_id,
        "target_layer": target_layer,
        "target_space_root": str(resolved_target),
        "dry_run": False,
        "imported_count": len(created_paths),
        "imported_files": [rel_dst for _dst, rel_dst, _data in planned_items],
        "skipped_count": skipped_count,
        "skipped_hidden": skipped_hidden,
        "skipped_secrets": skipped_secrets,
        "secret_findings": secret_findings_report,
        "allowed_secret_files": allowed_secret_files,
        "warning_count": len(warnings),
        "warnings": warnings,
    }


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for `memdock-migrate`."""
    parser = argparse.ArgumentParser(
        prog="memdock-migrate",
        description="Read-only inspection and staging utility for legacy L0/L1 memory.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    inspect_parser = subparsers.add_parser(
        "inspect",
        help="Read-only count and schema inspection of a legacy memory directory.",
    )
    inspect_parser.add_argument(
        "--source",
        required=True,
        type=Path,
        help="Path to legacy memory directory (strictly read-only).",
    )
    inspect_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit inspection report as JSON to stdout.",
    )

    stage_parser = subparsers.add_parser(
        "stage",
        help="Stage managed cards into an empty target space directory without altering source.",
    )
    stage_parser.add_argument(
        "--source",
        required=True,
        type=Path,
        help="Path to legacy memory directory (strictly read-only).",
    )
    stage_parser.add_argument(
        "--target",
        required=True,
        type=Path,
        help="Path to empty target space directory.",
    )
    stage_parser.add_argument(
        "--space-id",
        default="work",
        help="Target space identifier (default: work).",
    )
    stage_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report planned staging counts without creating or writing any files.",
    )
    stage_parser.add_argument(
        "--allow-secrets",
        action="store_true",
        help="Allow staging files that match potential credential patterns (still emits warnings).",
    )
    stage_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit staging report as JSON to stdout.",
    )
    return parser


def _log_inspect_warnings(report: dict[str, Any]) -> None:
    if report["missing_id_count"] > 0:
        _log("WARN", f"{report['missing_id_count']} managed cards are missing frontmatter 'id'.")
    if report["missing_business_fact_as_of_count"] > 0:
        _log(
            "WARN",
            f"{report['missing_business_fact_as_of_count']} managed cards are missing 'business_fact_as_of'.",
        )
    if report["layer_conflict_files"]:
        _log("WARN", f"{len(report['layer_conflict_files'])} cards have layer conflicts.")
    if report["duplicate_stems"]:
        _log("WARN", f"{len(report['duplicate_stems'])} duplicate filename stems detected.")
    if report["duplicate_ids"]:
        _log("WARN", f"{len(report['duplicate_ids'])} duplicate card IDs detected.")
    if report["unclassified_files"]:
        _log("WARN", f"{len(report['unclassified_files'])} unclassified markdown files detected.")
    if report.get("error_files"):
        _log("WARN", f"{len(report['error_files'])} managed cards failed to read/parse.")


def _format_report(report: dict[str, Any], *, as_json: bool) -> str:
    if as_json:
        return json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    return "\n".join(f"{key}: {value}" for key, value in report.items()) + "\n"


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `memdock-migrate`."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "inspect":
            _log("INFO", "Starting read-only inspection of legacy memory directory.")
            report = inspect_legacy_memory(args.source)
            _log(
                "INFO",
                (
                    f"Inspected {report['total_markdown_files']} markdown files: "
                    f"L0={report['l0_total_count']}, L1={report['l1_total_count']} "
                    f"(current={report['l1_current_count']}, non_current={report['l1_non_current_count']}), "
                    f"L2={report['l2_count']}, indexes={len(report['index_files'])}."
                ),
            )
            _log_inspect_warnings(report)
            _emit_text(_format_report(report, as_json=bool(args.json)))
            return 0

        if args.command == "stage":
            mode = "dry-run" if args.dry_run else "apply"
            _log(
                "INFO",
                f"Starting legacy memory staging ({mode}, space_id={args.space_id}).",
            )
            report = stage_legacy_memory(
                args.source,
                args.target,
                space_id=args.space_id,
                dry_run=bool(args.dry_run),
                allow_secrets=bool(args.allow_secrets),
            )
            _log(
                "INFO",
                (
                    f"Staging complete ({mode}): staged={report['staged_card_count']}, "
                    f"ids_assigned={report['ids_assigned_count']}, "
                    f"skipped_indexes={len(report['skipped_index_files'])}, "
                    f"verified={report['verified']}."
                ),
            )
            _emit_text(_format_report(report, as_json=bool(args.json)))
            return 0

        _log("ERROR", f"Unsupported command: {args.command}")
        return 2
    except MemDockError as exc:
        _log("ERROR", f"{exc.code}: {exc.message}")
        return 1
    except OSError as exc:
        _log("ERROR", f"OS error ({type(exc).__name__}): {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
