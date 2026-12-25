"""Shared incremental source-fingerprint import engine and people auto-linking."""

from __future__ import annotations

from collections import defaultdict
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field
from datetime import date
import hashlib
import os
from pathlib import Path
import re
import secrets
import sys
from typing import Any

from memdock.cards import (
    L1_VALID_VALIDITY,
    PERSON_ID_RE,
    VALID_VISIBILITIES,
    Card,
    load_card,
    scan_space_cards,
)
from memdock.config import HubConfig, ProfileConfig, canonical_path
from memdock.errors import ErrorCode, MemDockError
from memdock.frontmatter import parse_document, update_frontmatter_lines
from memdock.index import normalize_text
from memdock.people import PeopleStore, PersonCard
from memdock.secret_scan import format_findings, scan_card_text
from memdock.writer import (
    FileLock,
    _atomic_write_bytes,
    _safe_filename_token,
    _utc_timestamp,
    _write_bytes_fsync,
)

_SPACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_NEWLINE_RE = re.compile(r"\r\n|\n")
_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
_WIKILINK_RE = re.compile(r"\[\[([^\[\]\r\n]+)\]\]")
_ENTITY_ID_RE = re.compile(r"^[mp]_[a-f0-9]+$")
_PROTECTED_EXTRA_KEYS: frozenset[str] = frozenset(
    {"id", "layer", "imported_from", "imported_source_hash"}
)

__all__ = [
    "ImportSourceItem",
    "build_people_lookup",
    "compute_source_hash",
    "import_business_items",
    "resolve_people_links",
]


@dataclass(frozen=True)
class ImportSourceItem:
    """Normalized source record queued for incremental business-card import."""

    source_key: str
    raw_text: str
    suggested_rel: Path
    title_fallback: str
    extra_updates: dict[str, Any] = field(default_factory=dict)


def _log(level: str, message: str) -> None:
    line = f"[{level}] {message}\n"
    buf = getattr(sys.stderr, "buffer", None)
    if buf is not None:
        buf.write(line.encode("utf-8", errors="replace"))
        buf.flush()
    else:
        sys.stderr.write(line)
        sys.stderr.flush()


def _validate_space_id(space_id: str) -> str:
    if not isinstance(space_id, str) or not _SPACE_ID_RE.fullmatch(space_id):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Invalid space_id: {space_id!r}",
        )
    return space_id


def _clean_import_str(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text if text else None


def _pick_card_id(space_id: str, rel_posix: str, used_ids: set[str]) -> str:
    digest = hashlib.sha256(f"{space_id}:{rel_posix}".encode("utf-8")).hexdigest()
    for length in range(8, len(digest) + 1):
        candidate = f"m_{digest[:length]}"
        if candidate not in used_ids:
            return candidate
    suffix = 2
    while True:
        candidate = f"m_{digest}_{suffix}"
        if candidate not in used_ids:
            return candidate
        suffix += 1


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


def _update_fence_state(
    line_no_eol: str,
    fence_char: str | None,
    fence_len: int,
) -> tuple[str | None, int, bool]:
    if fence_char is None:
        match = _FENCE_OPEN_RE.match(line_no_eol)
        if match is not None:
            marker = match.group(1)
            info = match.group(2)
            if marker[0] == "`" and "`" in info:
                return (None, 0, False)
            return (marker[0], len(marker), True)
        return (None, 0, False)

    close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$")
    if close_re.match(line_no_eol) is not None:
        return (None, 0, True)
    return (fence_char, fence_len, False)


def _strip_fenced_code_blocks(text: str) -> str:
    kept: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for raw_line in _split_lines_keep_endings(text):
        line_no_eol = raw_line.rstrip("\r\n")
        in_fence = fence_char is not None
        fence_char, fence_len, is_fence_line = _update_fence_state(
            line_no_eol, fence_char, fence_len
        )
        if in_fence or is_fence_line:
            continue
        kept.append(raw_line)
    return "".join(kept)


def compute_source_hash(raw_text: str) -> str:
    """Normalize CRLF/CR to LF and compute a 16-hex-char SHA-256 source fingerprint."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def build_people_lookup(memory_home: Path) -> dict[str, list[str]]:
    """Load people cards under `<memory_home>/people/` and map normalized names/aliases -> sorted IDs."""
    resolved_home = canonical_path(memory_home)
    cfg = HubConfig(
        memory_home=resolved_home,
        read_only=True,
        profile=ProfileConfig(read_only=True),
        bindings=(),
    )
    people: list[PersonCard] = PeopleStore(cfg).list_all_people(tolerant=True)
    buckets: dict[str, set[str]] = defaultdict(set)
    for person in people:
        for label in (person.name, *person.aliases):
            norm = normalize_text(label)
            if norm:
                buckets[norm].add(person.id)
    return {key: sorted(ids) for key, ids in buckets.items()}


def resolve_people_links(
    body: str,
    lookup: dict[str, list[str]],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Scan body wikilinks outside code fences for unique and ambiguous people matches."""
    if not body or not lookup:
        return ([], [])

    scan_text = _strip_fenced_code_blocks(body)
    unique_person_ids: list[str] = []
    seen_unique: set[str] = set()
    ambiguous_mentions: list[dict[str, Any]] = []
    seen_ambiguous: set[str] = set()

    for match in _WIKILINK_RE.finditer(scan_text):
        inner = match.group(1).strip()
        target = inner.split("|", 1)[0].strip()
        target = target.split("#", 1)[0].strip()
        if not target or _ENTITY_ID_RE.fullmatch(target):
            continue

        norm_target = normalize_text(target)
        if not norm_target:
            continue

        raw_candidates = lookup.get(norm_target)
        if not raw_candidates:
            continue

        sorted_ids = sorted(set(raw_candidates))
        if len(sorted_ids) == 1:
            pid = sorted_ids[0]
            if pid not in seen_unique:
                seen_unique.add(pid)
                unique_person_ids.append(pid)
        else:
            if norm_target not in seen_ambiguous:
                seen_ambiguous.add(norm_target)
                ambiguous_mentions.append(
                    {"mention": target, "candidates": sorted_ids}
                )

    return (unique_person_ids, ambiguous_mentions)


def _extract_valid_people_ids(value: Any) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()

    def _add(item: Any) -> None:
        if isinstance(item, str):
            cleaned = item.strip()
            if PERSON_ID_RE.fullmatch(cleaned) and cleaned not in seen:
                seen.add(cleaned)
                result.append(cleaned)

    if isinstance(value, (list, tuple)):
        for entry in value:
            _add(entry)
    elif isinstance(value, str):
        _add(value)
    return result


def import_business_items(
    *,
    items: list[ImportSourceItem],
    target_space_root: Path,
    memory_home: Path,
    space_id: str,
    target_layer: str = "L1",
    dry_run: bool = False,
    allow_secrets: bool = False,
    link_people: bool = False,
    update_existing: bool = False,
    skipped_count: int = 0,
    skipped_hidden: int = 0,
    initial_warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Incrementally import normalized business card items with provenance, backups, and rollback."""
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

    resolved_target = Path(os.path.realpath(os.fspath(target_space_root)))
    resolved_home = Path(os.path.realpath(os.fspath(memory_home)))

    basename_counts: dict[str, int] = defaultdict(int)
    for item in items:
        basename_counts[os.path.normcase(item.suggested_rel.name)] += 1

    if dry_run:
        lock_ctx: Any = nullcontext()
    else:
        locks_dir = resolved_home / "private" / "locks"
        locks_dir.mkdir(parents=True, exist_ok=True)
        lock_ctx = FileLock(locks_dir / f"space_{space_id}.lock")

    today_str = date.today().isoformat()
    warnings: list[str] = list(initial_warnings) if initial_warnings else []
    skipped_secrets = 0
    skipped_unchanged = 0
    changed_sources: list[str] = []
    secret_findings_report: list[dict[str, Any]] = []
    allowed_secret_files: list[str] = []
    linked_people_count = 0
    ambiguous_people_links: list[dict[str, Any]] = []

    planned_creates: list[tuple[Path, str, bytes]] = []
    planned_updates: list[tuple[Path, str, str, bytes]] = []

    with lock_ctx:
        used_ids: set[str] = set()
        existing_by_source: dict[str, Card] = {}
        if resolved_target.is_dir():
            existing_cards = scan_space_cards(
                resolved_home, space_id, space_root=resolved_target
            )
            for card in existing_cards:
                if card.id:
                    used_ids.add(card.id)
                src_key = _clean_import_str(card.frontmatter.get("imported_from"))
                if src_key is not None:
                    existing_by_source.setdefault(src_key, card)

        people_lookup: dict[str, list[str]] = (
            build_people_lookup(resolved_home) if link_people else {}
        )

        layer_dir = resolved_target / target_layer
        used_filenames: set[str] = set()
        if layer_dir.is_dir():
            for entry in layer_dir.iterdir():
                used_filenames.add(os.path.normcase(entry.name))

        def _handle_secret_findings(source_key: str, findings: list[Any]) -> bool:
            """Record secret findings; return True if item should be skipped."""
            nonlocal skipped_secrets, skipped_count
            summary = format_findings(findings)
            secret_findings_report.append(
                {
                    "source": source_key,
                    "findings": [
                        {"rule": f.rule_id, "region": f.region, "line": f.line}
                        for f in findings
                    ],
                }
            )
            if not allow_secrets:
                skipped_secrets += 1
                skipped_count += 1
                msg = f"{source_key}: skipped, potential credential at {summary}."
                warnings.append(msg)
                _log("WARN", msg)
                return True
            allowed_secret_files.append(source_key)
            msg = (
                f"{source_key}: allowed via --allow-secrets, "
                f"potential credential at {summary}."
            )
            warnings.append(msg)
            _log("WARN", msg)
            return False

        for item in items:
            raw_text = item.raw_text[1:] if item.raw_text.startswith("\ufeff") else item.raw_text
            source_hash = compute_source_hash(raw_text)

            raw_findings = scan_card_text(raw_text)
            if raw_findings and _handle_secret_findings(item.source_key, raw_findings):
                continue

            existing_card = existing_by_source.get(item.source_key)
            if existing_card is not None:
                existing_hash = _clean_import_str(
                    existing_card.frontmatter.get("imported_source_hash")
                )
                if existing_hash == source_hash:
                    skipped_unchanged += 1
                    continue
                if not update_existing:
                    changed_sources.append(item.source_key)
                    msg = (
                        f"{item.source_key}: source modified since last import; "
                        "skipped (pass --update-existing to overwrite in place)."
                    )
                    warnings.append(msg)
                    _log("WARN", msg)
                    continue

            parsed = parse_document(raw_text)
            fm = dict(parsed.frontmatter) if isinstance(parsed.frontmatter, dict) else {}
            updates: dict[str, Any] = {}
            effective_layer = existing_card.layer if existing_card is not None else target_layer
            item_warnings: list[str] = []
            pending_new_id: str | None = None

            # 1. id normalization & preservation / collision backup (deferred used_ids mutation)
            orig_id = _clean_import_str(fm.get("id"))
            if existing_card is not None:
                if existing_card.id is not None:
                    card_id = existing_card.id
                else:
                    card_id = _pick_card_id(space_id, item.source_key, used_ids)
                    pending_new_id = card_id
                if orig_id is not None and orig_id != card_id:
                    updates["imported_id"] = orig_id
                if orig_id != card_id:
                    updates["id"] = card_id
            else:
                if orig_id is None:
                    card_id = _pick_card_id(space_id, item.source_key, used_ids)
                    pending_new_id = card_id
                    updates["id"] = card_id
                elif orig_id in used_ids:
                    updates["imported_id"] = orig_id
                    card_id = _pick_card_id(space_id, item.source_key, used_ids)
                    pending_new_id = card_id
                    updates["id"] = card_id
                    item_warnings.append(
                        f"{item.source_key}: colliding id '{orig_id}' backed up to "
                        f"imported_id and reassigned '{card_id}'."
                    )
                else:
                    card_id = orig_id
                    pending_new_id = orig_id

            # 2. layer normalization & conflict backup
            orig_layer = _clean_import_str(fm.get("layer"))
            if orig_layer is not None and orig_layer != effective_layer:
                updates["imported_layer"] = orig_layer
                item_warnings.append(
                    f"{item.source_key}: conflicting layer '{orig_layer}' backed up to "
                    f"imported_layer and normalized to '{effective_layer}'."
                )
            if orig_layer != effective_layer:
                updates["layer"] = effective_layer

            # 3. validity normalization & invalid backup
            orig_validity = _clean_import_str(fm.get("validity"))
            if orig_validity is None:
                if effective_layer != "L0":
                    updates["validity"] = "current"
            elif orig_validity.lower() not in L1_VALID_VALIDITY:
                updates["imported_validity"] = orig_validity
                updates["validity"] = "current"
                item_warnings.append(
                    f"{item.source_key}: invalid validity '{orig_validity}' backed up to "
                    "imported_validity and normalized to 'current'."
                )

            # 4. title, visibility, updated defaults
            if _clean_import_str(fm.get("title")) is None:
                updates["title"] = item.title_fallback

            orig_vis = _clean_import_str(fm.get("visibility"))
            if orig_vis is None or orig_vis.lower() not in VALID_VISIBILITIES:
                updates["visibility"] = "private"

            if _clean_import_str(fm.get("updated")) is None:
                updates["updated"] = today_str

            # 5. adapter-supplied extra_updates (excluding engine-protected keys)
            for extra_key, extra_val in item.extra_updates.items():
                if extra_key in _PROTECTED_EXTRA_KEYS or extra_val is None:
                    continue
                if extra_key == "visibility":
                    cleaned_vis = _clean_import_str(extra_val)
                    if cleaned_vis is not None and cleaned_vis.lower() in VALID_VISIBILITIES:
                        updates["visibility"] = cleaned_vis.lower()
                elif extra_key == "validity":
                    cleaned_val = _clean_import_str(extra_val)
                    if cleaned_val is not None and cleaned_val.lower() in L1_VALID_VALIDITY:
                        updates["validity"] = cleaned_val.lower()
                else:
                    updates[extra_key] = extra_val

            # 6. source provenance fields (always relative key + 16-char LF SHA-256)
            updates["imported_from"] = item.source_key
            updates["imported_source_hash"] = source_hash

            # 7. optional --link-people deterministic attachment (deferred counter/report mutation)
            item_linked_count = 0
            item_ambiguous: list[dict[str, Any]] = []
            if link_people:
                matched_ids, ambiguous = resolve_people_links(parsed.body, people_lookup)
                if matched_ids:
                    base_people_raw = (
                        updates["people"] if "people" in updates else fm.get("people")
                    )
                    merged_people = _extract_valid_people_ids(base_people_raw)
                    seen_people = set(merged_people)
                    for pid in matched_ids:
                        if pid not in seen_people:
                            seen_people.add(pid)
                            merged_people.append(pid)
                    updates["people"] = merged_people
                    item_linked_count = len(matched_ids)
                for entry in ambiguous:
                    item_ambiguous.append(
                        {
                            "source": item.source_key,
                            "mention": entry["mention"],
                            "candidates": entry["candidates"],
                        }
                    )
                    item_warnings.append(
                        f"{item.source_key}: ambiguous people mention '[[{entry['mention']}]]' "
                        f"matches candidates {', '.join(entry['candidates'])}; skipped."
                    )

            out_text = update_frontmatter_lines(raw_text, updates)
            if not out_text.endswith("\n"):
                out_text += "\n"

            # Re-scan rendered output when raw_text was clean so credentials injected
            # via extra_updates or title_fallback are caught before any state mutation.
            if not raw_findings:
                out_findings = scan_card_text(out_text)
                if out_findings and _handle_secret_findings(item.source_key, out_findings):
                    continue

            if pending_new_id is not None:
                used_ids.add(pending_new_id)
            for msg in item_warnings:
                warnings.append(msg)
                _log("WARN", msg)
            linked_people_count += item_linked_count
            ambiguous_people_links.extend(item_ambiguous)

            out_bytes = out_text.encode("utf-8")

            if existing_card is not None:
                planned_updates.append(
                    (existing_card.file_path, existing_card.rel_path, card_id, out_bytes)
                )
            else:
                dst_filename = _derive_import_filename(
                    item.suggested_rel, item.source_key, basename_counts, used_filenames
                )
                dst_path = layer_dir / dst_filename
                planned_creates.append((dst_path, f"{target_layer}/{dst_filename}", out_bytes))

        if dry_run:
            return {
                "space_id": space_id,
                "target_layer": target_layer,
                "target_space_root": str(resolved_target),
                "dry_run": True,
                "imported_count": len(planned_creates),
                "planned_files": [rel_dst for _dst, rel_dst, _data in planned_creates],
                "updated_count": len(planned_updates),
                "planned_updates": [
                    rel_dst for _dst, rel_dst, _cid, _data in planned_updates
                ],
                "skipped_count": skipped_count,
                "skipped_hidden": skipped_hidden,
                "skipped_secrets": skipped_secrets,
                "skipped_unchanged": skipped_unchanged,
                "changed_sources": changed_sources,
                "secret_findings": secret_findings_report,
                "allowed_secret_files": allowed_secret_files,
                "linked_people_count": linked_people_count,
                "ambiguous_people_links": ambiguous_people_links,
                "warning_count": len(warnings),
                "warnings": warnings,
            }

        created_paths: list[Path] = []
        updated_backups: list[tuple[Path, bytes]] = []
        created_layer_dir = bool(planned_creates) and not layer_dir.exists()
        backups_dir = resolved_home / "private" / "backups"
        safe_space = _safe_filename_token(space_id)

        try:
            if planned_updates:
                backups_dir.mkdir(parents=True, exist_ok=True)
                for dst_path, _rel_dst, card_id, out_bytes in planned_updates:
                    orig_bytes = dst_path.read_bytes()
                    backup_name = (
                        f"{_utc_timestamp()}_{secrets.token_hex(2)}_"
                        f"{safe_space}_{_safe_filename_token(card_id)}.md"
                    )
                    _write_bytes_fsync(backups_dir / backup_name, orig_bytes)
                    _atomic_write_bytes(dst_path, out_bytes)
                    updated_backups.append((dst_path, orig_bytes))

            if planned_creates:
                layer_dir.mkdir(parents=True, exist_ok=True)
                for dst_path, _rel_dst, out_bytes in planned_creates:
                    if dst_path.exists():
                        raise MemDockError(
                            ErrorCode.GUARD_FAILED,
                            f"Refusing to overwrite existing card: {dst_path.name}",
                        )
                    _atomic_write_bytes(dst_path, out_bytes)
                    created_paths.append(dst_path)

            # Post-write verification: every created and updated card loads cleanly
            # and the entire space has zero duplicate IDs.
            for written_path in [*created_paths, *(p for p, _ in updated_backups)]:
                card = load_card(space_id, resolved_target, written_path)
                if not card.id:
                    raise MemDockError(
                        ErrorCode.GUARD_FAILED,
                        f"Imported card is missing an ID: {written_path.name}",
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
            for updated_path, orig_bytes in reversed(updated_backups):
                with suppress(OSError):
                    _atomic_write_bytes(updated_path, orig_bytes)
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
        "imported_files": [rel_dst for _dst, rel_dst, _data in planned_creates],
        "updated_count": len(updated_backups),
        "updated_files": [rel_dst for _dst, rel_dst, _cid, _data in planned_updates],
        "skipped_count": skipped_count,
        "skipped_hidden": skipped_hidden,
        "skipped_secrets": skipped_secrets,
        "skipped_unchanged": skipped_unchanged,
        "changed_sources": changed_sources,
        "secret_findings": secret_findings_report,
        "allowed_secret_files": allowed_secret_files,
        "linked_people_count": linked_people_count,
        "ambiguous_people_links": ambiguous_people_links,
        "warning_count": len(warnings),
        "warnings": warnings,
    }
