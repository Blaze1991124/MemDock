"""External People Entity Store (`<MEMORY_HOME>/people/`) with weighted search and isolated backlinks."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from datetime import date
import json
import os
from pathlib import Path
import re
import secrets
import sys
from typing import Any

from memdock.cards import (
    DATA_BOUNDARY_NOTICE,
    MANAGED_DIR_TO_LAYER,
    PERSON_ID_RE,
    VALID_VISIBILITIES,
    Card,
    build_outline,
    count_body_lines,
    extract_people_refs,
    extract_section,
    find_private_ranges,
    load_card,
    range_overlaps,
    strip_private_blocks,
)
from memdock.config import HubConfig
from memdock.errors import ErrorCode, MemDockError
from memdock.frontmatter import (
    compute_version,
    parse_document,
    render_new_card,
    update_frontmatter_lines,
)
from memdock.index import (
    IndexEntry,
    IndexPage,
    normalize_text,
    parse_cursor,
    status_summary,
    truncate_lead,
)
from memdock.secret_scan import format_findings, redact_text, scan_card_text
from memdock.security import assert_within_root
from memdock.writer import (
    FORBIDDEN_SYSTEM_FIELDS,
    FileLock,
    _normalize_lf,
    _safe_replace_file,
    _utc_timestamp,
    _write_bytes_fsync,
    assert_not_frozen,
    atomic_write_with_backup,
)

VALID_PERSON_STATUSES: frozenset[str] = frozenset({"unverified", "verified", "inactive"})

CORE_PEOPLE_WRITABLE_FIELDS: frozenset[str] = frozenset(
    {
        "name",
        "aliases",
        "disambiguation",
        "org",
        "role",
        "relationship",
        "status",
        "identity_verified_as_of",
        "last_contact_at",
        "visibility",
        "tags",
        "body",
        "replace",
    }
)
FORBIDDEN_PEOPLE_FIELDS: frozenset[str] = FORBIDDEN_SYSTEM_FIELDS | frozenset(
    {"related_cards", "imported_from", "imported_source_hash"}
)

_VALID_ACTIONS: frozenset[str] = frozenset({"create", "update", "delete"})
_VALID_READ_MODES: frozenset[str] = frozenset({"outline", "section", "full"})
_PREFIX_FILTER_KEYS: frozenset[str] = frozenset({"org", "role", "status", "tag"})
_IGNORED_INDEX_FILES: frozenset[str] = frozenset({"MEMORY_INDEX.MD", "L1_CATALOG.MD"})
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SNIPPET_MAX_LEN = 160
_MAX_LIMIT = 10
_MAX_RELATED_CARDS = 20
_NOT_FOUND_MESSAGE = "Resource not found."

__all__ = [
    "CORE_PEOPLE_WRITABLE_FIELDS",
    "DATA_BOUNDARY_NOTICE",
    "FORBIDDEN_PEOPLE_FIELDS",
    "PERSON_ID_RE",
    "PeopleStore",
    "PersonCard",
    "VALID_PERSON_STATUSES",
    "load_person_card",
]


@dataclass(frozen=True)
class PersonCard:
    """Loaded external person entity card from `<MEMORY_HOME>/people/`."""

    id: str
    file_path: Path
    rel_path: str
    name: str
    aliases: tuple[str, ...]
    disambiguation: str | None
    org: str | None
    role: str | None
    relationship: str | None
    status: str
    identity_verified_as_of: str | None
    last_contact_at: str | None
    visibility: str
    tags: tuple[str, ...]
    updated: str | None
    version: str
    frontmatter: dict[str, Any]
    body: str


def _warn_stderr(message: str) -> None:
    line = f"[WARN] {message}\n"
    try:
        sys.stderr.write(line)
        sys.stderr.flush()
    except OSError:
        pass


def _clean_optional_str(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text if text else None


def _normalize_str_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(
            cleaned
            for item in value
            if (cleaned := _clean_optional_str(item)) is not None
        )
    single = _clean_optional_str(value)
    return (single,) if single is not None else ()


def _require_non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"{name} must be a non-empty string.",
        )
    return value.strip()


def _validate_positive_int(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"{name} must be a positive integer.",
        )
    return value


def _validate_iso_date(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value.strip()):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"{field_name} must be a valid YYYY-MM-DD date string.",
        )
    cleaned = value.strip()
    try:
        date.fromisoformat(cleaned)
    except ValueError as exc:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"{field_name} must be a valid YYYY-MM-DD date string.",
        ) from exc
    return cleaned


def _validate_str_list(value: Any, field_name: str) -> list[str]:
    if not isinstance(value, list):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"{field_name} must be a list of non-empty strings.",
        )
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"{field_name} must be a list of non-empty strings.",
            )
        norm = item.strip()
        if norm not in seen:
            seen.add(norm)
            cleaned.append(norm)
    return cleaned


def _validate_optional_str_field(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"{field_name} must be a string.",
        )
    stripped = value.strip()
    return stripped if stripped else None


def _validate_status(value: Any) -> str:
    if not isinstance(value, str):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"status must be one of: {', '.join(sorted(VALID_PERSON_STATUSES))}.",
        )
    normalized = value.strip().lower()
    if normalized not in VALID_PERSON_STATUSES:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"status must be one of: {', '.join(sorted(VALID_PERSON_STATUSES))}.",
        )
    return normalized


def _validate_visibility(value: Any) -> str:
    if not isinstance(value, str):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "visibility must be a string ('private' or 'shareable').",
        )
    normalized = value.strip().lower()
    if normalized not in VALID_VISIBILITIES:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"visibility must be one of: {', '.join(sorted(VALID_VISIBILITIES))}.",
        )
    return normalized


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


def load_person_card(people_dir: Path, file_path: Path) -> PersonCard:
    """Load and validate a single person card strictly inside people_dir."""
    resolved_target = assert_within_root(file_path, people_dir)
    resolved_root = Path(os.path.realpath(str(people_dir)))

    try:
        rel = resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE) from exc

    if not resolved_target.is_file():
        raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)

    try:
        raw_bytes = resolved_target.read_bytes()
        text = raw_bytes.decode("utf-8")
    except OSError as exc:
        raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE) from exc
    except UnicodeDecodeError as exc:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT, "Person card file is not valid UTF-8."
        ) from exc

    parsed = parse_document(text)
    if not parsed.has_frontmatter:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT, "Person card file is missing frontmatter."
        )

    fm = parsed.frontmatter
    person_id = _clean_optional_str(fm.get("id"))
    if person_id is None or not PERSON_ID_RE.fullmatch(person_id):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT, "Person card file has missing or invalid id."
        )

    name = _clean_optional_str(fm.get("name"))
    if name is None:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT, "Person card file is missing required 'name'."
        )

    raw_status = fm.get("status")
    if (
        isinstance(raw_status, str)
        and raw_status.strip().lower() in VALID_PERSON_STATUSES
    ):
        status = raw_status.strip().lower()
    else:
        status = "unverified"

    raw_visibility = fm.get("visibility")
    if (
        isinstance(raw_visibility, str)
        and raw_visibility.strip().lower() in VALID_VISIBILITIES
    ):
        visibility = raw_visibility.strip().lower()
    else:
        visibility = "private"

    return PersonCard(
        id=person_id,
        file_path=resolved_target,
        rel_path=rel.as_posix(),
        name=name,
        aliases=_normalize_str_tuple(fm.get("aliases")),
        disambiguation=_clean_optional_str(fm.get("disambiguation")),
        org=_clean_optional_str(fm.get("org")),
        role=_clean_optional_str(fm.get("role")),
        relationship=_clean_optional_str(fm.get("relationship")),
        status=status,
        identity_verified_as_of=_clean_optional_str(fm.get("identity_verified_as_of")),
        last_contact_at=_clean_optional_str(fm.get("last_contact_at")),
        visibility=visibility,
        tags=_normalize_str_tuple(fm.get("tags")),
        updated=_clean_optional_str(fm.get("updated")),
        version=compute_version(raw_bytes),
        frontmatter=dict(fm),
        body=parsed.body,
    )


def _format_person_title(card: PersonCard) -> str:
    parts = [part for part in (card.org, card.role) if part]
    if parts:
        return f"{card.name}（{'｜'.join(parts)}）"
    return card.name


def _parse_people_query(
    query: str | None,
) -> tuple[list[tuple[str, str]], list[str], str]:
    """Split optional org:/role:/status:/tag: filters from free-text tokens."""
    if query is None:
        return ([], [], "")
    filters: list[tuple[str, str]] = []
    free_tokens: list[str] = []
    for raw_tok in query.split():
        if ":" in raw_tok:
            key_raw, val_raw = raw_tok.split(":", 1)
            key = key_raw.casefold()
            val_norm = normalize_text(val_raw)
            if key in _PREFIX_FILTER_KEYS and val_norm:
                filters.append((key, val_norm))
                continue
        norm_tok = normalize_text(raw_tok)
        if norm_tok:
            free_tokens.append(norm_tok)
    return (filters, free_tokens, " ".join(free_tokens))


def _matches_people_filters(
    card: PersonCard,
    filters: list[tuple[str, str]],
) -> bool:
    for key, val_cf in filters:
        if key == "org":
            if val_cf not in normalize_text(card.org or ""):
                return False
        elif key == "role":
            if val_cf not in normalize_text(card.role or ""):
                return False
        elif key == "status":
            if card.status.casefold() != val_cf:
                return False
        elif key == "tag":
            if not any(val_cf in normalize_text(tag) for tag in card.tags):
                return False
    return True


def _score_person(
    card: PersonCard,
    normalized_query: str,
    tokens: list[str],
    *,
    has_status_filter: bool,
) -> tuple[int, bool, bool] | None:
    """Return (score, clue_matched, body_matched) if card matches all tokens, else None."""
    name_norm = normalize_text(card.name)
    aliases_norm = normalize_text(" ".join(card.aliases))
    disambig_norm = normalize_text(card.disambiguation or "")
    meta_parts = [
        part
        for part in (
            card.disambiguation or "",
            card.org or "",
            card.role or "",
            " ".join(card.tags),
        )
        if part
    ]
    meta_norm = normalize_text(" ".join(meta_parts))
    body_norm = normalize_text(card.body)
    combined_norm = " ".join(
        part for part in (name_norm, aliases_norm, meta_norm, body_norm) if part
    )

    if not all(tok in combined_norm for tok in tokens):
        return None

    name_matched = any(tok in name_norm for tok in tokens)
    aliases_matched = any(tok in aliases_norm for tok in tokens)
    meta_matched = any(tok in meta_norm for tok in tokens)
    body_matched = any(tok in body_norm for tok in tokens)
    clue_matched = aliases_matched or any(tok in disambig_norm for tok in tokens)

    score = 0
    if name_matched:
        score += 400
    if aliases_matched:
        score += 320
    if meta_matched:
        score += 180
    if body_matched:
        score += 50

    if normalized_query in name_norm:
        score += 120
    if aliases_norm and normalized_query in aliases_norm:
        score += 100
    if meta_norm and normalized_query in meta_norm:
        score += 60
    if body_norm and normalized_query in body_norm:
        score += 40

    if card.status == "inactive" and not has_status_filter:
        score = max(1, score - 100)

    return (score, clue_matched, body_matched)


def _window_snippet(
    single_line_text: str,
    normalized_query: str,
    tokens: list[str],
) -> str:
    if len(single_line_text) <= _SNIPPET_MAX_LEN:
        return single_line_text

    text_cf = single_line_text.casefold()
    match_idx = text_cf.find(normalized_query) if normalized_query else -1
    match_len = len(normalized_query)
    if match_idx == -1:
        best: tuple[int, int] | None = None
        for tok in tokens:
            pos = text_cf.find(tok)
            if pos != -1 and (best is None or pos < best[0]):
                best = (pos, len(tok))
        if best is None:
            return truncate_lead(single_line_text, _SNIPPET_MAX_LEN)
        match_idx, match_len = best

    match_idx = min(match_idx, max(0, len(single_line_text) - 1))
    window_budget = _SNIPPET_MAX_LEN - 6
    visible_len = min(match_len, window_budget)
    half = (window_budget - visible_len) // 2
    start = max(0, match_idx - half)
    end = start + window_budget
    if end > len(single_line_text):
        end = len(single_line_text)
        start = max(0, end - window_budget)

    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(single_line_text) else ""
    return f"{prefix}{single_line_text[start:end]}{suffix}"


def _build_person_snippet(
    card: PersonCard,
    normalized_query: str,
    tokens: list[str],
    clue_matched: bool,
    body_matched: bool,
) -> str:
    sanitized_body = " ".join(redact_text(strip_private_blocks(card.body)).split())
    clue_parts: list[str] = []
    if card.aliases:
        clue_parts.append(f"aliases: {', '.join(card.aliases)}")
    if card.disambiguation:
        clue_parts.append(card.disambiguation)
    sanitized_clue = " ".join(
        redact_text(strip_private_blocks(" | ".join(clue_parts))).split()
    )

    if clue_matched and sanitized_clue:
        combined = (
            f"{sanitized_clue} — {sanitized_body}" if sanitized_body else sanitized_clue
        )
        return truncate_lead(combined, _SNIPPET_MAX_LEN)

    if sanitized_body:
        if body_matched and normalized_query:
            return _window_snippet(sanitized_body, normalized_query, tokens)
        return truncate_lead(sanitized_body, _SNIPPET_MAX_LEN)

    if sanitized_clue:
        return truncate_lead(sanitized_clue, _SNIPPET_MAX_LEN)

    fallback = redact_text(strip_private_blocks(_format_person_title(card)))
    return truncate_lead(" ".join(fallback.split()), _SNIPPET_MAX_LEN)


def _to_person_index_entry(
    card: PersonCard,
    normalized_query: str,
    tokens: list[str],
    clue_matched: bool,
    body_matched: bool,
) -> IndexEntry:
    return IndexEntry(
        id=card.id,
        layer="people",
        title=_format_person_title(card),
        status_summary=card.status,
        business_fact_as_of=card.identity_verified_as_of,
        updated=card.updated,
        version=card.version,
        snippet=_build_person_snippet(
            card, normalized_query, tokens, clue_matched, body_matched
        ),
    )


def _scan_space_cards_tolerant(config: HubConfig, space_id: str) -> list[Card]:
    """Scan a single space's managed dirs tolerating corrupt single files with [WARN]."""
    try:
        space_root = config.resolve_space_root(space_id)
    except MemDockError as exc:
        _warn_stderr(f"Skipping unreadable space '{space_id}': {exc.message}")
        return []

    if not space_root.is_dir():
        return []

    cards: list[Card] = []
    seen_ids: set[str] = set()

    for dir_name in sorted(MANAGED_DIR_TO_LAYER):
        subdir = space_root / dir_name
        if not subdir.exists() and not subdir.is_symlink() and not _is_path_junction(subdir):
            continue
        try:
            resolved_subdir = assert_within_root(subdir, space_root)
        except MemDockError as exc:
            _warn_stderr(f"Skipping unreadable directory '{dir_name}' in space '{space_id}': {exc.message}")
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
                _warn_stderr(f"Skipping unreadable directory in space '{space_id}': {exc}")
                continue
            for entry in entries:
                name = entry.name
                if name.startswith(".") or name.lower() == "private":
                    continue
                is_link = entry.is_symlink() or _is_entry_junction(entry)
                if not is_link and entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                    continue
                if is_link:
                    entry_path = Path(entry.path)
                    if not name.lower().endswith(".md") or name.upper() in _IGNORED_INDEX_FILES:
                        try:
                            assert_within_root(entry_path, space_root)
                        except MemDockError as exc:
                            _warn_stderr(
                                f"Skipping unsafe symlink '{name}' in space '{space_id}': {exc.message}"
                            )
                        continue
                elif not name.lower().endswith(".md") or name.upper() in _IGNORED_INDEX_FILES:
                    continue
                elif not entry.is_file(follow_symlinks=False):
                    continue

                file_path = Path(entry.path)
                try:
                    card = load_card(space_id, space_root, file_path)
                except MemDockError as exc:
                    _warn_stderr(
                        f"Skipping unreadable card '{name}' in space '{space_id}': {exc.message}"
                    )
                    continue
                except OSError as exc:
                    _warn_stderr(
                        f"Skipping unreadable card '{name}' in space '{space_id}': {exc}"
                    )
                    continue

                if card.id:
                    if card.id in seen_ids:
                        _warn_stderr(
                            f"Skipping duplicate card id '{card.id}' in space '{space_id}' ({card.rel_path})."
                        )
                        continue
                    seen_ids.add(card.id)
                cards.append(card)

    cards.sort(key=lambda c: c.rel_path)
    return cards


class PeopleStore:
    """External people entity store with weighted alias search and isolated backlinks."""

    def __init__(
        self,
        config: HubConfig,
        *,
        host_approval_verified: bool = False,
        lock_timeout_seconds: float = 5.0,
    ) -> None:
        self.config = config
        self.host_approval_verified = host_approval_verified
        self.lock_timeout_seconds = lock_timeout_seconds
        self._cache: dict[str, tuple[int, int, int, PersonCard]] = {}

    def people_dir(self) -> Path:
        """Return `<memory_home>/people` validated within memory_home."""
        return assert_within_root(
            self.config.memory_home / "people",
            self.config.memory_home,
        )

    def invalidate(self) -> None:
        """Clear cached parsed person cards."""
        self._cache.clear()

    @staticmethod
    def _assert_no_secrets(
        raw_bytes: bytes,
        *,
        orig_had_secrets: bool = False,
    ) -> None:
        text = raw_bytes.decode("utf-8", errors="replace")
        findings = scan_card_text(text)
        if not findings:
            return
        msg = (
            "Potential credential detected; write rejected. "
            f"Findings: {format_findings(findings)}. "
            "Remove the credential or reference it by environment variable name instead."
        )
        if orig_had_secrets:
            msg += " Existing card content may already contain it; remove it via update or delete the card."
        raise MemDockError(ErrorCode.SECRET_DETECTED, msg)

    def list_all_people(self, *, tolerant: bool = True) -> list[PersonCard]:
        """Load all person cards from `<memory_home>/people/`."""
        pdir = self.config.memory_home / "people"
        if not pdir.is_dir():
            return []
        resolved_dir = assert_within_root(pdir, self.config.memory_home)

        try:
            with os.scandir(resolved_dir) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            if tolerant:
                _warn_stderr(f"Failed to scan people directory: {exc}")
                return []
            raise MemDockError(
                ErrorCode.GUARD_FAILED, "Failed to scan people directory."
            ) from exc

        cards: list[PersonCard] = []
        seen_ids: set[str] = set()
        for entry in entries:
            name = entry.name
            if name.startswith(".") or not name.lower().endswith(".md"):
                continue
            is_link = entry.is_symlink() or _is_entry_junction(entry)
            if not is_link and not entry.is_file(follow_symlinks=False):
                continue
            file_path = Path(entry.path)
            try:
                card = load_person_card(resolved_dir, file_path)
            except MemDockError as exc:
                if not tolerant:
                    raise
                _warn_stderr(f"Skipping unreadable person card '{name}': {exc.message}")
                continue
            except OSError as exc:
                if not tolerant:
                    raise MemDockError(
                        ErrorCode.GUARD_FAILED,
                        f"Failed to read person card '{name}'.",
                    ) from exc
                _warn_stderr(f"Skipping unreadable person card '{name}': {exc}")
                continue

            if card.id in seen_ids:
                if not tolerant:
                    raise MemDockError(
                        ErrorCode.DUPLICATE_ID,
                        f"Duplicate person card ID detected: {card.id}.",
                    )
                _warn_stderr(
                    f"Skipping duplicate person card id '{card.id}' ({card.rel_path})."
                )
                continue
            seen_ids.add(card.id)
            cards.append(card)

        cards.sort(key=lambda c: c.rel_path)
        return cards

    def _scan_people_cached(self) -> list[PersonCard]:
        pdir = self.config.memory_home / "people"
        if not pdir.is_dir():
            self._cache.clear()
            return []
        resolved_dir = assert_within_root(pdir, self.config.memory_home)

        try:
            with os.scandir(resolved_dir) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            _warn_stderr(f"Failed to scan people directory: {exc}")
            return []

        prev_cache = self._cache
        next_cache: dict[str, tuple[int, int, int, PersonCard]] = {}
        cards: list[PersonCard] = []
        seen_ids: set[str] = set()

        for entry in entries:
            name = entry.name
            if name.startswith(".") or not name.lower().endswith(".md"):
                continue
            is_link = entry.is_symlink() or _is_entry_junction(entry)
            if not is_link and not entry.is_file(follow_symlinks=False):
                continue

            file_path = Path(entry.path)
            must_reload = is_link
            mtime_ns = -1
            size = -1
            identity = -1
            if not is_link:
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    must_reload = True
                else:
                    mtime_ns = st.st_mtime_ns
                    size = st.st_size
                    identity = st.st_ino if st.st_ino != 0 else st.st_ctime_ns

            key = os.path.normcase(str(file_path))
            cached = None if must_reload else prev_cache.get(key)
            if (
                cached is not None
                and cached[0] == mtime_ns
                and cached[1] == size
                and cached[2] == identity
            ):
                card = cached[3]
            else:
                try:
                    card = load_person_card(resolved_dir, file_path)
                except MemDockError as exc:
                    _warn_stderr(
                        f"Skipping unreadable person card '{name}': {exc.message}"
                    )
                    continue
                except OSError as exc:
                    _warn_stderr(f"Skipping unreadable person card '{name}': {exc}")
                    continue

            if not must_reload and mtime_ns >= 0:
                next_cache[key] = (mtime_ns, size, identity, card)

            if card.id in seen_ids:
                _warn_stderr(
                    f"Skipping duplicate person card id '{card.id}' ({card.rel_path})."
                )
                continue
            seen_ids.add(card.id)
            cards.append(card)

        self._cache = next_cache
        cards.sort(key=lambda c: c.rel_path)
        return cards

    def resolve(self, person_id: str) -> PersonCard | None:
        """Resolve a person card by ID directly from disk without trusting search cache."""
        if not isinstance(person_id, str):
            return None
        pid = person_id.strip()
        if not PERSON_ID_RE.fullmatch(pid):
            return None

        pdir = self.config.memory_home / "people"
        if not pdir.is_dir():
            return None
        resolved_dir = assert_within_root(pdir, self.config.memory_home)

        direct_path = resolved_dir / f"{pid}.md"
        if direct_path.exists() or direct_path.is_symlink():
            try:
                card = load_person_card(resolved_dir, direct_path)
            except MemDockError:
                pass
            else:
                if card.id == pid:
                    return card

        for card in self.list_all_people(tolerant=True):
            if card.id == pid:
                return card
        return None

    def search(
        self,
        query: str | None = None,
        limit: int = 5,
        cursor: str | None = None,
    ) -> IndexPage:
        """Search external people cards returning strict 8-key IndexEntry items."""
        if query is not None and not isinstance(query, str):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "query must be a string or null.",
            )
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not (1 <= limit <= _MAX_LIMIT)
        ):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"limit must be an integer between 1 and {_MAX_LIMIT}.",
            )
        offset = parse_cursor(cursor)

        cards = self._scan_people_cached()
        prefix_filters, tokens, normalized_query = _parse_people_query(query)
        has_status_filter = any(key == "status" for key, _ in prefix_filters)

        if prefix_filters:
            cards = [
                card for card in cards if _matches_people_filters(card, prefix_filters)
            ]

        ranked: list[tuple[PersonCard, bool, bool]]
        if not tokens:
            if not has_status_filter:
                filtered = [card for card in cards if card.status != "inactive"]
            else:
                filtered = list(cards)

            filtered.sort(key=lambda c: c.id)
            filtered.sort(key=lambda c: c.updated or "", reverse=True)
            filtered.sort(
                key=lambda c: 0
                if c.status == "verified"
                else (1 if c.status == "unverified" else 2)
            )
            ranked = [(card, False, False) for card in filtered]
        else:
            scored: list[tuple[int, PersonCard, bool, bool]] = []
            for card in cards:
                match = _score_person(
                    card,
                    normalized_query,
                    tokens,
                    has_status_filter=has_status_filter,
                )
                if match is not None:
                    score, clue_matched, body_matched = match
                    scored.append((score, card, clue_matched, body_matched))
            scored.sort(key=lambda item: item[1].id)
            scored.sort(key=lambda item: item[1].updated or "", reverse=True)
            scored.sort(key=lambda item: item[0], reverse=True)
            ranked = [
                (card, clue_matched, body_matched)
                for _, card, clue_matched, body_matched in scored
            ]

        total = len(ranked)
        page_slice = ranked[offset : offset + limit]
        items = [
            _to_person_index_entry(
                card, normalized_query, tokens, clue_matched, body_matched
            )
            for card, clue_matched, body_matched in page_slice
        ]
        next_cursor = f"offset:{offset + limit}" if offset + limit < total else None
        return IndexPage(items=items, next_cursor=next_cursor)

    def _collect_related_cards(
        self,
        person_id: str,
        *,
        allowed_spaces: tuple[str, ...],
        include_space_id: bool,
        index_backend: Any | None,
    ) -> tuple[list[dict[str, Any]], int]:
        unique_spaces = list(dict.fromkeys(allowed_spaces))
        matches: list[tuple[str, Card]] = []

        for sid in unique_spaces:
            space_cards: list[Card]
            if index_backend is not None and hasattr(
                index_backend, "_scan_unique_cards_cached"
            ):
                try:
                    space_cards = index_backend._scan_unique_cards_cached(sid)
                except MemDockError as exc:
                    _warn_stderr(
                        f"Cached scan failed for space '{sid}' ({exc.code}); falling back to tolerant scan."
                    )
                    space_cards = _scan_space_cards_tolerant(self.config, sid)
                except OSError as exc:
                    _warn_stderr(
                        f"Cached scan failed for space '{sid}' ({exc}); falling back to tolerant scan."
                    )
                    space_cards = _scan_space_cards_tolerant(self.config, sid)
            else:
                space_cards = _scan_space_cards_tolerant(self.config, sid)

            for scard in space_cards:
                if not scard.id:
                    continue
                if person_id in extract_people_refs(scard.body, scard.frontmatter):
                    matches.append((sid, scard))

        # Active cards first, then updated desc, then (space_id, id) asc.
        matches.sort(key=lambda pair: (pair[0], pair[1].id or ""))
        matches.sort(key=lambda pair: pair[1].updated or "", reverse=True)
        matches.sort(key=lambda pair: 0 if pair[1].is_active else 1)

        total = len(matches)
        items: list[dict[str, Any]] = []
        for sid, scard in matches[:_MAX_RELATED_CARDS]:
            assert scard.id is not None
            entry: dict[str, Any] = {
                "id": f"{sid}/{scard.id}" if include_space_id else scard.id,
                "layer": scard.layer,
                "title": scard.title,
                "status_summary": status_summary(scard),
                "business_fact_as_of": scard.business_fact_as_of,
                "updated": scard.updated,
            }
            if include_space_id:
                entry["space_id"] = sid
            items.append(entry)
        return (items, total)

    def _collect_related_people(self, card: PersonCard) -> list[str]:
        all_people = self.list_all_people(tolerant=True)
        existing_ids = {p.id for p in all_people}
        related: set[str] = set()

        for ref_id in extract_people_refs(card.body, card.frontmatter):
            if ref_id != card.id and ref_id in existing_ids:
                related.add(ref_id)

        for other in all_people:
            if other.id == card.id:
                continue
            if card.id in extract_people_refs(other.body, other.frontmatter):
                related.add(other.id)

        return sorted(related)

    def read_person(
        self,
        person_id: str,
        *,
        allowed_spaces: tuple[str, ...],
        mode: str | None = None,
        section: str | None = None,
        include_space_id: bool = False,
        index_backend: Any | None = None,
        short_card_chars: int = 4000,
        full_budget_chars: int = 12000,
    ) -> dict[str, Any]:
        """Read a person card with budget safety, private ranges, and isolated backlinks."""
        if mode is not None and (
            not isinstance(mode, str) or mode not in _VALID_READ_MODES
        ):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "mode must be one of outline, section, or full.",
            )
        if section is not None and not isinstance(section, str):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "section must be a string.",
            )
        validated_short = _validate_positive_int(short_card_chars, "short_card_chars")
        validated_full = _validate_positive_int(full_budget_chars, "full_budget_chars")
        if validated_short > validated_full:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "short_card_chars must not exceed full_budget_chars.",
            )

        card = self.resolve(person_id)
        if card is None:
            raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)

        body_len = len(card.body)
        budget_exceeded = False
        continuation_hint: str | None = None
        if mode is None:
            effective_mode = "full" if body_len <= validated_short else "outline"
        elif mode == "full" and body_len > validated_full:
            effective_mode = "outline"
            budget_exceeded = True
            continuation_hint = (
                f"Card body ({body_len} chars) exceeds full read budget ({validated_full} chars); "
                "returned outline instead. Request specific sections with mode='section' and section='sec_N'."
            )
        else:
            effective_mode = mode

        private_ranges = find_private_ranges(card.body)
        related_cards, related_cards_total = self._collect_related_cards(
            card.id,
            allowed_spaces=allowed_spaces,
            include_space_id=include_space_id,
            index_backend=index_backend,
        )
        related_people = self._collect_related_people(card)

        payload: dict[str, Any] = {
            "id": card.id,
            "layer": "people",
            "name": card.name,
            "title": _format_person_title(card),
            "aliases": list(card.aliases),
            "disambiguation": card.disambiguation,
            "org": card.org,
            "role": card.role,
            "relationship": card.relationship,
            "status": card.status,
            "identity_verified_as_of": card.identity_verified_as_of,
            "last_contact_at": card.last_contact_at,
            "visibility": card.visibility,
            "tags": list(card.tags),
            "updated": card.updated,
            "version": card.version,
            "mode_used": effective_mode,
            "budget_exceeded": budget_exceeded,
            "related_cards": related_cards,
            "related_cards_total": related_cards_total,
            "related_people": related_people,
            "has_private_blocks": bool(private_ranges),
            "private_line_ranges": [[s, e] for s, e in private_ranges],
            "data_boundary_notice": DATA_BOUNDARY_NOTICE,
        }

        extra_fields = {
            k: card.frontmatter[k]
            for k in self.config.people.allowed_extra_fields
            if k in card.frontmatter
        }
        if extra_fields:
            payload["extra_fields"] = extra_fields

        if effective_mode == "section":
            section_id = _require_non_empty_str(section, "section")
            sec = extract_section(card.body, section_id)
            payload["section"] = {
                "section_id": sec.section_id,
                "heading": sec.heading,
                "level": sec.level,
                "start_line": sec.start_line,
                "end_line": sec.end_line,
                "has_private_blocks": range_overlaps(
                    sec.start_line, sec.end_line, private_ranges
                ),
            }
            payload["content"] = sec.content
        elif effective_mode == "outline":
            outline = build_outline(card.body)
            payload["outline"] = [
                {
                    "section_id": info.section_id,
                    "heading": info.heading,
                    "level": info.level,
                    "char_count": info.char_count,
                    "start_line": info.start_line,
                    "end_line": info.end_line,
                    "has_private_blocks": range_overlaps(
                        info.start_line, info.end_line, private_ranges
                    ),
                }
                for info in outline
            ]
            payload["continuation_hint"] = (
                continuation_hint
                or "Read specific sections with mode='section' and section='sec_N'."
            )
        else:
            payload["line_count"] = count_body_lines(card.body)
            payload["content"] = card.body

        return payload

    def _validate_changes_keys(self, changes: dict[str, Any] | None) -> None:
        if changes is None:
            return
        if not isinstance(changes, dict):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "changes must be a mapping.",
            )
        if "title" in changes:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "Use 'name' instead of 'title' for people cards.",
            )
        allowed_keys = CORE_PEOPLE_WRITABLE_FIELDS | set(
            self.config.people.allowed_extra_fields
        )
        for key in changes:
            if not isinstance(key, str) or key in FORBIDDEN_PEOPLE_FIELDS:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Field '{key}' is a protected system field and cannot be written.",
                )
            if key not in allowed_keys:
                allowed_list = ", ".join(sorted(allowed_keys))
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Field '{key}' is not allowed for people cards. "
                    f"Allowed fields: {allowed_list}.",
                )

    def _generate_unique_person_id(self, people_dir: Path) -> str:
        existing_ids = {p.id for p in self.list_all_people(tolerant=True)}
        candidate = f"p_{secrets.token_hex(4)}"
        while candidate in existing_ids or (people_dir / f"{candidate}.md").exists():
            candidate = f"p_{secrets.token_hex(4)}"
        return candidate

    def _verify_written_person(self, people_dir: Path, card_path: Path) -> None:
        self._assert_no_secrets(card_path.read_bytes())
        load_person_card(people_dir, card_path)

    def write_person(
        self,
        action: str,
        *,
        person_id: str | None = None,
        base_version: str | None = None,
        changes: dict[str, Any] | None = None,
        summary: str = "",
        evidence: str = "",
        extra_writable_gate: bool = True,
    ) -> dict[str, Any]:
        """Create, update, or soft-delete a person card under lock, secret scan, and backup."""
        if action not in _VALID_ACTIONS:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "action must be one of create, update, or delete.",
            )
        summary_clean = _require_non_empty_str(summary, "summary")
        evidence_clean = _require_non_empty_str(evidence, "evidence")

        if not extra_writable_gate or not self.config.is_people_writable():
            raise MemDockError(
                ErrorCode.READ_ONLY,
                "Writes are disabled for people store.",
            )
        if not self.host_approval_verified:
            raise MemDockError(
                ErrorCode.APPROVAL_UNVERIFIED,
                "Host write approval has not been verified.",
            )
        assert_not_frozen(self.config.memory_home)

        lock_path = self.config.memory_home / "private" / "locks" / "people.lock"
        with FileLock(lock_path, timeout_seconds=self.lock_timeout_seconds):
            assert_not_frozen(self.config.memory_home)
            if action != "delete":
                self._validate_changes_keys(changes)

            if action == "create":
                return self._handle_create(person_id, base_version, changes)
            if action == "update":
                return self._handle_update(person_id, base_version, changes)
            return self._handle_delete(
                person_id, base_version, changes, summary_clean, evidence_clean
            )

    def _normalize_meta_fields(
        self,
        changes: dict[str, Any],
        *,
        is_create: bool,
    ) -> tuple[dict[str, Any], set[str]]:
        meta_updates: dict[str, Any] = {}
        remove_keys: set[str] = set()

        for key, value in changes.items():
            if key in {"body", "replace"}:
                continue
            if key == "name":
                meta_updates["name"] = _require_non_empty_str(value, "name")
            elif key == "status":
                if is_create and value is None:
                    meta_updates["status"] = "unverified"
                else:
                    meta_updates["status"] = _validate_status(value)
            elif key == "visibility":
                if is_create and value is None:
                    meta_updates["visibility"] = "private"
                else:
                    meta_updates["visibility"] = _validate_visibility(value)
            elif key in {"aliases", "tags"}:
                if value is None:
                    remove_keys.add(key)
                else:
                    meta_updates[key] = _validate_str_list(value, key)
            elif key in {"identity_verified_as_of", "last_contact_at"}:
                if value is None:
                    remove_keys.add(key)
                else:
                    meta_updates[key] = _validate_iso_date(value, key)
            elif key in {"disambiguation", "org", "role", "relationship"}:
                cleaned = _validate_optional_str_field(value, key)
                if cleaned is None:
                    remove_keys.add(key)
                else:
                    meta_updates[key] = cleaned
            else:
                # Extra whitelisted field
                if value is None:
                    remove_keys.add(key)
                else:
                    meta_updates[key] = value

        return (meta_updates, remove_keys)

    def _handle_create(
        self,
        person_id: str | None,
        base_version: str | None,
        changes: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if person_id is not None and (
            not isinstance(person_id, str) or person_id.strip() != ""
        ):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "create must not specify person_id.",
            )
        if base_version is not None and (
            not isinstance(base_version, str) or base_version.strip() != ""
        ):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "create must not specify base_version.",
            )
        if not isinstance(changes, dict) or "replace" in changes:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "create requires changes mapping without 'replace'.",
            )

        name = _require_non_empty_str(changes.get("name"), "name")

        raw_body = changes.get("body", "")
        if raw_body is None:
            body = ""
        elif isinstance(raw_body, str):
            body = raw_body
        else:
            raise MemDockError(ErrorCode.INVALID_ARGUMENT, "body must be a string.")

        meta_updates, _remove_keys = self._normalize_meta_fields(
            changes, is_create=True
        )
        pdir = self.people_dir()
        new_id = self._generate_unique_person_id(pdir)

        frontmatter: dict[str, Any] = {
            "id": new_id,
            "name": name,
            "status": meta_updates.get("status", "unverified"),
            "visibility": meta_updates.get("visibility", "private"),
            "updated": date.today().isoformat(),
        }
        for key, value in meta_updates.items():
            if key in {"name", "status", "visibility"}:
                continue
            frontmatter[key] = value

        new_bytes = render_new_card(frontmatter, body).encode("utf-8")
        self._assert_no_secrets(new_bytes)

        target_path = assert_within_root(pdir / f"{new_id}.md", pdir)
        atomic_write_with_backup(
            self.config.memory_home,
            target_path,
            new_bytes,
            backup_id=f"people_{new_id}",
            post_verify=lambda p: self._verify_written_person(pdir, p),
        )
        self.invalidate()
        result: dict[str, Any] = {
            "status": "created",
            "id": new_id,
            "layer": "people",
            "version": compute_version(new_bytes),
        }
        hint = self._maybe_verification_hint(
            changes, meta_updates, str(frontmatter["status"])
        )
        if hint is not None:
            result["hint"] = hint
        return result

    @staticmethod
    def _maybe_verification_hint(
        changes: dict[str, Any],
        meta_updates: dict[str, Any],
        effective_status: str,
    ) -> str | None:
        if (
            "identity_verified_as_of" in meta_updates
            and changes.get("status") is None
            and effective_status == "unverified"
        ):
            return (
                "Person status is still 'unverified'; pass status='verified' "
                "if identity is confirmed."
            )
        return None

    def _handle_update(
        self,
        person_id: str | None,
        base_version: str | None,
        changes: dict[str, Any] | None,
    ) -> dict[str, Any]:
        target_id = _require_non_empty_str(person_id, "person_id")
        expected_version = _require_non_empty_str(base_version, "base_version")
        if not isinstance(changes, dict) or not changes:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "update requires a non-empty changes mapping.",
            )
        if "body" in changes and "replace" in changes:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "Cannot specify both 'body' and 'replace' in the same update.",
            )

        card = self.resolve(target_id)
        if card is None:
            raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)
        if card.version != expected_version:
            raise MemDockError(
                ErrorCode.VERSION_CONFLICT,
                "Person card version conflict; re-read the card before updating.",
            )

        orig_bytes = card.file_path.read_bytes()
        if compute_version(orig_bytes) != expected_version:
            raise MemDockError(
                ErrorCode.VERSION_CONFLICT,
                "Person card version conflict; re-read the card before updating.",
            )
        orig_text = orig_bytes.decode("utf-8")
        parsed = parse_document(orig_text)

        new_body: str | None = None
        if "body" in changes:
            raw_body = changes["body"]
            if not isinstance(raw_body, str):
                raise MemDockError(ErrorCode.INVALID_ARGUMENT, "body must be a string.")
            new_body = raw_body
        elif "replace" in changes:
            rep = changes["replace"]
            if (
                not isinstance(rep, dict)
                or not isinstance(rep.get("before"), str)
                or rep["before"] == ""
                or not isinstance(rep.get("after"), str)
            ):
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    "replace must be a dict with non-empty string 'before' and string 'after'.",
                )
            norm_body = _normalize_lf(parsed.body)
            norm_before = _normalize_lf(rep["before"])
            norm_after = _normalize_lf(rep["after"])
            match_count = norm_body.count(norm_before)
            if match_count != 1:
                raise MemDockError(
                    ErrorCode.REPLACE_NOT_UNIQUE,
                    f"Replacement target matched {match_count} times; expected exactly 1.",
                )
            new_body = norm_body.replace(norm_before, norm_after, 1)

        meta_updates, remove_keys = self._normalize_meta_fields(
            changes, is_create=False
        )

        candidate_bytes = update_frontmatter_lines(
            orig_text,
            meta_updates,
            new_body,
            remove_keys=remove_keys or None,
        ).encode("utf-8")

        effective_status = str(meta_updates.get("status", card.status))
        hint = self._maybe_verification_hint(changes, meta_updates, effective_status)

        if candidate_bytes == orig_bytes:
            unchanged_result: dict[str, Any] = {
                "status": "unchanged",
                "id": card.id,
                "layer": "people",
                "version": card.version,
            }
            if hint is not None:
                unchanged_result["hint"] = hint
            return unchanged_result

        updates_with_ts = dict(meta_updates)
        updates_with_ts["updated"] = date.today().isoformat()
        final_bytes = update_frontmatter_lines(
            orig_text,
            updates_with_ts,
            new_body,
            remove_keys=remove_keys or None,
        ).encode("utf-8")
        self._assert_no_secrets(
            final_bytes,
            orig_had_secrets=bool(scan_card_text(orig_text)),
        )

        pdir = self.people_dir()
        resolved_target = assert_within_root(card.file_path, pdir)
        atomic_write_with_backup(
            self.config.memory_home,
            resolved_target,
            final_bytes,
            backup_id=f"people_{card.id}",
            old_path=card.file_path,
            expected_orig_bytes=orig_bytes,
            post_verify=lambda p: self._verify_written_person(pdir, p),
        )
        self.invalidate()
        updated_result: dict[str, Any] = {
            "status": "updated",
            "id": card.id,
            "layer": "people",
            "version": compute_version(final_bytes),
        }
        if hint is not None:
            updated_result["hint"] = hint
        return updated_result

    def _handle_delete(
        self,
        person_id: str | None,
        base_version: str | None,
        changes: dict[str, Any] | None,
        summary: str,
        evidence: str,
    ) -> dict[str, Any]:
        target_id = _require_non_empty_str(person_id, "person_id")
        expected_version = _require_non_empty_str(base_version, "base_version")
        if changes:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "delete must not include changes.",
            )

        card = self.resolve(target_id)
        if card is None:
            raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)
        if card.version != expected_version:
            raise MemDockError(
                ErrorCode.VERSION_CONFLICT,
                "Person card version conflict; re-read the card before deleting.",
            )

        backups_dir = self.config.memory_home / "private" / "backups"
        trash_dir = self.config.memory_home / "private" / "trash"
        backups_dir.mkdir(parents=True, exist_ok=True)
        trash_dir.mkdir(parents=True, exist_ok=True)

        ts = _utc_timestamp()
        rand4 = secrets.token_hex(2)
        trash_stem = f"{ts}_{rand4}_people_{card.id}"
        backup_path = backups_dir / f"{trash_stem}.md"
        trash_path = trash_dir / f"{trash_stem}.md"
        meta_path = trash_dir / f"{trash_stem}.meta.json"

        try:
            orig_bytes = card.file_path.read_bytes()
        except OSError as exc:
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "Failed to move person card to recoverable trash.",
            ) from exc
        if compute_version(orig_bytes) != expected_version:
            raise MemDockError(
                ErrorCode.VERSION_CONFLICT,
                "Person card version conflict; re-read the card before deleting.",
            )

        meta_bytes = json.dumps(
            {
                "entity_kind": "people",
                "card_id": card.id,
                "rel_path": f"{card.id}.md",
                "layer": "people",
                "deleted_at": ts,
                "summary": summary,
                "evidence": evidence,
            },
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")

        try:
            _write_bytes_fsync(backup_path, orig_bytes)
            _write_bytes_fsync(meta_path, meta_bytes)
            _safe_replace_file(card.file_path, trash_path)
        except OSError as exc:
            with suppress(OSError):
                meta_path.unlink(missing_ok=True)
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "Failed to move person card to recoverable trash.",
            ) from exc

        self.invalidate()
        return {
            "status": "deleted",
            "id": card.id,
            "layer": "people",
            "recoverable": True,
        }
