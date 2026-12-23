"""Top-level user profile store and cross-space curation session logic (Stage 3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import re
import secrets
from typing import Any

from memdock.cards import Card, scan_space_cards
from memdock.config import HubConfig, canonical_key
from memdock.errors import ErrorCode, MemDockError
from memdock.secret_scan import format_findings, scan_card_text
from memdock.frontmatter import compute_version, parse_document, render_new_card
from memdock.index import (
    IndexBackend,
    IndexEntry,
    IndexPage,
    normalize_text,
    parse_cursor,
    status_summary,
    truncate_lead,
)
from memdock.security import SourceTokenRegistry, assert_within_root
from memdock.writer import FileLock, assert_not_frozen, atomic_write_with_backup

PROFILE_ID = "user_profile"
PROFILE_TITLE = "用户通用偏好画像"

_INTERNAL_START = "<!-- MEMDOCK_PROFILE_INTERNAL"
_INTERNAL_END = "-->"
_INTERNAL_BLOCK_RE = re.compile(
    r"<!-- MEMDOCK_PROFILE_INTERNAL\r?\n(.*?)\r?\n-->",
    re.DOTALL,
)
_UTF8_BOM = b"\xef\xbb\xbf"
_SCHEMA_VERSION = 1
_SNIPPET_MAX_LEN = 160
_MAX_LIMIT = 10
_VALID_CURATION_LAYERS: frozenset[str] = frozenset({"profile", "L0", "L1", "L2"})
_VALID_WRITE_ACTIONS: frozenset[str] = frozenset({"create", "update"})
_ALLOWED_CHANGES_KEYS: frozenset[str] = frozenset(
    {"add_items", "update_items", "remove_item_ids"}
)
_ADD_ITEM_KEYS: frozenset[str] = frozenset({"text", "sources"})
_UPDATE_ITEM_KEYS: frozenset[str] = frozenset({"item_id", "text", "sources"})
_SOURCE_REF_KEYS: frozenset[str] = frozenset({"source_token", "source_version"})
_NOT_FOUND_MESSAGE = "Resource not found."


@dataclass(frozen=True)
class ProfileSource:
    """Verified citation pointing to a specific card version inside a space."""

    space_id: str
    card_id: str
    card_version: str


@dataclass(frozen=True)
class ProfileItem:
    """Single preference statement in the top-level user profile."""

    item_id: str
    text: str
    confirmed: bool
    sources: tuple[ProfileSource, ...]


def _require_non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"{name} must be a non-empty string.",
        )
    return value.strip()


def _parse_profile_sources(raw_sources: Any) -> tuple[ProfileSource, ...]:
    if not isinstance(raw_sources, list):
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "User profile item sources must be a list.",
        )
    sources: list[ProfileSource] = []
    for entry in raw_sources:
        if not isinstance(entry, dict):
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "User profile source entry must be a mapping.",
            )
        space_id = entry.get("space_id")
        card_id = entry.get("card_id")
        card_version = entry.get("card_version")
        if (
            not isinstance(space_id, str)
            or not space_id.strip()
            or not isinstance(card_id, str)
            or not card_id.strip()
            or not isinstance(card_version, str)
            or not card_version.strip()
        ):
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "User profile source entry is missing required string fields.",
            )
        sources.append(
            ProfileSource(
                space_id=space_id,
                card_id=card_id,
                card_version=card_version,
            )
        )
    return tuple(sources)


def _parse_profile_bytes(
    raw_bytes: bytes,
) -> tuple[str, str | None, str, list[ProfileItem]]:
    """Decode and strictly validate `user/profile.md` bytes."""
    if raw_bytes.startswith(_UTF8_BOM):
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "User profile must be UTF-8 without BOM.",
        )
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "User profile is not valid UTF-8.",
        ) from exc

    parsed = parse_document(text)
    fm = parsed.frontmatter
    raw_title = fm.get("title")
    title = raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else PROFILE_TITLE
    raw_updated = fm.get("updated")
    updated = (
        raw_updated.strip()
        if isinstance(raw_updated, str) and raw_updated.strip()
        else None
    )

    matches = _INTERNAL_BLOCK_RE.findall(parsed.body)
    if len(matches) != 1:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "User profile internal metadata block is missing or ambiguous.",
        )

    try:
        payload = json.loads(matches[0])
    except json.JSONDecodeError as exc:
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "User profile internal metadata is not valid JSON.",
        ) from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "User profile internal metadata has an invalid schema.",
        )

    items: list[ProfileItem] = []
    seen_ids: set[str] = set()
    for raw_item in payload["items"]:
        if not isinstance(raw_item, dict):
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "User profile item must be a mapping.",
            )
        item_id = raw_item.get("item_id")
        item_text = raw_item.get("text")
        confirmed = raw_item.get("confirmed")
        if (
            not isinstance(item_id, str)
            or not item_id.strip()
            or not isinstance(item_text, str)
            or not item_text.strip()
            or not isinstance(confirmed, bool)
        ):
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "User profile item is missing valid required fields.",
            )
        if item_id in seen_ids:
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                f"Duplicate profile item_id '{item_id}' detected.",
            )
        seen_ids.add(item_id)
        sources = _parse_profile_sources(raw_item.get("sources"))
        items.append(
            ProfileItem(
                item_id=item_id,
                text=item_text,
                confirmed=confirmed,
                sources=sources,
            )
        )

    return (compute_version(raw_bytes), updated, title, items)


def _flatten_item_text(text: str) -> str:
    return " ".join(text.splitlines()).strip()


def _render_profile_bytes(
    items: list[ProfileItem],
    *,
    updated: str,
    title: str = PROFILE_TITLE,
) -> bytes:
    """Serialize profile items to human-readable Markdown + embedded JSON block."""
    payload = {
        "version": _SCHEMA_VERSION,
        "items": [
            {
                "item_id": item.item_id,
                "text": item.text,
                "confirmed": item.confirmed,
                "sources": [
                    {
                        "space_id": src.space_id,
                        "card_id": src.card_id,
                        "card_version": src.card_version,
                    }
                    for src in item.sources
                ],
            }
            for item in items
        ],
    }
    json_block = json.dumps(payload, ensure_ascii=False, indent=2).replace(
        "-->", r"--\u003e"
    )

    body_lines: list[str] = [f"# {title}", ""]
    confirmed_items = [item for item in items if item.confirmed]
    for item in confirmed_items:
        body_lines.append(f"- {_flatten_item_text(item.text)}")
    if confirmed_items:
        body_lines.append("")
    body_lines.extend([_INTERNAL_START, json_block, _INTERNAL_END])

    frontmatter: dict[str, Any] = {
        "id": PROFILE_ID,
        "layer": "profile",
        "title": title,
        "updated": updated,
    }
    return render_new_card(frontmatter, "\n".join(body_lines)).encode("utf-8")


def _format_bullets(items: list[ProfileItem]) -> str:
    return "\n".join(f"- {_flatten_item_text(item.text)}" for item in items)


def _scan_unique_space_cards(
    memory_home: Path, space_id: str, *, space_root: Path | None = None
) -> list[Card]:
    default_root = memory_home / "spaces" / space_id
    if space_root is None or canonical_key(space_root) == canonical_key(default_root):
        cards = scan_space_cards(memory_home, space_id)
    else:
        cards = scan_space_cards(memory_home, space_id, space_root=space_root)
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


def _candidate_score(
    card: Card,
    normalized_query: str,
    tokens: list[str],
) -> int | None:
    """Match tokens strictly against title, tags, and profile_hint (never body)."""
    title_norm = normalize_text(card.title)
    tags_norm = normalize_text(" ".join(card.tags))
    hint_norm = normalize_text(card.profile_hint or "")
    combined = " ".join(part for part in (title_norm, tags_norm, hint_norm) if part)

    if not all(tok in combined for tok in tokens):
        return None

    score = 0
    if any(tok in title_norm for tok in tokens):
        score += 300
    if any(tok in hint_norm for tok in tokens):
        score += 200
    if any(tok in tags_norm for tok in tokens):
        score += 100
    if normalized_query in title_norm:
        score += 100
    if normalized_query in hint_norm:
        score += 60
    return score


class ProfileStore:
    """Read-only verified top-level profile reader and gated curation store."""

    def __init__(
        self,
        config: HubConfig,
        index: IndexBackend,
        tokens: SourceTokenRegistry,
        *,
        host_approval_verified: bool = False,
        lock_timeout_seconds: float = 5.0,
    ) -> None:
        self.config = config
        self.index = index
        self.tokens = tokens
        self.host_approval_verified = host_approval_verified
        self.lock_timeout_seconds = lock_timeout_seconds

    def profile_path(self) -> Path:
        """Return validated `<memory_home>/user/profile.md` path."""
        return assert_within_root(
            self.config.memory_home / "user" / "profile.md",
            self.config.memory_home,
        )

    def _validate_allowed_spaces(self, allowed_spaces: list[str]) -> list[str]:
        if not isinstance(allowed_spaces, list) or not allowed_spaces:
            raise MemDockError(
                ErrorCode.SPACE_UNBOUND,
                "At least one bound space is required for profile curation.",
            )
        validated: list[str] = []
        for space_id in allowed_spaces:
            if not isinstance(space_id, str) or not space_id.strip():
                raise MemDockError(
                    ErrorCode.SPACE_UNBOUND,
                    "Space ID must be a non-empty string.",
                )
            self.config.get_space_binding(space_id)
            if space_id not in validated:
                validated.append(space_id)
        return validated

    def _load_profile_doc(self) -> tuple[bytes, str, str | None, str, list[ProfileItem]]:
        path = self.profile_path()
        if not path.is_file():
            raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)
        try:
            raw_bytes = path.read_bytes()
        except OSError as exc:
            raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE) from exc
        version, updated, title, items = _parse_profile_bytes(raw_bytes)
        return (raw_bytes, version, updated, title, items)

    def _snapshot_referenced_spaces(
        self,
        items: list[ProfileItem],
    ) -> dict[str, dict[str, Card] | None]:
        """Scan each referenced space at most once directly from disk for one request."""
        space_ids = {
            src.space_id
            for item in items
            if item.confirmed is True and item.sources
            for src in item.sources
        }
        snapshot: dict[str, dict[str, Card] | None] = {}
        for space_id in space_ids:
            try:
                space_root = self.config.resolve_space_root(space_id)
                cards = _scan_unique_space_cards(
                    self.config.memory_home, space_id, space_root=space_root
                )
            except MemDockError:
                snapshot[space_id] = None
            else:
                snapshot[space_id] = {
                    card.id: card for card in cards if card.id is not None
                }
        return snapshot

    @staticmethod
    def _is_source_valid_in_snapshot(
        src: ProfileSource,
        snapshot: dict[str, dict[str, Card] | None],
    ) -> bool:
        space_cards = snapshot.get(src.space_id)
        if space_cards is None:
            return False
        card = space_cards.get(src.card_id)
        return (
            card is not None
            and card.is_active
            and bool(card.profile_hint)
            and card.version == src.card_version
        )

    def _is_item_live_in_snapshot(
        self,
        item: ProfileItem,
        snapshot: dict[str, dict[str, Card] | None],
    ) -> bool:
        return (
            item.confirmed is True
            and len(item.sources) >= 1
            and all(
                self._is_source_valid_in_snapshot(src, snapshot) for src in item.sources
            )
        )

    def _build_profile_entry(
        self,
        *,
        include_empty: bool,
    ) -> IndexEntry | None:
        path = self.profile_path()
        if not path.is_file():
            return None
        _raw_bytes, version, updated, title, items = self._load_profile_doc()
        snapshot = self._snapshot_referenced_spaces(items)
        live_items = [
            item for item in items if self._is_item_live_in_snapshot(item, snapshot)
        ]
        if not live_items:
            if not include_empty:
                return None
            return IndexEntry(
                id=PROFILE_ID,
                layer="profile",
                title=title,
                status_summary="pending_review",
                business_fact_as_of=None,
                updated=updated,
                version=version,
                snippet="暂无生效偏好条目",
            )
        snippet = truncate_lead(
            "；".join(_flatten_item_text(item.text) for item in live_items),
            _SNIPPET_MAX_LEN,
        )
        return IndexEntry(
            id=PROFILE_ID,
            layer="profile",
            title=title,
            status_summary="approved",
            business_fact_as_of=None,
            updated=updated,
            version=version,
            snippet=snippet,
        )

    def get_profile_index_entry(self) -> IndexEntry | None:
        """Return an approved profile IndexEntry iff >= 1 live-verified item exists."""
        return self._build_profile_entry(include_empty=False)

    def read_profile_for_normal_session(self) -> dict[str, Any]:
        """Pure read-only profile payload with zero source/space/path leakage."""
        _raw_bytes, version, updated, title, items = self._load_profile_doc()
        snapshot = self._snapshot_referenced_spaces(items)
        live_items = [
            item for item in items if self._is_item_live_in_snapshot(item, snapshot)
        ]
        return {
            "id": PROFILE_ID,
            "layer": "profile",
            "title": title,
            "is_current": True,
            "business_fact_as_of": None,
            "updated": updated,
            "version": version,
            "items": [
                {"item_id": item.item_id, "text": item.text} for item in live_items
            ],
            "content": _format_bullets(live_items),
        }

    def list_curation_entries(
        self,
        allowed_spaces: list[str],
        query: str | None = None,
        layer: str | None = None,
        limit: int = 5,
        cursor: str | None = None,
    ) -> IndexPage:
        """List opaque profile_hint candidates strictly from allowed_spaces."""
        validated_spaces = self._validate_allowed_spaces(allowed_spaces)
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
        if layer is not None and (
            not isinstance(layer, str) or layer not in _VALID_CURATION_LAYERS
        ):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "layer must be one of profile, L0, L1, or L2.",
            )
        offset = parse_cursor(cursor)

        if layer == "profile":
            profile_entry = self._build_profile_entry(include_empty=True)
            entries = [profile_entry] if profile_entry is not None else []
            return self._paginate(entries, offset, limit)

        normalized_query = normalize_text(query) if query is not None else ""
        tokens = normalized_query.split() if normalized_query else []

        candidates: list[tuple[int, Card]] = []
        for space_id in validated_spaces:
            space_root = self.config.resolve_space_root(space_id)
            cards = _scan_unique_space_cards(
                self.config.memory_home, space_id, space_root=space_root
            )
            for card in cards:
                if not card.is_active or card.id is None or not card.profile_hint:
                    continue
                if layer is not None and card.layer != layer:
                    continue
                if tokens:
                    score = _candidate_score(card, normalized_query, tokens)
                    if score is None:
                        continue
                else:
                    score = 0
                candidates.append((score, card))

        candidates.sort(key=lambda item: (item[1].title, item[1].space_id, item[1].id or ""))
        candidates.sort(
            key=lambda item: (item[0], item[1].updated or ""),
            reverse=True,
        )

        entries: list[IndexEntry] = []
        if layer is None and not tokens:
            profile_entry = self._build_profile_entry(include_empty=True)
            if profile_entry is not None:
                entries.append(profile_entry)

        for _score, card in candidates:
            assert card.id is not None
            assert card.profile_hint is not None
            tok = self.tokens.issue(card.space_id, card.id, card.version)
            snippet = truncate_lead(
                " ".join(card.profile_hint.split()),
                _SNIPPET_MAX_LEN,
            )
            entries.append(
                IndexEntry(
                    id=tok,
                    layer=card.layer,
                    title=card.title,
                    status_summary=status_summary(card),
                    business_fact_as_of=card.business_fact_as_of,
                    updated=card.updated,
                    version=card.version,
                    snippet=snippet,
                )
            )
        return self._paginate(entries, offset, limit)

    @staticmethod
    def _paginate(entries: list[IndexEntry], offset: int, limit: int) -> IndexPage:
        total = len(entries)
        page_slice = entries[offset : offset + limit]
        next_cursor = f"offset:{offset + limit}" if offset + limit < total else None
        return IndexPage(items=page_slice, next_cursor=next_cursor)

    def read_curation_candidate(
        self,
        allowed_spaces: list[str],
        candidate_id: str,
    ) -> dict[str, Any]:
        """Resolve an opaque candidate token without ever exposing body or file path."""
        allowed_set = set(self._validate_allowed_spaces(allowed_spaces))
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)
        try:
            space_id, card_id, _expected_version = self.tokens.resolve(candidate_id)
        except MemDockError:
            raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE) from None
        if space_id not in allowed_set:
            raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)

        card = self.index.resolve(space_id, card_id)
        if card is None or not card.is_active or not card.profile_hint:
            raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)

        source_token = self.tokens.issue(space_id, card_id, card.version)
        return {
            "id": source_token,
            "layer": "profile_candidate",
            "title": card.title,
            "tags": list(card.tags),
            "profile_hint": card.profile_hint,
            "source_token": source_token,
            "source_version": card.version,
            "business_fact_as_of": card.business_fact_as_of,
            "updated": card.updated,
        }

    def read_profile_for_curation(
        self,
        allowed_spaces: list[str],
    ) -> dict[str, Any]:
        """Pure read-only curation view marking live status and editability per item."""
        allowed_set = set(self._validate_allowed_spaces(allowed_spaces))
        _raw_bytes, version, updated, title, items = self._load_profile_doc()
        snapshot = self._snapshot_referenced_spaces(items)

        rendered_items: list[dict[str, Any]] = []
        for item in items:
            is_live = self._is_item_live_in_snapshot(item, snapshot)
            editable = bool(item.sources) and all(
                src.space_id in allowed_set for src in item.sources
            )
            item_payload: dict[str, Any] = {
                "item_id": item.item_id,
                "text": item.text,
                "status": "active" if is_live else "pending_review",
                "editable": editable,
            }
            if editable:
                item_payload["sources"] = [
                    {
                        "source_token": self.tokens.issue(
                            src.space_id, src.card_id, src.card_version
                        ),
                        "source_version": src.card_version,
                    }
                    for src in item.sources
                ]
            else:
                item_payload["sources"] = []
            rendered_items.append(item_payload)

        return {
            "id": PROFILE_ID,
            "layer": "profile",
            "title": title,
            "updated": updated,
            "version": version,
            "items": rendered_items,
        }

    def _resolve_verified_sources(
        self,
        raw_sources: Any,
        allowed_set: set[str],
    ) -> tuple[ProfileSource, ...]:
        if not isinstance(raw_sources, list) or not raw_sources:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "Each profile item must cite at least one valid source.",
            )
        verified: list[ProfileSource] = []
        for entry in raw_sources:
            if not isinstance(entry, dict) or set(entry.keys()) != _SOURCE_REF_KEYS:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Each source entry must contain exactly source_token and source_version.",
                )
            source_token = _require_non_empty_str(entry["source_token"], "source_token")
            source_version = _require_non_empty_str(
                entry["source_version"], "source_version"
            )
            space_id, card_id, tok_version = self.tokens.resolve(source_token)
            if space_id not in allowed_set:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Source space is not authorized for this curation session.",
                )
            if tok_version != source_version:
                raise MemDockError(
                    ErrorCode.VERSION_CONFLICT,
                    "Source version does not match issued source token.",
                )
            card = self.index.resolve(space_id, card_id)
            if card is None or not card.is_active or not card.profile_hint:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Source card is missing, inactive, or lacks profile_hint.",
                )
            if card.version != source_version:
                raise MemDockError(
                    ErrorCode.VERSION_CONFLICT,
                    "Source card version conflict; re-read the candidate before citing.",
                )
            verified.append(
                ProfileSource(
                    space_id=space_id,
                    card_id=card_id,
                    card_version=card.version,
                )
            )
        return tuple(dict.fromkeys(verified))

    def _validate_item_entry(
        self,
        entry: Any,
        *,
        allowed_keys: frozenset[str],
        allowed_set: set[str],
    ) -> tuple[str, tuple[ProfileSource, ...]]:
        if not isinstance(entry, dict) or set(entry.keys()) != allowed_keys:
            expected = ", ".join(sorted(allowed_keys))
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Profile item entry must contain keys: {expected}.",
            )
        text = _require_non_empty_str(entry["text"], "text")
        sources = self._resolve_verified_sources(entry["sources"], allowed_set)
        return (text, sources)

    @staticmethod
    def _validate_changes_dict(changes: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(changes, dict):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "changes must be a mapping.",
            )
        invalid_keys = set(changes.keys()) - _ALLOWED_CHANGES_KEYS
        if invalid_keys:
            bad = ", ".join(sorted(str(k) for k in invalid_keys))
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Unsupported keys in profile changes: {bad}.",
            )
        for key in _ALLOWED_CHANGES_KEYS:
            if key in changes and not isinstance(changes[key], list):
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"changes.{key} must be a list.",
                )
        return changes

    @staticmethod
    def _generate_unique_item_id(existing_ids: set[str]) -> str:
        candidate = f"pref_{secrets.token_hex(4)}"
        while candidate in existing_ids:
            candidate = f"pref_{secrets.token_hex(4)}"
        existing_ids.add(candidate)
        return candidate

    @staticmethod
    def _verify_written_profile(
        target_path: Path,
        expected_items: list[ProfileItem],
    ) -> None:
        try:
            written_bytes = target_path.read_bytes()
        except OSError as exc:
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "Written user profile could not be read back for verification.",
            ) from exc
        _version, _updated, _title, parsed_items = _parse_profile_bytes(written_bytes)
        if parsed_items != expected_items:
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "User profile round-trip verification failed.",
            )

    def write_profile(
        self,
        allowed_spaces: list[str],
        action: str,
        *,
        base_version: str | None = None,
        changes: dict[str, Any] | None = None,
        summary: str = "",
        evidence: str = "",
    ) -> dict[str, Any]:
        """Create or update `user/profile.md` under dual-gate, lock, and atomic backup."""
        allowed_set = set(self._validate_allowed_spaces(allowed_spaces))
        if action not in _VALID_WRITE_ACTIONS:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "action must be one of create or update.",
            )
        _require_non_empty_str(summary, "summary")
        _require_non_empty_str(evidence, "evidence")

        if not self.config.is_profile_writable():
            raise MemDockError(
                ErrorCode.READ_ONLY,
                "Writes are disabled for the user profile.",
            )
        if self.host_approval_verified is not True:
            raise MemDockError(
                ErrorCode.APPROVAL_UNVERIFIED,
                "Host write approval has not been verified.",
            )
        assert_not_frozen(self.config.memory_home)

        lock_path = (
            self.config.memory_home / "private" / "locks" / "user_profile.lock"
        )
        with FileLock(lock_path, timeout_seconds=self.lock_timeout_seconds):
            assert_not_frozen(self.config.memory_home)
            validated_changes = self._validate_changes_dict(changes)
            add_entries: list[Any] = validated_changes.get("add_items", [])
            update_entries: list[Any] = validated_changes.get("update_items", [])
            remove_entries: list[Any] = validated_changes.get("remove_item_ids", [])

            target_path = self.profile_path()
            if action == "create":
                if base_version is not None:
                    raise MemDockError(
                        ErrorCode.INVALID_ARGUMENT,
                        "create must not specify base_version.",
                    )
                if target_path.exists():
                    raise MemDockError(
                        ErrorCode.VERSION_CONFLICT,
                        "User profile already exists; use update with base_version.",
                    )
                if update_entries or remove_entries:
                    raise MemDockError(
                        ErrorCode.INVALID_ARGUMENT,
                        "create only accepts add_items.",
                    )
                if not add_entries:
                    raise MemDockError(
                        ErrorCode.INVALID_ARGUMENT,
                        "create requires non-empty add_items.",
                    )
                orig_version: str | None = None
                orig_title = PROFILE_TITLE
                existing_items: list[ProfileItem] = []
            else:
                if not target_path.is_file():
                    raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)
                expected_version = _require_non_empty_str(base_version, "base_version")
                _raw_bytes, orig_version, _orig_updated, orig_title, existing_items = (
                    self._load_profile_doc()
                )
                if orig_version != expected_version:
                    raise MemDockError(
                        ErrorCode.VERSION_CONFLICT,
                        "Profile version conflict; re-read the profile before updating.",
                    )

            items_list = list(existing_items)
            index_by_id = {item.item_id: idx for idx, item in enumerate(items_list)}
            existing_ids = set(index_by_id.keys())

            remove_ids: set[str] = set()
            for raw_id in remove_entries:
                item_id = _require_non_empty_str(raw_id, "remove_item_ids[]")
                if item_id in remove_ids:
                    raise MemDockError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"Duplicate item_id '{item_id}' in remove_item_ids.",
                    )
                if item_id not in index_by_id:
                    raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)
                target_item = items_list[index_by_id[item_id]]
                if any(src.space_id not in allowed_set for src in target_item.sources):
                    raise MemDockError(
                        ErrorCode.INVALID_ARGUMENT,
                        "Cannot remove profile item referencing unauthorized spaces.",
                    )
                remove_ids.add(item_id)

            updated_ids: set[str] = set()
            for entry in update_entries:
                if not isinstance(entry, dict) or set(entry.keys()) != _UPDATE_ITEM_KEYS:
                    expected = ", ".join(sorted(_UPDATE_ITEM_KEYS))
                    raise MemDockError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"update_items entry must contain keys: {expected}.",
                    )
                item_id = _require_non_empty_str(entry["item_id"], "item_id")
                if item_id in updated_ids:
                    raise MemDockError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"Duplicate item_id '{item_id}' in update_items.",
                    )
                if item_id in remove_ids:
                    raise MemDockError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"Cannot both update and remove item_id '{item_id}'.",
                    )
                if item_id not in index_by_id:
                    raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)
                idx = index_by_id[item_id]
                target_item = items_list[idx]
                if any(src.space_id not in allowed_set for src in target_item.sources):
                    raise MemDockError(
                        ErrorCode.INVALID_ARGUMENT,
                        "Cannot modify profile item referencing unauthorized spaces.",
                    )
                text = _require_non_empty_str(entry["text"], "text")
                sources = self._resolve_verified_sources(entry["sources"], allowed_set)
                items_list[idx] = ProfileItem(
                    item_id=item_id,
                    text=text,
                    confirmed=True,
                    sources=sources,
                )
                updated_ids.add(item_id)

            for entry in add_entries:
                text, sources = self._validate_item_entry(
                    entry,
                    allowed_keys=_ADD_ITEM_KEYS,
                    allowed_set=allowed_set,
                )
                new_item_id = self._generate_unique_item_id(existing_ids)
                items_list.append(
                    ProfileItem(
                        item_id=new_item_id,
                        text=text,
                        confirmed=True,
                        sources=sources,
                    )
                )

            final_items = [
                item for item in items_list if item.item_id not in remove_ids
            ]

            if action == "update" and final_items == existing_items:
                assert orig_version is not None
                return {
                    "status": "unchanged",
                    "id": PROFILE_ID,
                    "layer": "profile",
                    "version": orig_version,
                }

            new_bytes = _render_profile_bytes(
                final_items,
                updated=date.today().isoformat(),
                title=orig_title,
            )
            secret_findings = scan_card_text(new_bytes.decode("utf-8", errors="replace"))
            if secret_findings:
                raise MemDockError(
                    ErrorCode.SECRET_DETECTED,
                    "Potential credential detected in profile; write rejected. "
                    f"Findings: {format_findings(secret_findings)}. "
                    "Remove the credential or reference it by environment variable name instead.",
                )
            atomic_write_with_backup(
                self.config.memory_home,
                target_path,
                new_bytes,
                backup_id=PROFILE_ID,
                post_verify=lambda p: self._verify_written_profile(p, final_items),
            )
            return {
                "status": "created" if action == "create" else "updated",
                "id": PROFILE_ID,
                "layer": "profile",
                "version": compute_version(new_bytes),
                "item_count": len(final_items),
            }
