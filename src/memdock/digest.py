"""External Global Digest Store (`<MEMORY_HOME>/user/digest/`)."""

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
    VALID_VISIBILITIES,
    build_outline,
    count_body_lines,
    extract_section,
    find_private_ranges,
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

VALID_DIGEST_KINDS: frozenset[str] = frozenset({"active", "periodic"})
DIGEST_ID_RE = re.compile(r"^d_[a-f0-9]+$")

CORE_DIGEST_WRITABLE_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "digest_kind",
        "period",
        "covered_spaces",
        "business_fact_as_of",
        "visibility",
        "tags",
        "body",
        "replace",
    }
)
FORBIDDEN_DIGEST_FIELDS: frozenset[str] = FORBIDDEN_SYSTEM_FIELDS | frozenset(
    {"related_cards", "imported_from", "imported_source_hash"}
)

_VALID_ACTIONS: frozenset[str] = frozenset({"create", "update", "delete"})
_VALID_READ_MODES: frozenset[str] = frozenset({"outline", "section", "full"})
_PREFIX_FILTER_KEYS: frozenset[str] = frozenset({"kind", "status", "tag"})
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SNIPPET_MAX_LEN = 160
_MAX_LIMIT = 10
_NOT_FOUND_MESSAGE = "Resource not found."

__all__ = [
    "CORE_DIGEST_WRITABLE_FIELDS",
    "DATA_BOUNDARY_NOTICE",
    "DIGEST_ID_RE",
    "DigestCard",
    "DigestStore",
    "FORBIDDEN_DIGEST_FIELDS",
    "VALID_DIGEST_KINDS",
    "load_digest_card",
]


@dataclass(frozen=True)
class DigestCard:
    """Loaded external global digest card from `<MEMORY_HOME>/user/digest/`."""

    id: str
    file_path: Path
    rel_path: str
    title: str
    digest_kind: str
    period: str | None
    covered_spaces: tuple[str, ...]
    business_fact_as_of: str | None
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


def _validate_digest_kind(value: Any) -> str:
    if not isinstance(value, str):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"digest_kind must be one of: {', '.join(sorted(VALID_DIGEST_KINDS))}.",
        )
    normalized = value.strip().lower()
    if normalized not in VALID_DIGEST_KINDS:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"digest_kind must be one of: {', '.join(sorted(VALID_DIGEST_KINDS))}.",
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


def load_digest_card(digest_dir: Path, file_path: Path) -> DigestCard:
    """Load and validate a single digest card strictly inside digest_dir."""
    resolved_target = assert_within_root(file_path, digest_dir)
    resolved_root = Path(os.path.realpath(str(digest_dir)))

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
            ErrorCode.INVALID_ARGUMENT, "Digest card file is not valid UTF-8."
        ) from exc

    parsed = parse_document(text)
    if not parsed.has_frontmatter:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT, "Digest card file is missing frontmatter."
        )

    fm = parsed.frontmatter
    digest_id = _clean_optional_str(fm.get("id"))
    if digest_id is None or not DIGEST_ID_RE.fullmatch(digest_id):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT, "Digest card file has missing or invalid id."
        )

    title = _clean_optional_str(fm.get("title"))
    if title is None:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT, "Digest card file is missing required 'title'."
        )

    raw_kind = fm.get("digest_kind")
    if (
        isinstance(raw_kind, str)
        and raw_kind.strip().lower() in VALID_DIGEST_KINDS
    ):
        digest_kind = raw_kind.strip().lower()
    else:
        digest_kind = "active"

    raw_visibility = fm.get("visibility")
    if (
        isinstance(raw_visibility, str)
        and raw_visibility.strip().lower() in VALID_VISIBILITIES
    ):
        visibility = raw_visibility.strip().lower()
    else:
        visibility = "private"

    return DigestCard(
        id=digest_id,
        file_path=resolved_target,
        rel_path=rel.as_posix(),
        title=title,
        digest_kind=digest_kind,
        period=_clean_optional_str(fm.get("period")),
        covered_spaces=_normalize_str_tuple(fm.get("covered_spaces")),
        business_fact_as_of=_clean_optional_str(fm.get("business_fact_as_of")),
        visibility=visibility,
        tags=_normalize_str_tuple(fm.get("tags")),
        updated=_clean_optional_str(fm.get("updated")),
        version=compute_version(raw_bytes),
        frontmatter=dict(fm),
        body=parsed.body,
    )


def _parse_digest_query(
    query: str | None,
) -> tuple[list[tuple[str, str]], list[str], str]:
    """Split optional kind:/status:/tag: filters from free-text tokens."""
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


def _matches_digest_filters(
    card: DigestCard,
    filters: list[tuple[str, str]],
) -> bool:
    for key, val_cf in filters:
        if key in {"kind", "status"}:
            if card.digest_kind.casefold() != val_cf:
                return False
        elif key == "tag":
            if not any(val_cf in normalize_text(tag) for tag in card.tags):
                return False
    return True


def _score_digest(
    card: DigestCard,
    normalized_query: str,
    tokens: list[str],
    *,
    has_kind_filter: bool,
) -> tuple[int, bool] | None:
    """Return (score, body_matched) if card matches all tokens, else None."""
    title_norm = normalize_text(card.title)
    meta_parts = [
        part
        for part in (
            card.period or "",
            " ".join(card.covered_spaces),
            " ".join(card.tags),
        )
        if part
    ]
    meta_norm = normalize_text(" ".join(meta_parts))
    body_norm = normalize_text(card.body)
    combined_norm = " ".join(
        part for part in (title_norm, meta_norm, body_norm) if part
    )

    if not all(tok in combined_norm for tok in tokens):
        return None

    title_matched = any(tok in title_norm for tok in tokens)
    meta_matched = any(tok in meta_norm for tok in tokens)
    body_matched = any(tok in body_norm for tok in tokens)

    score = 0
    if title_matched:
        score += 300
    if meta_matched:
        score += 160
    if body_matched:
        score += 50

    if normalized_query in title_norm:
        score += 100
    if meta_norm and normalized_query in meta_norm:
        score += 50
    if body_norm and normalized_query in body_norm:
        score += 40

    if card.digest_kind == "active" and not has_kind_filter:
        score += 20

    return (score, body_matched)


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


def _build_digest_snippet(
    card: DigestCard,
    normalized_query: str,
    tokens: list[str],
    body_matched: bool,
) -> str:
    sanitized_body = " ".join(redact_text(strip_private_blocks(card.body)).split())
    if sanitized_body:
        if body_matched and normalized_query:
            return _window_snippet(sanitized_body, normalized_query, tokens)
        return truncate_lead(sanitized_body, _SNIPPET_MAX_LEN)

    fallback = redact_text(strip_private_blocks(card.title))
    return truncate_lead(" ".join(fallback.split()), _SNIPPET_MAX_LEN)


def _to_digest_index_entry(
    card: DigestCard,
    normalized_query: str,
    tokens: list[str],
    body_matched: bool,
) -> IndexEntry:
    return IndexEntry(
        id=card.id,
        layer="digest",
        title=card.title,
        status_summary=card.digest_kind,
        business_fact_as_of=card.business_fact_as_of,
        updated=card.updated,
        version=card.version,
        snippet=_build_digest_snippet(card, normalized_query, tokens, body_matched),
    )


class DigestStore:
    """External global digest store under `<MEMORY_HOME>/user/digest/`."""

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
        self._cache: dict[str, tuple[int, int, int, DigestCard]] = {}

    def digest_dir(self) -> Path:
        """Return `<memory_home>/user/digest` validated within memory_home."""
        return assert_within_root(
            self.config.memory_home / "user" / "digest",
            self.config.memory_home,
        )

    def invalidate(self) -> None:
        """Clear cached parsed digest cards."""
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

    def list_all_digests(self, *, tolerant: bool = True) -> list[DigestCard]:
        """Load all digest cards from `<memory_home>/user/digest/`."""
        ddir = self.config.memory_home / "user" / "digest"
        if not ddir.is_dir():
            return []
        resolved_dir = assert_within_root(ddir, self.config.memory_home)

        try:
            with os.scandir(resolved_dir) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            if tolerant:
                _warn_stderr(f"Failed to scan digest directory: {exc}")
                return []
            raise MemDockError(
                ErrorCode.GUARD_FAILED, "Failed to scan digest directory."
            ) from exc

        cards: list[DigestCard] = []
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
                card = load_digest_card(resolved_dir, file_path)
            except MemDockError as exc:
                if not tolerant:
                    raise
                _warn_stderr(f"Skipping unreadable digest card '{name}': {exc.message}")
                continue
            except OSError as exc:
                if not tolerant:
                    raise MemDockError(
                        ErrorCode.GUARD_FAILED,
                        f"Failed to read digest card '{name}'.",
                    ) from exc
                _warn_stderr(f"Skipping unreadable digest card '{name}': {exc}")
                continue

            if card.id in seen_ids:
                if not tolerant:
                    raise MemDockError(
                        ErrorCode.DUPLICATE_ID,
                        f"Duplicate digest card ID detected: {card.id}.",
                    )
                _warn_stderr(
                    f"Skipping duplicate digest card id '{card.id}' ({card.rel_path})."
                )
                continue
            seen_ids.add(card.id)
            cards.append(card)

        cards.sort(key=lambda c: c.rel_path)
        return cards

    def _scan_digests_cached(self) -> list[DigestCard]:
        ddir = self.config.memory_home / "user" / "digest"
        if not ddir.is_dir():
            self._cache.clear()
            return []
        resolved_dir = assert_within_root(ddir, self.config.memory_home)

        try:
            with os.scandir(resolved_dir) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            _warn_stderr(f"Failed to scan digest directory: {exc}")
            return []

        prev_cache = self._cache
        next_cache: dict[str, tuple[int, int, int, DigestCard]] = {}
        cards: list[DigestCard] = []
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
                    card = load_digest_card(resolved_dir, file_path)
                except MemDockError as exc:
                    _warn_stderr(
                        f"Skipping unreadable digest card '{name}': {exc.message}"
                    )
                    continue
                except OSError as exc:
                    _warn_stderr(f"Skipping unreadable digest card '{name}': {exc}")
                    continue

            if not must_reload and mtime_ns >= 0:
                next_cache[key] = (mtime_ns, size, identity, card)

            if card.id in seen_ids:
                _warn_stderr(
                    f"Skipping duplicate digest card id '{card.id}' ({card.rel_path})."
                )
                continue
            seen_ids.add(card.id)
            cards.append(card)

        self._cache = next_cache
        cards.sort(key=lambda c: c.rel_path)
        return cards

    def resolve(self, digest_id: str) -> DigestCard | None:
        """Resolve a digest card by ID directly from disk without trusting search cache."""
        if not isinstance(digest_id, str):
            return None
        did = digest_id.strip()
        if not DIGEST_ID_RE.fullmatch(did):
            return None

        ddir = self.config.memory_home / "user" / "digest"
        if not ddir.is_dir():
            return None
        resolved_dir = assert_within_root(ddir, self.config.memory_home)

        direct_path = resolved_dir / f"{did}.md"
        if direct_path.exists() or direct_path.is_symlink():
            try:
                card = load_digest_card(resolved_dir, direct_path)
            except MemDockError:
                pass
            else:
                if card.id == did:
                    return card

        for card in self.list_all_digests(tolerant=True):
            if card.id == did:
                return card
        return None

    def get_latest_active_entry(self) -> IndexEntry | None:
        """Return IndexEntry for the latest active digest, falling back to latest periodic."""
        cards = self._scan_digests_cached()
        if not cards:
            return None
        active_cards = [c for c in cards if c.digest_kind == "active"]
        pool = active_cards if active_cards else cards
        latest = max(pool, key=lambda c: (c.updated or "", c.id))
        return _to_digest_index_entry(latest, "", [], False)

    def search(
        self,
        query: str | None = None,
        limit: int = 5,
        cursor: str | None = None,
    ) -> IndexPage:
        """Search external digest cards returning strict 8-key IndexEntry items."""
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

        cards = self._scan_digests_cached()
        prefix_filters, tokens, normalized_query = _parse_digest_query(query)
        has_kind_filter = any(key in {"kind", "status"} for key, _ in prefix_filters)

        if prefix_filters:
            cards = [
                card for card in cards if _matches_digest_filters(card, prefix_filters)
            ]

        ranked: list[tuple[DigestCard, bool]]
        if not tokens:
            filtered = list(cards)
            filtered.sort(key=lambda c: c.id, reverse=True)
            filtered.sort(key=lambda c: c.updated or "", reverse=True)
            filtered.sort(key=lambda c: 0 if c.digest_kind == "active" else 1)
            ranked = [(card, False) for card in filtered]
        else:
            scored: list[tuple[int, DigestCard, bool]] = []
            for card in cards:
                match = _score_digest(
                    card,
                    normalized_query,
                    tokens,
                    has_kind_filter=has_kind_filter,
                )
                if match is not None:
                    score, body_matched = match
                    scored.append((score, card, body_matched))
            scored.sort(key=lambda item: item[1].id, reverse=True)
            scored.sort(key=lambda item: item[1].updated or "", reverse=True)
            scored.sort(key=lambda item: item[0], reverse=True)
            ranked = [(card, body_matched) for _, card, body_matched in scored]

        total = len(ranked)
        page_slice = ranked[offset : offset + limit]
        items = [
            _to_digest_index_entry(card, normalized_query, tokens, body_matched)
            for card, body_matched in page_slice
        ]
        next_cursor = f"offset:{offset + limit}" if offset + limit < total else None
        return IndexPage(items=items, next_cursor=next_cursor)

    def read_digest(
        self,
        digest_id: str,
        *,
        mode: str | None = None,
        section: str | None = None,
        short_card_chars: int = 4000,
        full_budget_chars: int = 12000,
    ) -> dict[str, Any]:
        """Read a digest card with budget safety and <private> range metadata."""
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

        card = self.resolve(digest_id)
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
        payload: dict[str, Any] = {
            "id": card.id,
            "layer": "digest",
            "title": card.title,
            "digest_kind": card.digest_kind,
            "period": card.period,
            "covered_spaces": list(card.covered_spaces),
            "business_fact_as_of": card.business_fact_as_of,
            "visibility": card.visibility,
            "tags": list(card.tags),
            "updated": card.updated,
            "version": card.version,
            "mode_used": effective_mode,
            "budget_exceeded": budget_exceeded,
            "has_private_blocks": bool(private_ranges),
            "private_line_ranges": [[s, e] for s, e in private_ranges],
            "data_boundary_notice": DATA_BOUNDARY_NOTICE,
        }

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
        for key in changes:
            if not isinstance(key, str) or key in FORBIDDEN_DIGEST_FIELDS:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Field '{key}' is a protected system field and cannot be written.",
                )
            if key not in CORE_DIGEST_WRITABLE_FIELDS:
                allowed_list = ", ".join(sorted(CORE_DIGEST_WRITABLE_FIELDS))
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Field '{key}' is not allowed for digest cards. "
                    f"Allowed fields: {allowed_list}.",
                )

    def _generate_unique_digest_id(self, digest_dir: Path) -> str:
        existing_ids = {d.id for d in self.list_all_digests(tolerant=True)}
        candidate = f"d_{secrets.token_hex(4)}"
        while candidate in existing_ids or (digest_dir / f"{candidate}.md").exists():
            candidate = f"d_{secrets.token_hex(4)}"
        return candidate

    def _verify_written_digest(self, digest_dir: Path, card_path: Path) -> None:
        self._assert_no_secrets(card_path.read_bytes())
        load_digest_card(digest_dir, card_path)

    def write_digest(
        self,
        action: str,
        *,
        digest_id: str | None = None,
        base_version: str | None = None,
        changes: dict[str, Any] | None = None,
        summary: str = "",
        evidence: str = "",
    ) -> dict[str, Any]:
        """Create, update, or soft-delete a digest card under lock, secret scan, and backup."""
        if action not in _VALID_ACTIONS:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "action must be one of create, update, or delete.",
            )
        summary_clean = _require_non_empty_str(summary, "summary")
        evidence_clean = _require_non_empty_str(evidence, "evidence")

        if not self.config.is_digest_writable():
            raise MemDockError(
                ErrorCode.READ_ONLY,
                "Writes are disabled for digest store.",
            )
        if not self.host_approval_verified:
            raise MemDockError(
                ErrorCode.APPROVAL_UNVERIFIED,
                "Host write approval has not been verified.",
            )
        assert_not_frozen(self.config.memory_home)

        lock_path = self.config.memory_home / "private" / "locks" / "digest.lock"
        with FileLock(lock_path, timeout_seconds=self.lock_timeout_seconds):
            assert_not_frozen(self.config.memory_home)
            if action != "delete":
                self._validate_changes_keys(changes)

            if action == "create":
                return self._handle_create(digest_id, base_version, changes)
            if action == "update":
                return self._handle_update(digest_id, base_version, changes)
            return self._handle_delete(
                digest_id, base_version, changes, summary_clean, evidence_clean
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
            if key == "title":
                meta_updates["title"] = _require_non_empty_str(value, "title")
            elif key == "digest_kind":
                if is_create and value is None:
                    meta_updates["digest_kind"] = "active"
                else:
                    meta_updates["digest_kind"] = _validate_digest_kind(value)
            elif key == "visibility":
                if is_create and value is None:
                    meta_updates["visibility"] = "private"
                else:
                    meta_updates["visibility"] = _validate_visibility(value)
            elif key in {"covered_spaces", "tags"}:
                if value is None:
                    remove_keys.add(key)
                else:
                    meta_updates[key] = _validate_str_list(value, key)
            elif key == "business_fact_as_of":
                if value is None:
                    remove_keys.add(key)
                else:
                    meta_updates[key] = _validate_iso_date(value, key)
            elif key == "period":
                cleaned = _validate_optional_str_field(value, key)
                if cleaned is None:
                    remove_keys.add(key)
                else:
                    meta_updates[key] = cleaned

        return (meta_updates, remove_keys)

    def _handle_create(
        self,
        digest_id: str | None,
        base_version: str | None,
        changes: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if digest_id is not None and (
            not isinstance(digest_id, str) or digest_id.strip() != ""
        ):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "create must not specify digest_id.",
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

        title = _require_non_empty_str(changes.get("title"), "title")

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
        ddir = self.digest_dir()
        new_id = self._generate_unique_digest_id(ddir)

        frontmatter: dict[str, Any] = {
            "id": new_id,
            "title": title,
            "digest_kind": meta_updates.get("digest_kind", "active"),
            "visibility": meta_updates.get("visibility", "private"),
            "updated": date.today().isoformat(),
        }
        for key, value in meta_updates.items():
            if key in {"title", "digest_kind", "visibility"}:
                continue
            frontmatter[key] = value

        new_bytes = render_new_card(frontmatter, body).encode("utf-8")
        self._assert_no_secrets(new_bytes)

        target_path = assert_within_root(ddir / f"{new_id}.md", ddir)
        atomic_write_with_backup(
            self.config.memory_home,
            target_path,
            new_bytes,
            backup_id=f"digest_{new_id}",
            post_verify=lambda p: self._verify_written_digest(ddir, p),
        )
        self.invalidate()
        return {
            "status": "created",
            "id": new_id,
            "layer": "digest",
            "version": compute_version(new_bytes),
        }

    def _handle_update(
        self,
        digest_id: str | None,
        base_version: str | None,
        changes: dict[str, Any] | None,
    ) -> dict[str, Any]:
        target_id = _require_non_empty_str(digest_id, "digest_id")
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
                "Digest card version conflict; re-read the card before updating.",
            )

        orig_bytes = card.file_path.read_bytes()
        if compute_version(orig_bytes) != expected_version:
            raise MemDockError(
                ErrorCode.VERSION_CONFLICT,
                "Digest card version conflict; re-read the card before updating.",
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

        if candidate_bytes == orig_bytes:
            return {
                "status": "unchanged",
                "id": card.id,
                "layer": "digest",
                "version": card.version,
            }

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

        ddir = self.digest_dir()
        resolved_target = assert_within_root(card.file_path, ddir)
        atomic_write_with_backup(
            self.config.memory_home,
            resolved_target,
            final_bytes,
            backup_id=f"digest_{card.id}",
            old_path=card.file_path,
            expected_orig_bytes=orig_bytes,
            post_verify=lambda p: self._verify_written_digest(ddir, p),
        )
        self.invalidate()
        return {
            "status": "updated",
            "id": card.id,
            "layer": "digest",
            "version": compute_version(final_bytes),
        }

    def _handle_delete(
        self,
        digest_id: str | None,
        base_version: str | None,
        changes: dict[str, Any] | None,
        summary: str,
        evidence: str,
    ) -> dict[str, Any]:
        target_id = _require_non_empty_str(digest_id, "digest_id")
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
                "Digest card version conflict; re-read the card before deleting.",
            )

        backups_dir = self.config.memory_home / "private" / "backups"
        trash_dir = self.config.memory_home / "private" / "trash"
        backups_dir.mkdir(parents=True, exist_ok=True)
        trash_dir.mkdir(parents=True, exist_ok=True)

        ts = _utc_timestamp()
        rand4 = secrets.token_hex(2)
        trash_stem = f"{ts}_{rand4}_digest_{card.id}"
        backup_path = backups_dir / f"{trash_stem}.md"
        trash_path = trash_dir / f"{trash_stem}.md"
        meta_path = trash_dir / f"{trash_stem}.meta.json"

        try:
            orig_bytes = card.file_path.read_bytes()
        except OSError as exc:
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "Failed to move digest card to recoverable trash.",
            ) from exc
        if compute_version(orig_bytes) != expected_version:
            raise MemDockError(
                ErrorCode.VERSION_CONFLICT,
                "Digest card version conflict; re-read the card before deleting.",
            )

        meta_bytes = json.dumps(
            {
                "entity_kind": "digest",
                "card_id": card.id,
                "rel_path": f"{card.id}.md",
                "layer": "digest",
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
                "Failed to move digest card to recoverable trash.",
            ) from exc

        self.invalidate()
        return {
            "status": "deleted",
            "id": card.id,
            "layer": "digest",
            "recoverable": True,
        }
