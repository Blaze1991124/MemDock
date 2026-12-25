"""Offline read-only hub overview, derived catalog writer, and dream-audit CLI.

Strictly local offline operations — NEVER expose any function here as an MCP tool.
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

from memdock.cards import (
    MANAGED_DIR_TO_LAYER,
    Card,
    _strip_fenced_code_blocks,
    load_card,
    strip_private_blocks,
)
from memdock.config import HubConfig, canonical_path, load_config, resolve_memory_home
from memdock.digest import DigestCard, DigestStore, load_digest_card
from memdock.errors import ErrorCode, MemDockError
from memdock.index import ScanIndexBackend, normalize_text, status_summary
from memdock.people import PERSON_ID_RE, PersonCard, PeopleStore, load_person_card
from memdock.secret_scan import redact_text
from memdock.security import assert_within_root
from memdock.writer import _atomic_write_bytes

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WIKILINK_RE = re.compile(r"\[\[([^\[\]\r\n]+)\]\]")
_CARD_ID_EXACT_RE = re.compile(r"^m_[a-f0-9]+$")
_IGNORED_INDEX_FILENAMES: frozenset[str] = frozenset({"memory_index.md", "l1_catalog.md"})

__all__ = [
    "build_overview",
    "main_dream_audit",
    "main_overview",
    "run_dream_audit",
    "write_catalog_md",
]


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


def _emit_json(payload: Any) -> None:
    _emit_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _parse_iso_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not _DATE_RE.fullmatch(cleaned):
        return None
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        return None


def _file_mtime_date(path: Path) -> date | None:
    try:
        st = path.stat()
    except OSError:
        return None
    try:
        return date.fromtimestamp(st.st_mtime)
    except (OSError, OverflowError, ValueError):
        return None


def _is_entry_junction(entry: os.DirEntry[str]) -> bool:
    is_junction = getattr(entry, "is_junction", None)
    if callable(is_junction):
        try:
            return bool(is_junction())
        except OSError:
            return False
    return False


def _is_path_junction(path: Path) -> bool:
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction):
        try:
            return bool(is_junction())
        except OSError:
            return False
    return False


def _resolve_target_spaces(cfg: HubConfig, spaces: list[str] | None) -> list[str]:
    configured = cfg.list_space_ids()
    if spaces is None:
        return configured
    configured_set = set(configured)
    selected: list[str] = []
    seen: set[str] = set()
    for raw in spaces:
        if not isinstance(raw, str) or not raw.strip():
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "Space names must be non-empty strings.",
            )
        sid = raw.strip()
        if sid not in configured_set:
            raise MemDockError(
                ErrorCode.SPACE_UNBOUND,
                f"Space '{sid}' is not configured in config.toml.",
            )
        if sid not in seen:
            seen.add(sid)
            selected.append(sid)
    return selected


def _scan_space_with_warnings(
    cfg: HubConfig,
    backend: ScanIndexBackend,
    space_id: str,
    warnings: list[str],
) -> list[Card]:
    """Scan a space via ScanIndexBackend.scan_space_cards_tolerant and record skipped/corrupt files."""
    try:
        space_root = cfg.resolve_space_root(space_id)
    except MemDockError as exc:
        msg = f"Skipping unreadable space '{space_id}': {exc.message}"
        _log("WARN", msg)
        warnings.append(msg)
        return []

    if not space_root.is_dir():
        return []

    cards = backend.scan_space_cards_tolerant(space_id)
    loaded_keys = {os.path.normcase(str(c.file_path)) for c in cards}

    for dir_name in sorted(MANAGED_DIR_TO_LAYER):
        subdir = space_root / dir_name
        if not subdir.exists() and not subdir.is_symlink() and not _is_path_junction(subdir):
            continue
        try:
            resolved_subdir = assert_within_root(subdir, space_root)
        except MemDockError as exc:
            warnings.append(
                f"Skipped unreadable directory '{dir_name}' in space '{space_id}': {exc.message}"
            )
            continue
        if not resolved_subdir.is_dir():
            continue

        stack: list[Path] = [resolved_subdir]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError as exc:
                warnings.append(f"Skipped unreadable directory in space '{space_id}': {exc}")
                continue
            for entry in entries:
                name = entry.name
                if name.startswith(".") or name.lower() == "private":
                    continue
                is_link = entry.is_symlink() or _is_entry_junction(entry)
                if not is_link and entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                    continue
                entry_path = Path(entry.path)
                if is_link:
                    if (
                        not name.lower().endswith(".md")
                        or name.lower() in _IGNORED_INDEX_FILENAMES
                    ):
                        try:
                            assert_within_root(entry_path, space_root)
                        except MemDockError as exc:
                            warnings.append(
                                f"Skipped unsafe symlink '{name}' in space '{space_id}': {exc.message}"
                            )
                        continue
                else:
                    if (
                        not name.lower().endswith(".md")
                        or name.lower() in _IGNORED_INDEX_FILENAMES
                    ):
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue

                key = os.path.normcase(str(entry_path))
                if key in loaded_keys:
                    continue
                if is_link and os.path.normcase(os.path.realpath(str(entry_path))) in loaded_keys:
                    continue
                try:
                    skipped_card = load_card(space_id, space_root, entry_path)
                except (MemDockError, OSError) as exc:
                    detail = exc.message if isinstance(exc, MemDockError) else str(exc)
                    warnings.append(
                        f"Skipped unreadable card '{name}' in space '{space_id}': {detail}"
                    )
                else:
                    warnings.append(
                        f"Skipped duplicate card id '{skipped_card.id}' in space '{space_id}' ({skipped_card.rel_path})."
                    )

    return cards


def _scan_people_with_warnings(
    cfg: HubConfig,
    store: PeopleStore,
    warnings: list[str],
) -> list[PersonCard]:
    pdir = cfg.memory_home / "people"
    if not pdir.is_dir():
        return []
    try:
        resolved_dir = assert_within_root(pdir, cfg.memory_home)
    except MemDockError as exc:
        msg = f"Skipping unreadable people directory: {exc.message}"
        _log("WARN", msg)
        warnings.append(msg)
        return []

    people = store.list_all_people(tolerant=True)
    loaded_keys = {os.path.normcase(str(p.file_path)) for p in people}
    try:
        with os.scandir(resolved_dir) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError as exc:
        warnings.append(f"Failed to scan people directory: {exc}")
        return people

    for entry in entries:
        name = entry.name
        if name.startswith(".") or not name.lower().endswith(".md"):
            continue
        is_link = entry.is_symlink() or _is_entry_junction(entry)
        if not is_link and not entry.is_file(follow_symlinks=False):
            continue
        fp = Path(entry.path)
        if os.path.normcase(str(fp)) in loaded_keys:
            continue
        try:
            skipped = load_person_card(resolved_dir, fp)
        except (MemDockError, OSError) as exc:
            detail = exc.message if isinstance(exc, MemDockError) else str(exc)
            warnings.append(f"Skipped unreadable person card '{name}': {detail}")
        else:
            warnings.append(f"Skipped duplicate person card id '{skipped.id}' ({skipped.rel_path}).")
    return people


def _scan_digests_with_warnings(
    cfg: HubConfig,
    store: DigestStore,
    warnings: list[str],
) -> list[DigestCard]:
    ddir = cfg.memory_home / "user" / "digest"
    if not ddir.is_dir():
        return []
    try:
        resolved_dir = assert_within_root(ddir, cfg.memory_home)
    except MemDockError as exc:
        msg = f"Skipping unreadable digest directory: {exc.message}"
        _log("WARN", msg)
        warnings.append(msg)
        return []

    digests = store.list_all_digests(tolerant=True)
    loaded_keys = {os.path.normcase(str(d.file_path)) for d in digests}
    try:
        with os.scandir(resolved_dir) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError as exc:
        warnings.append(f"Failed to scan digest directory: {exc}")
        return digests

    for entry in entries:
        name = entry.name
        if name.startswith(".") or not name.lower().endswith(".md"):
            continue
        is_link = entry.is_symlink() or _is_entry_junction(entry)
        if not is_link and not entry.is_file(follow_symlinks=False):
            continue
        fp = Path(entry.path)
        if os.path.normcase(str(fp)) in loaded_keys:
            continue
        try:
            skipped = load_digest_card(resolved_dir, fp)
        except (MemDockError, OSError) as exc:
            detail = exc.message if isinstance(exc, MemDockError) else str(exc)
            warnings.append(f"Skipped unreadable digest card '{name}': {detail}")
        else:
            warnings.append(f"Skipped duplicate digest card id '{skipped.id}' ({skipped.rel_path}).")
    return digests


def build_overview(
    memory_home: Path,
    *,
    spaces: list[str] | None = None,
) -> dict[str, Any]:
    """Build an offline overview across spaces, people, and digests."""
    mem_home = canonical_path(memory_home)
    cfg = load_config(mem_home)
    target_spaces = _resolve_target_spaces(cfg, spaces)

    warnings: list[str] = []
    backend = ScanIndexBackend(mem_home, config=cfg)
    space_summaries: list[dict[str, Any]] = []

    for space_id in target_spaces:
        binding = cfg.get_space_binding(space_id)
        cards = _scan_space_with_warnings(cfg, backend, space_id, warnings)
        counts = {
            "L0_active": 0,
            "L0_closed": 0,
            "L1_current": 0,
            "L1_other": 0,
            "L2": 0,
        }
        active_l0_cards: list[Card] = []
        for card in cards:
            if card.layer == "L0":
                if card.is_active:
                    counts["L0_active"] += 1
                    active_l0_cards.append(card)
                else:
                    counts["L0_closed"] += 1
            elif card.layer == "L1":
                if card.is_active:
                    counts["L1_current"] += 1
                else:
                    counts["L1_other"] += 1
            elif card.layer == "L2":
                counts["L2"] += 1

        active_l0_cards.sort(key=lambda c: (c.title, c.id or ""))
        active_l0_cards.sort(key=lambda c: c.updated or "", reverse=True)
        active_l0 = [
            {
                "id": card.id,
                "title": card.title,
                "business_fact_as_of": card.business_fact_as_of,
                "updated": card.updated,
            }
            for card in active_l0_cards
        ]

        space_summaries.append(
            {
                "space_id": space_id,
                "storage_mode": binding.storage_mode,
                "read_only": binding.read_only,
                "counts": counts,
                "active_l0": active_l0,
            }
        )

    people_store = PeopleStore(cfg)
    people_cards = _scan_people_with_warnings(cfg, people_store, warnings)
    people_summary = {
        "total": len(people_cards),
        "verified": sum(1 for p in people_cards if p.status == "verified"),
        "unverified": sum(1 for p in people_cards if p.status == "unverified"),
        "inactive": sum(1 for p in people_cards if p.status == "inactive"),
    }

    digest_store = DigestStore(cfg)
    digest_cards = _scan_digests_with_warnings(cfg, digest_store, warnings)
    latest_entry = digest_store.get_latest_active_entry() if digest_cards else None
    digest_summary = {
        "total": len(digest_cards),
        "latest_active": latest_entry.to_dict() if latest_entry is not None else None,
    }

    profile_exists = (mem_home / "user" / "profile.md").is_file()
    return {
        "memory_home": str(mem_home),
        "global_read_only": cfg.read_only,
        "profile_exists": profile_exists,
        "profile_read_only": cfg.profile.read_only,
        "people_read_only": cfg.people.read_only,
        "digest_read_only": cfg.digest.read_only,
        "spaces": space_summaries,
        "people": people_summary,
        "digest": digest_summary,
        "warnings": warnings,
    }


def _sanitize_catalog_text(value: Any) -> str:
    if value is None:
        return ""
    stripped = strip_private_blocks(str(value))
    redacted = redact_text(stripped)
    return " ".join(redacted.split())


def write_catalog_md(memory_home: Path, report: dict[str, Any]) -> Path:
    """Atomically write `<MEMORY_HOME>/user/catalog.md` (UTF-8 no BOM) with full redaction."""
    mem_home = canonical_path(memory_home)
    raw_user_dir = mem_home / "user"
    if raw_user_dir.is_symlink() or _is_path_junction(raw_user_dir):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Refusing to write catalog.md through a symlink or junction.",
        )
    user_dir = assert_within_root(raw_user_dir, mem_home)
    user_dir.mkdir(parents=True, exist_ok=True)
    raw_catalog = user_dir / "catalog.md"
    if raw_catalog.is_symlink() or _is_path_junction(raw_catalog):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Refusing to write catalog.md through a symlink or junction.",
        )
    catalog_path = assert_within_root(raw_catalog, mem_home)

    lines: list[str] = [
        "# MemDock Catalog",
        "",
        "> Generated by memdock overview — read-only derived view, safe to regenerate.",
        "",
        "## Hub Status",
        "",
        f"- Global read-only: `{report.get('global_read_only')}`",
        f"- User profile: `{'present' if report.get('profile_exists') else 'missing'}` (read_only=`{report.get('profile_read_only')}`)",
        f"- People store read-only: `{report.get('people_read_only')}`",
        f"- Digest store read-only: `{report.get('digest_read_only')}`",
        "",
        "## Global Digest",
        "",
    ]

    digest = report.get("digest") or {}
    lines.append(f"- Total digest cards: {int(digest.get('total', 0))}")
    latest = digest.get("latest_active")
    if isinstance(latest, dict):
        d_id = _sanitize_catalog_text(latest.get("id"))
        d_title = _sanitize_catalog_text(latest.get("title"))
        d_kind = _sanitize_catalog_text(latest.get("status_summary"))
        d_updated = _sanitize_catalog_text(latest.get("updated")) or "-"
        d_snippet = _sanitize_catalog_text(latest.get("snippet"))
        lines.append(f"- Latest active: `{d_id}` ({d_kind}, updated `{d_updated}`) — {d_title}")
        if d_snippet:
            lines.append(f"  - Summary: {d_snippet}")
    else:
        lines.append("- Latest active: none")

    people = report.get("people") or {}
    lines.extend(
        [
            "",
            "## People",
            "",
            (
                f"- Total: {int(people.get('total', 0))} "
                f"(verified={int(people.get('verified', 0))}, "
                f"unverified={int(people.get('unverified', 0))}, "
                f"inactive={int(people.get('inactive', 0))})"
            ),
            "",
            "## Spaces",
            "",
        ]
    )

    spaces_list = report.get("spaces") or []
    if not spaces_list:
        lines.append("_No configured spaces._")
    else:
        for space in spaces_list:
            sid = _sanitize_catalog_text(space.get("space_id"))
            mode = _sanitize_catalog_text(space.get("storage_mode"))
            ro = bool(space.get("read_only"))
            counts = space.get("counts") or {}
            lines.append(f"### `{sid}`")
            lines.append("")
            lines.append(
                f"- Storage: `{mode}` | Read-only: `{ro}` | "
                f"L0 active/closed: {int(counts.get('L0_active', 0))}/{int(counts.get('L0_closed', 0))} | "
                f"L1 current/other: {int(counts.get('L1_current', 0))}/{int(counts.get('L1_other', 0))} | "
                f"L2: {int(counts.get('L2', 0))}"
            )
            active_l0 = space.get("active_l0") or []
            if active_l0:
                lines.append("- Active L0:")
                for item in active_l0:
                    cid = _sanitize_catalog_text(item.get("id")) or "-"
                    title = _sanitize_catalog_text(item.get("title"))
                    as_of = _sanitize_catalog_text(item.get("business_fact_as_of")) or "-"
                    upd = _sanitize_catalog_text(item.get("updated")) or "-"
                    lines.append(f"  - `{cid}` — {title} (as_of: `{as_of}`, updated: `{upd}`)")
            lines.append("")

    warnings = report.get("warnings") or []
    if warnings:
        lines.append("## Warnings")
        lines.append("")
        for warn in warnings:
            lines.append(f"- {_sanitize_catalog_text(warn)}")
        lines.append("")

    content = "\n".join(lines).rstrip("\n") + "\n"
    _atomic_write_bytes(catalog_path, content.encode("utf-8"))
    return catalog_path


def _extract_frontmatter_people_entries(frontmatter: dict[str, Any]) -> list[str]:
    raw = frontmatter.get("people")
    out: list[str] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
    elif isinstance(raw, str) and raw.strip():
        out.append(raw.strip())
    return out


def _extract_body_id_wikilinks(body: str) -> tuple[list[str], list[str]]:
    """Extract unique m_<hex> and p_<hex> wikilink targets outside fenced code blocks."""
    scan_text = _strip_fenced_code_blocks(body)
    card_refs: list[str] = []
    person_refs: list[str] = []
    seen_cards: set[str] = set()
    seen_people: set[str] = set()

    for match in _WIKILINK_RE.finditer(scan_text):
        inner = match.group(1).strip()
        target = inner.split("|", 1)[0].strip()
        target = target.split("#", 1)[0].strip()
        if not target:
            continue
        if _CARD_ID_EXACT_RE.fullmatch(target):
            if target not in seen_cards:
                seen_cards.add(target)
                card_refs.append(target)
        elif PERSON_ID_RE.fullmatch(target):
            if target not in seen_people:
                seen_people.add(target)
                person_refs.append(target)
    return (card_refs, person_refs)


def run_dream_audit(
    memory_home: Path,
    *,
    since: str | None = None,
    stale_days: int = 30,
    spaces: list[str] | None = None,
) -> dict[str, Any]:
    """Run a strictly read-only offline dream audit across configured spaces and people."""
    if isinstance(stale_days, bool) or not isinstance(stale_days, int) or stale_days <= 0:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "stale_days must be a positive integer.",
        )

    today = date.today()
    if since is None:
        since_date = today - timedelta(days=14)
        since_str = since_date.isoformat()
    else:
        parsed_since = _parse_iso_date(since)
        if parsed_since is None:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "since must be a valid YYYY-MM-DD date string.",
            )
        since_date = parsed_since
        since_str = since_date.isoformat()

    mem_home = canonical_path(memory_home)
    cfg = load_config(mem_home)
    spaces_checked = _resolve_target_spaces(cfg, spaces)
    cutoff_date = today - timedelta(days=stale_days)

    warnings: list[str] = []
    backend = ScanIndexBackend(mem_home, config=cfg)
    people_store = PeopleStore(cfg)

    people_cards = _scan_people_with_warnings(cfg, people_store, warnings)
    known_people_ids = {p.id for p in people_cards}

    space_cards_map: dict[str, list[Card]] = {}
    all_checked_card_ids: set[str] = set()
    for space_id in spaces_checked:
        cards = _scan_space_with_warnings(cfg, backend, space_id, warnings)
        space_cards_map[space_id] = cards
        for card in cards:
            if card.id:
                all_checked_card_ids.add(card.id)

    recent_changes: dict[str, list[dict[str, Any]]] = {}
    overdue_reviews: list[dict[str, Any]] = []
    stale_active_l0: list[dict[str, Any]] = []
    broken_links: list[dict[str, Any]] = []
    seen_broken: set[tuple[str, str | None, str, str, str]] = set()
    duplicate_titles: list[dict[str, Any]] = []

    def _add_broken(
        source_kind: str,
        space_id: str | None,
        source_id: str,
        link_type: str,
        target: str,
    ) -> None:
        key = (source_kind, space_id, source_id, link_type, target)
        if key in seen_broken:
            return
        seen_broken.add(key)
        broken_links.append(
            {
                "source_kind": source_kind,
                "space_id": space_id,
                "source_id": source_id,
                "link_type": link_type,
                "target": target,
            }
        )

    for space_id in spaces_checked:
        cards = space_cards_map[space_id]
        known_space_card_ids = {c.id for c in cards if c.id}
        space_recent: list[dict[str, Any]] = []
        title_groups: dict[str, list[Card]] = {}

        for card in cards:
            source_id = card.id or card.rel_path
            updated_date = _parse_iso_date(card.updated)
            as_of_date = _parse_iso_date(card.business_fact_as_of)
            mtime_date = _file_mtime_date(card.file_path)

            # 1. Recent changes
            if (updated_date is not None and updated_date >= since_date) or (
                mtime_date is not None and mtime_date >= since_date
            ):
                space_recent.append(
                    {
                        "id": card.id,
                        "layer": card.layer,
                        "title": card.title,
                        "status_summary": status_summary(card),
                        "business_fact_as_of": card.business_fact_as_of,
                        "updated": card.updated,
                    }
                )

            # 2. Overdue reviews (active cards only)
            if card.is_active:
                review_due_date = _parse_iso_date(card.frontmatter.get("review_due"))
                if review_due_date is not None and review_due_date < today:
                    overdue_reviews.append(
                        {
                            "space_id": space_id,
                            "id": card.id,
                            "layer": card.layer,
                            "title": card.title,
                            "review_due": review_due_date.isoformat(),
                            "updated": card.updated,
                        }
                    )

            # 3. Stale active L0
            if card.layer == "L0" and card.is_active:
                activity_dates = [
                    d for d in (updated_date, as_of_date, mtime_date) if d is not None
                ]
                if activity_dates:
                    latest_activity = max(activity_dates)
                    if latest_activity < cutoff_date:
                        stale_active_l0.append(
                            {
                                "space_id": space_id,
                                "id": card.id,
                                "title": card.title,
                                "business_fact_as_of": card.business_fact_as_of,
                                "updated": card.updated,
                                "last_activity": latest_activity.isoformat(),
                                "days_stale": (today - latest_activity).days,
                            }
                        )

            # 5. Broken links in space card
            if card.parent_id and card.parent_id not in known_space_card_ids:
                _add_broken("space", space_id, source_id, "parent_id", card.parent_id)

            for pid in _extract_frontmatter_people_entries(card.frontmatter):
                if pid not in known_people_ids:
                    _add_broken("space", space_id, source_id, "people", pid)

            card_wikilinks, person_wikilinks = _extract_body_id_wikilinks(card.body)
            for target_cid in card_wikilinks:
                if target_cid not in known_space_card_ids:
                    _add_broken("space", space_id, source_id, "card_wikilink", target_cid)
            for target_pid in person_wikilinks:
                if target_pid not in known_people_ids:
                    _add_broken("space", space_id, source_id, "person_wikilink", target_pid)

            # 6. Duplicate titles within space
            norm_title = normalize_text(card.title)
            if norm_title:
                title_groups.setdefault(norm_title, []).append(card)

        if space_recent:
            space_recent.sort(key=lambda item: (item["updated"] or "", item["id"] or ""), reverse=True)
            recent_changes[space_id] = space_recent

        for norm_title in sorted(title_groups):
            group = title_groups[norm_title]
            if len(group) >= 2:
                duplicate_titles.append(
                    {
                        "scope": "space",
                        "space_id": space_id,
                        "normalized_title": norm_title,
                        "ids": [c.id or c.rel_path for c in group],
                        "titles": [c.title for c in group],
                    }
                )

    # 4. Unverified people, 5. Broken links in people, 6. Duplicate names in people
    unverified_people: list[dict[str, Any]] = []
    people_name_groups: dict[str, list[PersonCard]] = {}
    check_card_links_in_people = spaces is None

    for person in people_cards:
        if person.status == "unverified":
            unverified_people.append(
                {
                    "id": person.id,
                    "name": person.name,
                    "org": person.org,
                    "role": person.role,
                    "updated": person.updated,
                }
            )

        card_wikilinks, person_wikilinks = _extract_body_id_wikilinks(person.body)
        for target_pid in person_wikilinks:
            if target_pid not in known_people_ids:
                _add_broken("people", None, person.id, "person_wikilink", target_pid)
        if check_card_links_in_people:
            for target_cid in card_wikilinks:
                if target_cid not in all_checked_card_ids:
                    _add_broken("people", None, person.id, "card_wikilink", target_cid)

        norm_name = normalize_text(person.name)
        if norm_name:
            people_name_groups.setdefault(norm_name, []).append(person)

    for norm_name in sorted(people_name_groups):
        group = people_name_groups[norm_name]
        if len(group) >= 2:
            duplicate_titles.append(
                {
                    "scope": "people",
                    "space_id": None,
                    "normalized_title": norm_name,
                    "ids": [p.id for p in group],
                    "titles": [p.name for p in group],
                }
            )

    overdue_reviews.sort(key=lambda item: (item["review_due"], item["space_id"], item["id"] or ""))
    stale_active_l0.sort(key=lambda item: (item["last_activity"], item["space_id"], item["id"] or ""))
    unverified_people.sort(key=lambda item: (item["updated"] or "", item["id"]), reverse=True)

    return {
        "since": since_str,
        "stale_days": stale_days,
        "spaces_checked": spaces_checked,
        "warnings": warnings,
        "recent_changes": recent_changes,
        "overdue_reviews": overdue_reviews,
        "stale_active_l0": stale_active_l0,
        "unverified_people": unverified_people,
        "broken_links": broken_links,
        "duplicate_titles": duplicate_titles,
    }


def _parse_spaces_arg(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    parts = [token.strip() for token in raw.split(",") if token.strip()]
    if not parts:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "--spaces must specify at least one space_id.",
        )
    return parts


def _build_overview_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memdock overview",
        description="Summarize configured spaces, people, and digests (optionally writing user/catalog.md).",
    )
    parser.add_argument("--memory-home", type=Path, default=None)
    parser.add_argument(
        "--spaces",
        default=None,
        help="Optional comma-separated subset of space IDs to summarize.",
    )
    parser.add_argument(
        "--write-catalog",
        action="store_true",
        help="Atomically write sanitized derived view to <MEMORY_HOME>/user/catalog.md.",
    )
    parser.add_argument("--json", action="store_true", help="Emit overview as JSON.")
    return parser


def _build_dream_audit_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memdock dream-audit",
        description="Run a strictly read-only offline audit for recent changes, stale L0 cards, and broken links.",
    )
    parser.add_argument("--memory-home", type=Path, default=None)
    parser.add_argument(
        "--since",
        default=None,
        help="ISO date YYYY-MM-DD for recent changes (default: 14 days ago).",
    )
    parser.add_argument(
        "--stale-days",
        type=int,
        default=30,
        help="Threshold in days for stale active L0 cards (default: 30).",
    )
    parser.add_argument(
        "--spaces",
        default=None,
        help="Optional comma-separated subset of space IDs to audit.",
    )
    parser.add_argument("--json", action="store_true", help="Emit audit report as JSON.")
    return parser


def main_overview(argv: list[str] | None = None) -> int:
    """CLI handler for `memdock overview`."""
    parser = _build_overview_parser()
    args = parser.parse_args(argv)
    try:
        mem_home = resolve_memory_home(args.memory_home)
        spaces_list = _parse_spaces_arg(args.spaces)
        report = build_overview(mem_home, spaces=spaces_list)
        catalog_path: Path | None = None
        if args.write_catalog:
            catalog_path = write_catalog_md(mem_home, report)
            _log("INFO", f"Wrote derived catalog to {catalog_path}.")

        if args.json:
            payload = dict(report)
            if catalog_path is not None:
                payload["catalog_path"] = str(catalog_path)
            _emit_json(payload)
        else:
            lines = [
                f"OVERVIEW: memory_home={report['memory_home']} global_read_only={report['global_read_only']}",
                (
                    f"  profile_exists={report['profile_exists']} "
                    f"profile_read_only={report['profile_read_only']} "
                    f"people_read_only={report['people_read_only']} "
                    f"digest_read_only={report['digest_read_only']}"
                ),
                (
                    f"  people: total={report['people']['total']} "
                    f"verified={report['people']['verified']} "
                    f"unverified={report['people']['unverified']} "
                    f"inactive={report['people']['inactive']}"
                ),
                (
                    f"  digest: total={report['digest']['total']} "
                    f"latest_active={report['digest']['latest_active']['id'] if report['digest']['latest_active'] else 'none'}"
                ),
            ]
            for sp in report["spaces"]:
                c = sp["counts"]
                lines.append(
                    f"  space '{sp['space_id']}' ({sp['storage_mode']}, ro={sp['read_only']}): "
                    f"L0={c['L0_active']}/{c['L0_closed']} L1={c['L1_current']}/{c['L1_other']} L2={c['L2']}"
                )
            if catalog_path is not None:
                lines.append(f"CATALOG_WRITTEN: {catalog_path}")
            if report["warnings"]:
                lines.append(f"WARNINGS: {len(report['warnings'])}")
            _emit_text("\n".join(lines) + "\n")
        return 0
    except MemDockError as exc:
        _log("ERROR", f"{exc.code}: {exc.message}")
        return 1
    except OSError as exc:
        _log("ERROR", f"OS error ({type(exc).__name__}): {exc}")
        return 1


def main_dream_audit(argv: list[str] | None = None) -> int:
    """CLI handler for `memdock dream-audit`."""
    parser = _build_dream_audit_parser()
    args = parser.parse_args(argv)
    try:
        mem_home = resolve_memory_home(args.memory_home)
        spaces_list = _parse_spaces_arg(args.spaces)
        report = run_dream_audit(
            mem_home,
            since=args.since,
            stale_days=args.stale_days,
            spaces=spaces_list,
        )
        if args.json:
            _emit_json(report)
        else:
            recent_total = sum(len(items) for items in report["recent_changes"].values())
            lines = [
                f"DREAM_AUDIT: since={report['since']} stale_days={report['stale_days']} "
                f"spaces={','.join(report['spaces_checked']) or '(none)'}",
                f"  recent_changes: {recent_total} card(s) across {len(report['recent_changes'])} space(s)",
                f"  overdue_reviews: {len(report['overdue_reviews'])}",
                f"  stale_active_l0: {len(report['stale_active_l0'])}",
                f"  unverified_people: {len(report['unverified_people'])}",
                f"  broken_links: {len(report['broken_links'])}",
                f"  duplicate_titles: {len(report['duplicate_titles'])}",
            ]
            if report["warnings"]:
                lines.append(f"  warnings: {len(report['warnings'])}")
            _emit_text("\n".join(lines) + "\n")
        return 0
    except MemDockError as exc:
        _log("ERROR", f"{exc.code}: {exc.message}")
        return 1
    except OSError as exc:
        _log("ERROR", f"OS error ({type(exc).__name__}): {exc}")
        return 1
