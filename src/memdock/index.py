"""IndexBackend protocol and on-demand ScanIndexBackend (Stage 1b)."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import sys
from typing import Any, Protocol, runtime_checkable

from memdock.cards import (
    MANAGED_DIR_TO_LAYER,
    Card,
    load_card,
    scan_space_cards,
    strip_private_blocks,
)
from memdock.config import HubConfig
from memdock.errors import ErrorCode, MemDockError
from memdock.secret_scan import redact_text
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


def normalize_text(text: str) -> str:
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
    return parse_cursor(cursor)


def parse_cursor(cursor: str | None) -> int:
    """Parse an offset pagination cursor into a non-negative integer offset."""
    if cursor is None:
        return 0
    if not isinstance(cursor, str):
        raise MemDockError(ErrorCode.INVALID_ARGUMENT, "Invalid cursor format.")
    raw = cursor.removeprefix("offset:") if cursor.startswith("offset:") else cursor
    if not raw or not raw.isascii() or not raw.isdigit():
        raise MemDockError(ErrorCode.INVALID_ARGUMENT, f"Invalid cursor: {cursor!r}")
    return int(raw)


def status_summary(card: Card) -> str:
    """Return a concise layer-appropriate lifecycle or validity summary for a card."""
    if card.layer == "L0":
        return card.lifecycle or "active"
    if card.layer == "L1":
        return card.validity or "unknown"
    if card.layer == "L2":
        return card.validity or "active"
    return "unknown"


def _extract_frontmatter_strings(card: Card, *keys: str) -> list[str]:
    values: list[str] = []
    for key in keys:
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


def _extract_meta_values(card: Card) -> list[str]:
    return [*card.tags, *_extract_frontmatter_strings(card, *_METADATA_FIELDS)]


_PREFIX_FILTER_KEYS: frozenset[str] = frozenset({"project", "scope", "tag"})


def _warn_stderr(message: str) -> None:
    line = f"[WARN] {message}\n"
    try:
        sys.stderr.write(line)
        sys.stderr.flush()
    except OSError:
        pass


def parse_space_prefix_filters(query: str | None) -> tuple[list[str], str]:
    """Extract `space:<id>` union filters and return `(space_filters, remaining_query)`."""
    if query is None:
        return ([], "")
    space_filters: list[str] = []
    seen: set[str] = set()
    remaining_tokens: list[str] = []
    for raw_tok in query.split():
        if ":" in raw_tok:
            key_raw, val_raw = raw_tok.split(":", 1)
            if key_raw.casefold() == "space":
                val = val_raw.strip()
                if val:
                    if val not in seen:
                        seen.add(val)
                        space_filters.append(val)
                    continue
        remaining_tokens.append(raw_tok)
    return (space_filters, " ".join(remaining_tokens))


def _parse_query_filters(
    query: str | None,
) -> tuple[list[tuple[str, str]], list[str], str]:
    """Split optional `project:`/`scope:`/`tag:` filters from free-text tokens."""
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


def _matches_prefix_filters(card: Card, filters: list[tuple[str, str]]) -> bool:
    for key, val_cf in filters:
        if key == "project":
            candidates = [
                normalize_text(v)
                for v in _extract_frontmatter_strings(card, "project", "scope_id")
            ]
        elif key == "scope":
            candidates = [
                normalize_text(v)
                for v in _extract_frontmatter_strings(card, "scope_id", "scope_type")
            ]
        else:
            candidates = [normalize_text(tag) for tag in card.tags]
        if not any(val_cf in cand for cand in candidates):
            return False
    return True


def truncate_lead(text: str, max_len: int = _SNIPPET_MAX_LEN) -> str:
    """Truncate text to max_len characters, appending ellipsis when shortened."""
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def _build_snippet(
    card: Card,
    normalized_query: str,
    tokens: list[str],
    body_matched: bool,
) -> str:
    sanitized_body = redact_text(strip_private_blocks(card.body))
    body_single = " ".join(sanitized_body.split())
    if not body_single:
        return truncate_lead(" ".join(card.title.split()))

    if not body_matched or not normalized_query:
        return truncate_lead(body_single)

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
            return truncate_lead(body_single)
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
    title_norm = normalize_text(card.title)
    meta_norm = normalize_text(" ".join(_extract_meta_values(card)))
    body_norm = normalize_text(card.body)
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
        status_summary=status_summary(card),
        business_fact_as_of=card.business_fact_as_of,
        updated=card.updated,
        version=card.version,
        snippet=_build_snippet(card, normalized_query, tokens, body_matched),
    )


_IGNORED_INDEX_FILENAMES = frozenset({"memory_index.md", "l1_catalog.md"})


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


def _iter_managed_md_entries(
    root_dir: Path,
    space_root: Path,
) -> list[tuple[Path, int, int, int, bool]]:
    """Collect (path, mtime_ns, size, ino, must_reload) without following links or junctions."""
    results: list[tuple[Path, int, int, int, bool]] = []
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
            is_link = entry.is_symlink() or _is_entry_junction(entry)
            if not is_link and entry.is_dir(follow_symlinks=False):
                stack.append(Path(entry.path))
                continue
            if is_link:
                entry_path = Path(entry.path)
                if not name.lower().endswith(".md") or name.lower() in _IGNORED_INDEX_FILENAMES:
                    # Never descend blindly into symlinks or NTFS junctions; reject escapes.
                    assert_within_root(entry_path, space_root)
                    continue
                results.append((entry_path, -1, -1, -1, True))
                continue
            if not name.lower().endswith(".md"):
                continue
            if name.lower() in _IGNORED_INDEX_FILENAMES:
                continue
            if entry.is_file(follow_symlinks=False):
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    results.append((Path(entry.path), -1, -1, -1, True))
                else:
                    # On POSIX DirEntry.stat().st_ino is the real inode; on Windows it is 0
                    # (FindFirstFileW omits file index), so fall back to st_ctime_ns (NTFS
                    # creation timestamp) which changes on atomic os.replace at zero syscall cost.
                    identity = st.st_ino if st.st_ino != 0 else st.st_ctime_ns
                    results.append(
                        (Path(entry.path), st.st_mtime_ns, st.st_size, identity, False)
                    )
    return results


class ScanIndexBackend:
    """Space-scoped scan backend with per-process (mtime_ns, size, ino) search cache.

    ``search()`` reuses parsed cards whose ``(mtime_ns, size, ino)`` are unchanged while
    detecting file additions, removals, moves, modifications, inode replacements, and
    symlinks/junctions. ``resolve()`` always reads directly from disk so ``mem_read``,
    write version checks, and profile revocation checks never trust cached state.
    """

    def __init__(
        self, memory_home: Path, *, config: HubConfig | None = None
    ) -> None:
        self.memory_home = memory_home
        self._config = config
        self._cache: dict[str, dict[str, tuple[int, int, int, Card]]] = {}

    def update_config(self, config: HubConfig) -> None:
        """Refresh the HubConfig used to resolve external and in_repo space roots."""
        self._config = config

    def _resolve_space_root(self, bound_space: str) -> Path:
        if self._config is not None:
            return self._config.resolve_space_root(bound_space)
        spaces_root = self.memory_home / "spaces"
        return assert_within_root(spaces_root / bound_space, spaces_root)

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
        space_root = self._resolve_space_root(bound_space)
        if not space_root.is_dir():
            self._cache.pop(bound_space, None)
            return []

        prev_cache = self._cache.get(bound_space, {})
        next_cache: dict[str, tuple[int, int, int, Card]] = {}
        cards: list[Card] = []

        for dir_name in sorted(MANAGED_DIR_TO_LAYER):
            subdir = space_root / dir_name
            if not subdir.exists() and not subdir.is_symlink() and not _is_path_junction(subdir):
                continue
            resolved_subdir = assert_within_root(subdir, space_root)
            if not resolved_subdir.is_dir():
                continue
            for file_path, mtime_ns, size, ino, must_reload in _iter_managed_md_entries(
                resolved_subdir, space_root
            ):
                key = os.path.normcase(str(file_path))
                cached = None if must_reload else prev_cache.get(key)
                if (
                    cached is not None
                    and cached[0] == mtime_ns
                    and cached[1] == size
                    and cached[2] == ino
                ):
                    card = cached[3]
                else:
                    card = load_card(bound_space, space_root, file_path)
                    # Keep the DirEntry stat fingerprint (mtime_ns, size, ino-or-ctime)
                    # directly so subsequent os.scandir() hits match without extra syscalls.
                if not must_reload and mtime_ns >= 0:
                    next_cache[key] = (mtime_ns, size, ino, card)
                cards.append(card)

        cards.sort(key=lambda c: c.rel_path)
        self._cache[bound_space] = next_cache
        return self._assert_unique_ids(cards)

    def scan_space_cards_tolerant(self, bound_space: str) -> list[Card]:
        """Scan cards in bound_space reusing mtime cache, skipping corrupt/duplicate files with [WARN]."""
        try:
            space_root = self._resolve_space_root(bound_space)
        except MemDockError as exc:
            _warn_stderr(f"Skipping unreadable space '{bound_space}': {exc.message}")
            return []

        if not space_root.is_dir():
            self._cache.pop(bound_space, None)
            return []

        prev_cache = self._cache.get(bound_space, {})
        next_cache: dict[str, tuple[int, int, int, Card]] = {}
        loaded_cards: list[Card] = []

        for dir_name in sorted(MANAGED_DIR_TO_LAYER):
            subdir = space_root / dir_name
            if (
                not subdir.exists()
                and not subdir.is_symlink()
                and not _is_path_junction(subdir)
            ):
                continue
            try:
                resolved_subdir = assert_within_root(subdir, space_root)
            except MemDockError as exc:
                _warn_stderr(
                    f"Skipping unreadable directory '{dir_name}' in space '{bound_space}': {exc.message}"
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
                    _warn_stderr(
                        f"Skipping unreadable directory in space '{bound_space}': {exc}"
                    )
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
                        if (
                            not name.lower().endswith(".md")
                            or name.lower() in _IGNORED_INDEX_FILENAMES
                        ):
                            try:
                                assert_within_root(entry_path, space_root)
                            except MemDockError as exc:
                                _warn_stderr(
                                    f"Skipping unsafe symlink '{name}' in space '{bound_space}': {exc.message}"
                                )
                            continue
                        file_path = entry_path
                        mtime_ns, size, ino, must_reload = -1, -1, -1, True
                    else:
                        if (
                            not name.lower().endswith(".md")
                            or name.lower() in _IGNORED_INDEX_FILENAMES
                        ):
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        file_path = Path(entry.path)
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            mtime_ns, size, ino, must_reload = -1, -1, -1, True
                        else:
                            identity = st.st_ino if st.st_ino != 0 else st.st_ctime_ns
                            mtime_ns, size, ino, must_reload = (
                                st.st_mtime_ns,
                                st.st_size,
                                identity,
                                False,
                            )

                    key = os.path.normcase(str(file_path))
                    cached = None if must_reload else prev_cache.get(key)
                    if (
                        cached is not None
                        and cached[0] == mtime_ns
                        and cached[1] == size
                        and cached[2] == ino
                    ):
                        card = cached[3]
                    else:
                        try:
                            card = load_card(bound_space, space_root, file_path)
                        except MemDockError as exc:
                            _warn_stderr(
                                f"Skipping unreadable card '{name}' in space '{bound_space}': {exc.message}"
                            )
                            continue
                        except OSError as exc:
                            _warn_stderr(
                                f"Skipping unreadable card '{name}' in space '{bound_space}': {exc}"
                            )
                            continue

                    if not must_reload and mtime_ns >= 0:
                        next_cache[key] = (mtime_ns, size, ino, card)
                    loaded_cards.append(card)

        loaded_cards.sort(key=lambda c: c.rel_path)
        self._cache[bound_space] = next_cache

        unique_cards: list[Card] = []
        seen_ids: set[str] = set()
        for card in loaded_cards:
            if card.id:
                if card.id in seen_ids:
                    _warn_stderr(
                        f"Skipping duplicate card id '{card.id}' in space '{bound_space}' ({card.rel_path})."
                    )
                    continue
                seen_ids.add(card.id)
            unique_cards.append(card)
        return unique_cards

    def resolve_tolerant(self, bound_space: str, card_id: str) -> Card | None:
        """Resolve a card directly from disk in bound_space, skipping corrupt sibling files."""
        if not isinstance(card_id, str) or not card_id.strip():
            return None
        self.invalidate(bound_space)
        for card in self.scan_space_cards_tolerant(bound_space):
            if card.id == card_id:
                return card
        return None

    def _scan_unique_cards_fresh(self, bound_space: str) -> list[Card]:
        if self._config is not None:
            space_root = self._config.resolve_space_root(bound_space)
            cards = scan_space_cards(
                self.memory_home, bound_space, space_root=space_root
            )
        else:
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

        prefix_filters, tokens, normalized_query = _parse_query_filters(query)
        if prefix_filters:
            eligible = [
                card for card in eligible if _matches_prefix_filters(card, prefix_filters)
            ]

        if not tokens:
            if prefix_filters:
                filtered = (
                    [card for card in eligible if card.layer == layer]
                    if layer is not None
                    else list(eligible)
                )
            else:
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
