"""IndexBackend protocol and on-demand ScanIndexBackend (Stage 1b)."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from memdock.cards import (
    MANAGED_DIR_TO_LAYER,
    Card,
    load_card,
    scan_space_cards,
)
from memdock.errors import ErrorCode, MemDockError
from memdock.security import assert_within_root

_VALID_LAYERS: frozenset[str] = frozenset({"L0", "L1", "L2"})
_METADATA_FIELDS: tuple[str, ...] = ("project", "scope_id", "topic")
_SNIPPET_MAX_LEN = 160
_MAX_LIMIT = 10


@dataclass(frozen=True)
class IndexEntry:
    """Compact search result metadata without file paths or full document bodies."""

    id: str
    layer: str
    title: str
    status_summary: str
    business_fact_as_of: str | None
    updated: str | None
    version: str
    snippet: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize entry fields to a JSON-compatible dictionary."""
        return {
            "id": self.id,
            "layer": self.layer,
            "title": self.title,
            "status_summary": self.status_summary,
            "business_fact_as_of": self.business_fact_as_of,
            "updated": self.updated,
            "version": self.version,
            "snippet": self.snippet,
        }


@dataclass(frozen=True)
class IndexPage:
    """Paginated search result page."""

    items: list[IndexEntry]
    next_cursor: str | None


@runtime_checkable
class IndexBackend(Protocol):
    """Protocol implemented by memory search and resolution backends."""

    def search(
        self,
        bound_space: str,
        query: str | None = None,
        layer: str | None = None,
        limit: int = 5,
        cursor: str | None = None,
    ) -> IndexPage: ...

    def resolve(self, bound_space: str, card_id: str) -> Card | None: ...


def _normalize_text(text: str) -> str:
    """Casefold and collapse whitespace runs into single spaces."""
    return " ".join(text.casefold().split())


def _validate_search_args(
    query: str | None,
    layer: str | None,
    limit: int,
    cursor: str | None,
) -> int:
    if query is not None and not isinstance(query, str):
        raise MemDockError(ErrorCode.INVALID_ARGUMENT, "query must be a string or null.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= _MAX_LIMIT):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"limit must be an integer between 1 and {_MAX_LIMIT}.",
        )
    if layer is not None and (not isinstance(layer, str) or layer not in _VALID_LAYERS):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "layer must be one of L0, L1, or L2.",
        )
    return _parse_cursor(cursor)


def _parse_cursor(cursor: str | None) -> int:
    if cursor is None:
        return 0
    if not isinstance(cursor, str):
        raise MemDockError(ErrorCode.INVALID_ARGUMENT, "Invalid cursor format.")
    raw = cursor.removeprefix("offset:") if cursor.startswith("offset:") else cursor
    if not raw or not raw.isascii() or not raw.isdigit():
        raise MemDockError(ErrorCode.INVALID_ARGUMENT, f"Invalid cursor: {cursor!r}")
    return int(raw)


def _status_summary(card: Card) -> str:
    if card.layer == "L0":
        return card.lifecycle or "active"
    if card.layer == "L1":
        return card.validity or "unknown"
    if card.layer == "L2":
        return card.validity or "active"
    return "unknown"


def _extract_meta_values(card: Card) -> list[str]:
    values: list[str] = list(card.tags)
    for key in _METADATA_FIELDS:
        raw = card.frontmatter.get(key)
        if raw is None or isinstance(raw, bool):
            continue
        if isinstance(raw, (list, tuple)):
            for item in raw:
                if item is not None and not isinstance(item, bool):
                    text = str(item).strip()
                    if text:
                        values.append(text)
        else:
            text = str(raw).strip()
            if text:
                values.append(text)
    return values


def _truncate_lead(text: str, max_len: int = _SNIPPET_MAX_LEN) -> str:
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def _build_snippet(
    card: Card,
    normalized_query: str,
    tokens: list[str],
    body_matched: bool,
) -> str:
    body_single = " ".join(card.body.split())
    if not body_single:
        return _truncate_lead(" ".join(card.title.split()))

    if not body_matched or not normalized_query:
        return _truncate_lead(body_single)

    if len(body_single) <= _SNIPPET_MAX_LEN:
        return body_single

    body_cf = body_single.casefold()
    match_idx = body_cf.find(normalized_query)
    match_len = len(normalized_query)
    if match_idx == -1:
        best: tuple[int, int] | None = None
        for tok in tokens:
            pos = body_cf.find(tok)
            if pos != -1 and (best is None or pos < best[0]):
                best = (pos, len(tok))
        if best is None:
            return _truncate_lead(body_single)
        match_idx, match_len = best

    match_idx = min(match_idx, max(0, len(body_single) - 1))
    window_budget = _SNIPPET_MAX_LEN - 6
    visible_len = min(match_len, window_budget)
    half = (window_budget - visible_len) // 2
    start = max(0, match_idx - half)
    end = start + window_budget
    if end > len(body_single):
        end = len(body_single)
        start = max(0, end - window_budget)

    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(body_single) else ""
    return f"{prefix}{body_single[start:end]}{suffix}"


def _score_card(
    card: Card,
    normalized_query: str,
    tokens: list[str],
) -> tuple[int, bool] | None:
    """Return (score, body_matched) if card matches all tokens, else None."""
    title_norm = _normalize_text(card.title)
    meta_norm = _normalize_text(" ".join(_extract_meta_values(card)))
    body_norm = _normalize_text(card.body)
    combined_norm = " ".join(part for part in (title_norm, meta_norm, body_norm) if part)

    if not all(tok in combined_norm for tok in tokens):
        return None

    title_matched = any(tok in title_norm for tok in tokens)
    meta_matched = any(tok in meta_norm for tok in tokens)
    body_matched = any(tok in body_norm for tok in tokens)

    score = 0
    if title_matched:
        score += 300
    if meta_matched:
        score += 150
    if body_matched:
        score += 50

    if normalized_query in title_norm:
        score += 100
    if normalized_query in meta_norm or normalized_query in body_norm:
        score += 40

    return (score, body_matched)


def _to_index_entry(
    card: Card,
    normalized_query: str,
    tokens: list[str],
    body_matched: bool,
) -> IndexEntry:
    assert card.id is not None
    return IndexEntry(
        id=card.id,
        layer=card.layer,
        title=card.title,
        status_summary=_status_summary(card),
        business_fact_as_of=card.business_fact_as_of,
        updated=card.updated,
        version=card.version,
        snippet=_build_snippet(card, normalized_query, tokens, body_matched),
    )


_IGNORED_INDEX_FILENAMES = frozenset({"memory_index.md", "l1_catalog.md"})


def _iter_managed_md_entries(
    root_dir: Path,
) -> list[tuple[Path, int, int, bool]]:
    """Collect (path, mtime_ns, size, is_symlink) under a managed subdir without following symlinks."""
    results: list[tuple[Path, int, int, bool]] = []
    stack: list[Path] = [root_dir]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if name.startswith(".") or name.lower() == "private":
                continue
            is_link = entry.is_symlink()
            if not is_link and entry.is_dir(follow_symlinks=False):
                stack.append(Path(entry.path))
                continue
            if not name.lower().endswith(".md"):
                continue
            if name.lower() in _IGNORED_INDEX_FILENAMES:
                continue
            if is_link:
                results.append((Path(entry.path), -1, -1, True))
            elif entry.is_file(follow_symlinks=False):
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    results.append((Path(entry.path), -1, -1, True))
                else:
                    results.append((Path(entry.path), st.st_mtime_ns, st.st_size, False))
    return results


class ScanIndexBackend:
    """Space-scoped scan backend with per-process (mtime_ns, size) search cache.

    ``search()`` reuses parsed cards whose ``(mtime_ns, size)`` are unchanged while
    detecting file additions, removals, moves, modifications, and symlinks.
    ``resolve()`` always reads directly from disk so ``mem_read``, write version
    checks, and profile revocation checks never trust cached state.
    """

    def __init__(self, memory_home: Path) -> None:
        self.memory_home = memory_home
        self._cache: dict[str, dict[str, tuple[int, int, Card]]] = {}

    def invalidate(self, bound_space: str | None = None) -> None:
        """Immediately evict cached search entries for bound_space (or all spaces)."""
        if bound_space is None:
            self._cache.clear()
        else:
            self._cache.pop(bound_space, None)

    @staticmethod
    def _assert_unique_ids(cards: list[Card]) -> list[Card]:
        seen_ids: set[str] = set()
        for card in cards:
            if card.id:
                if card.id in seen_ids:
                    raise MemDockError(
                        ErrorCode.DUPLICATE_ID,
                        "Duplicate card ID detected in space.",
                    )
                seen_ids.add(card.id)
        return cards

    def _scan_unique_cards_cached(self, bound_space: str) -> list[Card]:
        spaces_root = self.memory_home / "spaces"
        space_root = assert_within_root(spaces_root / bound_space, spaces_root)
        if not space_root.is_dir():
            self._cache.pop(bound_space, None)
            return []

        prev_cache = self._cache.get(bound_space, {})
        next_cache: dict[str, tuple[int, int, Card]] = {}
        cards: list[Card] = []

        for dir_name in sorted(MANAGED_DIR_TO_LAYER):
            subdir = space_root / dir_name
            if subdir.is_symlink():
                assert_within_root(subdir, space_root)
            if not subdir.is_dir():
                continue
            for file_path, mtime_ns, size, must_reload in _iter_managed_md_entries(subdir):
                key = os.path.normcase(str(file_path))
                cached = None if must_reload else prev_cache.get(key)
                if cached is not None and cached[0] == mtime_ns and cached[1] == size:
                    card = cached[2]
                else:
                    card = load_card(bound_space, space_root, file_path)
                    if not must_reload:
                        try:
                            st = file_path.stat()
                            mtime_ns, size = st.st_mtime_ns, st.st_size
                        except OSError:
                            mtime_ns, size = -1, -1
                if not must_reload and mtime_ns >= 0:
                    next_cache[key] = (mtime_ns, size, card)
                cards.append(card)

        cards.sort(key=lambda c: c.rel_path)
        self._cache[bound_space] = next_cache
        return self._assert_unique_ids(cards)

    def _scan_unique_cards_fresh(self, bound_space: str) -> list[Card]:
        cards = scan_space_cards(self.memory_home, bound_space)
        return self._assert_unique_ids(cards)

    def search(
        self,
        bound_space: str,
        query: str | None = None,
        layer: str | None = None,
        limit: int = 5,
        cursor: str | None = None,
    ) -> IndexPage:
        """Search active cards inside bound_space with strict ranking and pagination."""
        offset = _validate_search_args(query, layer, limit, cursor)
        cards = self._scan_unique_cards_cached(bound_space)
        eligible = [card for card in cards if card.is_active and card.id is not None]

        normalized_query = _normalize_text(query) if query is not None else ""
        tokens: list[str] = normalized_query.split() if normalized_query else []
        if not tokens:
            target_layer = layer if layer is not None else "L0"
            filtered = [card for card in eligible if card.layer == target_layer]
            filtered.sort(key=lambda c: (c.title, c.id or ""))
            filtered.sort(key=lambda c: c.updated or "", reverse=True)
            ranked: list[tuple[Card, bool]] = [(card, False) for card in filtered]
        else:
            if layer is not None:
                eligible = [card for card in eligible if card.layer == layer]
            scored: list[tuple[int, Card, bool]] = []
            for card in eligible:
                match = _score_card(card, normalized_query, tokens)
                if match is not None:
                    score, body_matched = match
                    scored.append((score, card, body_matched))
            scored.sort(key=lambda item: (item[1].title, item[1].id or ""))
            scored.sort(
                key=lambda item: (item[0], item[1].updated or ""),
                reverse=True,
            )
            ranked = [(card, body_matched) for _, card, body_matched in scored]

        total = len(ranked)
        page_slice = ranked[offset : offset + limit]
        items = [
            _to_index_entry(card, normalized_query, tokens, body_matched)
            for card, body_matched in page_slice
        ]
        next_cursor = f"offset:{offset + limit}" if offset + limit < total else None
        return IndexPage(items=items, next_cursor=next_cursor)

    def resolve(self, bound_space: str, card_id: str) -> Card | None:
        """Resolve a card by ID strictly inside bound_space directly from disk."""
        if not isinstance(card_id, str) or not card_id.strip():
            return None
        cards = self._scan_unique_cards_fresh(bound_space)
        for card in cards:
            if card.id == card_id:
                return card
        return None
