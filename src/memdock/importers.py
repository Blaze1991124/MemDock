"""Shared incremental source-fingerprint import engine and people auto-linking."""

from __future__ import annotations

from collections import defaultdict
from contextlib import nullcontext, suppress
import csv
from dataclasses import dataclass, field
from datetime import date
import hashlib
import io
import json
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
from memdock.frontmatter import parse_document, render_new_card, update_frontmatter_lines
from memdock.index import normalize_text
from memdock.people import (
    VALID_PERSON_STATUSES,
    PeopleStore,
    PersonCard,
    load_person_card,
)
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
_UTF8_BOM = b"\xef\xbb\xbf"
_NOTION_ID_SUFFIX_RE = re.compile(r"(?:[\s_-]+)[0-9a-fA-F]{32}$")
_NOTION_LINK_ID_SUFFIX_RE = re.compile(r"(?:%20|[\s_-])+[0-9a-fA-F]{32}$")
_MD_LINK_RE = re.compile(
    r"(!?\[[^\]\r\n]*\]\()(<[^>\r\n]+>|[^\s()\r\n]+(?:\([^\s()\r\n]*\)[^\s()\r\n]*)*)((?:[ \t]+(?:\"[^\r\n\"]*\"|'[^\r\n']*'))?\))"
)
_URL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_H1_HEADING_RE = re.compile(r"^([ \t]*#[ \t]+)(.+?)([ \t]*#*[ \t]*)$")
_ATX_H1_RE = re.compile(r"^#[ \t]+(.+?)[ \t]*#*[ \t]*$")
_ATX_H2_RE = re.compile(r"^##[ \t]+(.+?)[ \t]*#*[ \t]*$")
_ATX_ANY_HEADING_RE = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$")
_ISO_DATE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)
_JSON_CONTAINER_KEYS: tuple[str, ...] = ("items", "memories", "records", "entries")
_JSON_CONTENT_KEYS: tuple[str, ...] = ("content", "text", "memory", "body", "note")
_JSON_TITLE_KEYS: tuple[str, ...] = ("title", "summary", "name")
_JSON_ALLOWED_SUFFIXES: frozenset[str] = frozenset({".json", ".jsonl"})
_PEOPLE_FORMATS: frozenset[str] = frozenset({"people-markdown", "people-csv"})
_PEOPLE_ALIAS_SPLIT_RE = re.compile(r"[,，、;/；|｜]+")
_PEOPLE_ROUTING_TABLE_RE = re.compile(r"\|[ \t]*:?-{3,}:?[ \t]*\|")
_PEOPLE_EMBEDDED_DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_PEOPLE_BULLET_KV_RE = re.compile(
    r"^[ \t]*(?:[-*+][ \t]+)?([^:\r\n：]{1,60}?)[ \t]*[:：](?:\*\*|__)?[ \t]*(.+?)[ \t]*$"
)
_PEOPLE_PLACEHOLDERS: frozenset[str] = frozenset(
    {
        "",
        "-",
        "—",
        "–",
        "--",
        "---",
        "tbd",
        "n/a",
        "na",
        "none",
        "null",
        "unknown",
        "无",
        "暂无",
        "未知",
        "待确认",
        "待核验",
        "待补充",
        "待定",
        "待填",
        "待填写",
    }
)
_PEOPLE_STATUS_MAP: dict[str, str] = {
    "已确认": "verified",
    "已核实": "verified",
    "已核验": "verified",
    "停用": "inactive",
    "归档": "inactive",
    "已停用": "inactive",
    "已归档": "inactive",
    "未确认": "unverified",
    "待确认": "unverified",
    "未核验": "unverified",
    "待核验": "unverified",
}
_PEOPLE_MD_KEY_MAP: dict[str, str] = {
    "org": "org",
    "organization": "org",
    "company": "org",
    "组织": "org",
    "所属组织": "org",
    "公司": "org",
    "单位": "org",
    "机构": "org",
    "所属机构": "org",
    "所属单位": "org",
    "所属公司": "org",
    "部门/组织": "org",
    "组织/公司": "org",
    "role": "role",
    "position": "role",
    "职务": "role",
    "角色": "role",
    "职位": "role",
    "头衔": "role",
    "职务/项目角色": "role",
    "职务/角色": "role",
    "职位/角色": "role",
    "项目角色": "role",
    "岗位": "role",
    "aliases": "aliases",
    "alias": "aliases",
    "别名": "aliases",
    "称呼": "aliases",
    "称呼/别名": "aliases",
    "别名/称呼": "aliases",
    "昵称": "aliases",
    "花名": "aliases",
    "常用称呼": "aliases",
    "disambiguation": "disambiguation",
    "消歧": "disambiguation",
    "同名区分": "disambiguation",
    "区分线索": "disambiguation",
    "身份消歧": "disambiguation",
    "消歧说明": "disambiguation",
    "relationship": "relationship",
    "relation": "relationship",
    "关系": "relationship",
    "关系类型": "relationship",
    "协作关系": "relationship",
    "与我关系": "relationship",
    "tags": "tags",
    "tag": "tags",
    "标签": "tags",
    "status": "status",
    "状态": "status",
    "核验状态": "status",
    "身份状态": "status",
    "identity_verified_as_of": "identity_verified_as_of",
    "verified_at": "identity_verified_as_of",
    "核验日期": "identity_verified_as_of",
    "确认日期": "identity_verified_as_of",
    "身份依据与确认日期": "identity_verified_as_of",
    "身份确认日期": "identity_verified_as_of",
    "身份核验日期": "identity_verified_as_of",
    "last_contact_at": "last_contact_at",
    "最近联系": "last_contact_at",
    "最后联系": "last_contact_at",
    "最近联系日期": "last_contact_at",
    "最后联系日期": "last_contact_at",
    "visibility": "visibility",
    "可见性": "visibility",
}
_PEOPLE_CSV_COL_MAP: dict[str, str] = {
    "name": "name",
    "姓名": "name",
    "名字": "name",
    "联系人": "name",
    "full_name": "name",
    "full name": "name",
    "aliases": "aliases",
    "alias": "aliases",
    "别名": "aliases",
    "称呼": "aliases",
    "昵称": "aliases",
    "花名": "aliases",
    "disambiguation": "disambiguation",
    "消歧": "disambiguation",
    "同名区分": "disambiguation",
    "区分线索": "disambiguation",
    "org": "org",
    "organization": "org",
    "company": "org",
    "组织": "org",
    "所属组织": "org",
    "公司": "org",
    "单位": "org",
    "机构": "org",
    "role": "role",
    "title": "role",
    "position": "role",
    "职务": "role",
    "角色": "role",
    "职位": "role",
    "头衔": "role",
    "relationship": "relationship",
    "relation": "relationship",
    "关系": "relationship",
    "关系类型": "relationship",
    "tags": "tags",
    "tag": "tags",
    "标签": "tags",
    "status": "status",
    "状态": "status",
    "核验状态": "status",
    "identity_verified_as_of": "identity_verified_as_of",
    "verified_at": "identity_verified_as_of",
    "核验日期": "identity_verified_as_of",
    "确认日期": "identity_verified_as_of",
    "last_contact_at": "last_contact_at",
    "最近联系": "last_contact_at",
    "最后联系": "last_contact_at",
    "visibility": "visibility",
    "可见性": "visibility",
    "notes": "notes",
    "note": "notes",
    "bio": "notes",
    "备注": "notes",
    "说明": "notes",
    "背景": "notes",
}
_CSV_DECODE_CANDIDATES: tuple[str, ...] = ("utf-8-sig", "utf-8", "gb18030")

__all__ = [
    "ImportSourceItem",
    "build_people_lookup",
    "compute_source_hash",
    "import_business_items",
    "import_json_source",
    "import_memory_file",
    "import_notion_directory",
    "import_people_source",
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
    source_hash: str | None = None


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
            source_hash = (
                item.source_hash
                if item.source_hash is not None
                else compute_source_hash(raw_text)
            )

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


def _validate_target_and_space(target_layer: str, space_id: str) -> None:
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


def _is_inside_or_equal(candidate: Path, root: Path) -> bool:
    cand_norm = os.path.normcase(os.path.realpath(os.fspath(candidate)))
    root_norm = os.path.normcase(os.path.realpath(os.fspath(root)))
    try:
        return os.path.commonpath([cand_norm, root_norm]) == root_norm
    except ValueError:
        return False


def _assert_non_overlapping(resolved_source: Path, target_space_root: Path) -> None:
    resolved_target = Path(os.path.realpath(os.fspath(target_space_root)))
    if _is_inside_or_equal(resolved_target, resolved_source) or _is_inside_or_equal(
        resolved_source, resolved_target
    ):
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Source path and target space directory must not overlap.",
        )


def _validate_source_dir(source_dir: Path) -> Path:
    if source_dir.is_symlink() or not source_dir.is_dir():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Source directory does not exist or is not a directory.",
        )
    return Path(os.path.realpath(os.fspath(source_dir)))


def _validate_source_file(
    source_path: Path,
    *,
    allowed_suffixes: frozenset[str],
) -> Path:
    if source_path.is_symlink() or not source_path.is_file():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Source file does not exist or is not a regular file.",
        )
    if source_path.suffix.lower() not in allowed_suffixes:
        expected = ", ".join(sorted(allowed_suffixes))
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Unsupported source file extension {source_path.suffix!r}: expected {expected}.",
        )
    return Path(os.path.realpath(os.fspath(source_path)))


def _read_utf8_text(file_path: Path, label: str) -> str:
    raw_bytes = file_path.read_bytes()
    if raw_bytes.startswith(_UTF8_BOM):
        raw_bytes = raw_bytes[len(_UTF8_BOM) :]
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Source file is not valid UTF-8: {label}",
        ) from exc


def _collect_directory_files(
    resolved_source: Path,
    *,
    allowed_suffixes: frozenset[str],
) -> tuple[list[tuple[Path, str, Path]], int, int]:
    """Walk resolved_source read-only, skipping hidden entries, symlinks, and disallowed types."""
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
            if Path(filename).suffix.lower() not in allowed_suffixes:
                skipped_count += 1
                continue
            rel = file_path.relative_to(resolved_source)
            source_files.append((rel, rel.as_posix(), file_path))

    source_files.sort(key=lambda item: item[1])
    return source_files, skipped_count, skipped_hidden


def _strip_notion_suffix(text: str, *, link_mode: bool = False) -> str:
    pattern = _NOTION_LINK_ID_SUFFIX_RE if link_mode else _NOTION_ID_SUFFIX_RE
    stripped = pattern.sub("", text)
    if not link_mode:
        stripped = stripped.strip()
    return stripped if stripped else text


def _rewrite_notion_link_target(target: str) -> str:
    wrapped = target.startswith("<") and target.endswith(">") and len(target) >= 2
    inner = target[1:-1] if wrapped else target

    if "#" in inner:
        path_part, frag = inner.split("#", 1)
        frag_suffix = f"#{frag}"
    else:
        path_part, frag_suffix = inner, ""

    if (
        not path_part
        or _URL_SCHEME_RE.match(path_part)
        or path_part.startswith("//")
        or not path_part.lower().endswith(".md")
    ):
        return target

    parts = path_part.split("/")
    new_parts: list[str] = []
    for idx, seg in enumerate(parts):
        if idx < len(parts) - 1:
            if seg in ("", ".", ".."):
                new_parts.append(seg)
            else:
                new_parts.append(_strip_notion_suffix(seg, link_mode=True))
        else:
            stem = seg[:-3]
            ext = seg[-3:]
            new_parts.append(_strip_notion_suffix(stem, link_mode=True) + ext)

    rebuilt = "/".join(new_parts) + frag_suffix
    return f"<{rebuilt}>" if wrapped else rebuilt


def _clean_notion_body(body: str) -> str:
    out_lines: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    seen_first_content = False

    for raw_line in _split_lines_keep_endings(body):
        eol = ""
        if raw_line.endswith("\r\n"):
            eol = "\r\n"
            line_no_eol = raw_line[:-2]
        elif raw_line.endswith("\n") or raw_line.endswith("\r"):
            eol = raw_line[-1]
            line_no_eol = raw_line[:-1]
        else:
            line_no_eol = raw_line

        in_fence = fence_char is not None
        fence_char, fence_len, is_fence_line = _update_fence_state(
            line_no_eol, fence_char, fence_len
        )
        if in_fence or is_fence_line:
            out_lines.append(raw_line)
            continue

        cleaned_line = line_no_eol
        if not seen_first_content and cleaned_line.strip():
            seen_first_content = True
            h1_match = _H1_HEADING_RE.match(cleaned_line)
            if h1_match is not None:
                prefix, heading_text, trailing = (
                    h1_match.group(1),
                    h1_match.group(2),
                    h1_match.group(3),
                )
                stripped_heading = _strip_notion_suffix(heading_text)
                if stripped_heading != heading_text:
                    cleaned_line = f"{prefix}{stripped_heading}{trailing}"

        cleaned_line = _MD_LINK_RE.sub(
            lambda m: f"{m.group(1)}{_rewrite_notion_link_target(m.group(2))}{m.group(3)}",
            cleaned_line,
        )
        out_lines.append(cleaned_line + eol)

    return "".join(out_lines)


def import_notion_directory(
    *,
    source_dir: Path,
    target_space_root: Path,
    memory_home: Path,
    space_id: str,
    target_layer: str = "L1",
    dry_run: bool = False,
    allow_secrets: bool = False,
    link_people: bool = False,
    update_existing: bool = False,
) -> dict[str, Any]:
    """Import a Notion Markdown export directory, stripping 32-hex IDs from filenames, titles, and links."""
    _validate_target_and_space(target_layer, space_id)
    resolved_source = _validate_source_dir(source_dir)
    _assert_non_overlapping(resolved_source, target_space_root)

    source_files, skipped_count, skipped_hidden = _collect_directory_files(
        resolved_source,
        allowed_suffixes=frozenset({".md"}),
    )

    items: list[ImportSourceItem] = []
    for rel, rel_posix, src_path in source_files:
        raw_text = _read_utf8_text(src_path, rel_posix)
        orig_hash = compute_source_hash(raw_text)

        clean_dirs = [_strip_notion_suffix(part) for part in rel.parts[:-1]]
        clean_stem = _strip_notion_suffix(rel.stem)
        suggested_rel = (
            Path(*clean_dirs, f"{clean_stem}.md")
            if clean_dirs
            else Path(f"{clean_stem}.md")
        )

        parsed = parse_document(raw_text)
        cleaned_body = _clean_notion_body(parsed.body)
        extra_updates: dict[str, Any] = {}
        fm_title = parsed.frontmatter.get("title")
        if isinstance(fm_title, str):
            stripped_title = _strip_notion_suffix(fm_title)
            if stripped_title != fm_title:
                extra_updates["title"] = stripped_title

        if parsed.has_frontmatter:
            cleaned_text = update_frontmatter_lines(raw_text, {}, new_body=cleaned_body)
        else:
            cleaned_text = cleaned_body

        items.append(
            ImportSourceItem(
                source_key=rel_posix,
                raw_text=cleaned_text,
                suggested_rel=suggested_rel,
                title_fallback=clean_stem,
                extra_updates=extra_updates,
                source_hash=orig_hash,
            )
        )

    return import_business_items(
        items=items,
        target_space_root=target_space_root,
        memory_home=memory_home,
        space_id=space_id,
        target_layer=target_layer,
        dry_run=dry_run,
        allow_secrets=allow_secrets,
        link_people=link_people,
        update_existing=update_existing,
        skipped_count=skipped_count,
        skipped_hidden=skipped_hidden,
    )


def _normalize_iso_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    match = _ISO_DATE_RE.fullmatch(stripped)
    if match is None:
        return None
    ymd = match.group(1)
    try:
        date.fromisoformat(ymd)
    except ValueError:
        return None
    return ymd


def _derive_title_from_content(content: str, max_len: int = 60) -> str:
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        candidate = re.sub(r"^#{1,6}[ \t]+", "", stripped).strip()
        if not candidate:
            continue
        if len(candidate) > max_len:
            return candidate[: max_len - 3].rstrip() + "..."
        return candidate
    return "Untitled Memory"


def _parse_json_records(
    raw_text: str,
    rel_posix: str,
    *,
    is_jsonl: bool,
) -> list[dict[str, Any]]:
    if is_jsonl:
        records: list[dict[str, Any]] = []
        for line_no, line in enumerate(raw_text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Invalid JSONL at {rel_posix}:{line_no}: {exc.msg}",
                ) from exc
            if not isinstance(obj, dict):
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Expected JSON object at {rel_posix}:{line_no}.",
                )
            records.append(obj)
        return records

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Invalid JSON in {rel_posix}: {exc.msg}",
        ) from exc

    if isinstance(data, list):
        for idx, item in enumerate(data, start=1):
            if not isinstance(item, dict):
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Expected JSON object in {rel_posix} at index {idx}.",
                )
        return data

    if isinstance(data, dict):
        for container_key in _JSON_CONTAINER_KEYS:
            if container_key in data:
                container = data[container_key]
                if not isinstance(container, list):
                    raise MemDockError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"Expected list under '{container_key}' in {rel_posix}.",
                    )
                for idx, item in enumerate(container, start=1):
                    if not isinstance(item, dict):
                        raise MemDockError(
                            ErrorCode.INVALID_ARGUMENT,
                            f"Expected JSON object under '{container_key}' in {rel_posix} at index {idx}.",
                        )
                return container
        return [data]

    raise MemDockError(
        ErrorCode.INVALID_ARGUMENT,
        f"Unsupported JSON root type in {rel_posix}: expected list or object.",
    )


def _extract_json_tags(raw_tags: Any) -> list[str]:
    if isinstance(raw_tags, str):
        return [part.strip() for part in raw_tags.split(",") if part.strip()]
    if isinstance(raw_tags, list):
        return [
            item.strip()
            for item in raw_tags
            if isinstance(item, str) and item.strip()
        ]
    return []


def import_json_source(
    *,
    source_path: Path,
    target_space_root: Path,
    memory_home: Path,
    space_id: str,
    target_layer: str = "L1",
    dry_run: bool = False,
    allow_secrets: bool = False,
    link_people: bool = False,
    update_existing: bool = False,
) -> dict[str, Any]:
    """Import memory records from a .json/.jsonl file or a directory of .json/.jsonl files."""
    _validate_target_and_space(target_layer, space_id)
    if source_path.is_symlink() or not source_path.exists():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Source path does not exist or is a symlink.",
        )

    skipped_count = 0
    skipped_hidden = 0
    if source_path.is_file():
        resolved_source = _validate_source_file(
            source_path, allowed_suffixes=_JSON_ALLOWED_SUFFIXES
        )
        _assert_non_overlapping(resolved_source, target_space_root)
        source_files = [(Path(source_path.name), source_path.name, resolved_source)]
    elif source_path.is_dir():
        resolved_source = _validate_source_dir(source_path)
        _assert_non_overlapping(resolved_source, target_space_root)
        source_files, skipped_count, skipped_hidden = _collect_directory_files(
            resolved_source,
            allowed_suffixes=_JSON_ALLOWED_SUFFIXES,
        )
    else:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Source path must be a .json/.jsonl file or directory.",
        )

    items: list[ImportSourceItem] = []
    initial_warnings: list[str] = []

    for rel, rel_posix, src_file in source_files:
        raw_text = _read_utf8_text(src_file, rel_posix)
        is_jsonl = src_file.suffix.lower() == ".jsonl"
        records = _parse_json_records(raw_text, rel_posix, is_jsonl=is_jsonl)

        for idx, record in enumerate(records, start=1):
            source_key = f"{rel_posix}#item-{idx}"
            content: str | None = None
            for key in _JSON_CONTENT_KEYS:
                val = record.get(key)
                if isinstance(val, str) and val.strip():
                    content = val.strip()
                    break
            if content is None:
                skipped_count += 1
                msg = f"{source_key}: skipped empty JSON record."
                initial_warnings.append(msg)
                _log("WARN", msg)
                continue

            title: str | None = None
            for key in _JSON_TITLE_KEYS:
                val = record.get(key)
                if isinstance(val, str) and val.strip():
                    title = val.strip()
                    break
            if title is None:
                title = _derive_title_from_content(content)

            tags = _extract_json_tags(record.get("tags"))
            fact_date = None
            for date_key in ("business_fact_as_of", "date", "created_at"):
                fact_date = _normalize_iso_date(record.get(date_key))
                if fact_date is not None:
                    break

            updated_date = _normalize_iso_date(
                record.get("updated_at")
            ) or _normalize_iso_date(record.get("updated"))

            card_fm: dict[str, Any] = {"title": title}
            if tags:
                card_fm["tags"] = tags
            if fact_date is not None:
                card_fm["business_fact_as_of"] = fact_date
            if updated_date is not None:
                card_fm["updated"] = updated_date

            rendered = render_new_card(card_fm, content + "\n")
            items.append(
                ImportSourceItem(
                    source_key=source_key,
                    raw_text=rendered,
                    suggested_rel=rel.with_name(f"{rel.stem}_item_{idx}.md"),
                    title_fallback=title,
                )
            )

    return import_business_items(
        items=items,
        target_space_root=target_space_root,
        memory_home=memory_home,
        space_id=space_id,
        target_layer=target_layer,
        dry_run=dry_run,
        allow_secrets=allow_secrets,
        link_people=link_people,
        update_existing=update_existing,
        skipped_count=skipped_count,
        skipped_hidden=skipped_hidden,
        initial_warnings=initial_warnings,
    )


def _has_meaningful_preamble(preamble_lines: list[str]) -> tuple[bool, str | None]:
    """Return (has_non_heading_prose, first_heading_text) outside fenced code blocks."""
    fence_char: str | None = None
    fence_len = 0
    first_heading: str | None = None
    has_prose = False

    for raw_line in preamble_lines:
        line_no_eol = raw_line.rstrip("\r\n")
        in_fence = fence_char is not None
        fence_char, fence_len, is_fence_line = _update_fence_state(
            line_no_eol, fence_char, fence_len
        )
        if is_fence_line:
            continue
        if in_fence:
            if line_no_eol.strip():
                has_prose = True
            continue
        stripped = line_no_eol.strip()
        if not stripped:
            continue
        h_match = _ATX_ANY_HEADING_RE.match(line_no_eol)
        if h_match is not None:
            if first_heading is None:
                first_heading = h_match.group(1).strip()
            continue
        has_prose = True

    return has_prose, first_heading


def import_memory_file(
    *,
    source_path: Path,
    target_space_root: Path,
    memory_home: Path,
    space_id: str,
    target_layer: str = "L1",
    split_level: int | None = None,
    dry_run: bool = False,
    allow_secrets: bool = False,
    link_people: bool = False,
    update_existing: bool = False,
) -> dict[str, Any]:
    """Split a single Markdown memory file (e.g. MEMORY.md / CLAUDE.md) by H1/H2 sections into cards."""
    _validate_target_and_space(target_layer, space_id)
    if split_level is not None and split_level not in (1, 2):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Invalid split_level {split_level!r}: expected 1 or 2.",
        )

    resolved_source = _validate_source_file(
        source_path, allowed_suffixes=frozenset({".md"})
    )
    _assert_non_overlapping(resolved_source, target_space_root)

    raw_text = _read_utf8_text(resolved_source, source_path.name)
    parsed = parse_document(raw_text)
    lines = _split_lines_keep_endings(parsed.body)

    if split_level is None:
        h1_count = 0
        h2_count = 0
        fence_char: str | None = None
        fence_len = 0
        for raw_line in lines:
            line_no_eol = raw_line.rstrip("\r\n")
            in_fence = fence_char is not None
            fence_char, fence_len, is_fence_line = _update_fence_state(
                line_no_eol, fence_char, fence_len
            )
            if in_fence or is_fence_line:
                continue
            if _ATX_H1_RE.match(line_no_eol) is not None:
                h1_count += 1
            elif _ATX_H2_RE.match(line_no_eol) is not None:
                h2_count += 1
        effective_level = 1 if h1_count >= 2 else (2 if h2_count >= 1 else 1)
    else:
        effective_level = split_level

    target_heading_re = _ATX_H1_RE if effective_level == 1 else _ATX_H2_RE
    preamble_lines: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    current_heading: str | None = None
    current_lines: list[str] = []

    fence_char = None
    fence_len = 0
    for raw_line in lines:
        line_no_eol = raw_line.rstrip("\r\n")
        in_fence = fence_char is not None
        fence_char, fence_len, is_fence_line = _update_fence_state(
            line_no_eol, fence_char, fence_len
        )
        if not in_fence and not is_fence_line:
            h_match = target_heading_re.match(line_no_eol)
            if h_match is not None:
                if current_heading is not None:
                    sections.append((current_heading, current_lines))
                current_heading = h_match.group(1).strip()
                current_lines = []
                continue
        if current_heading is None:
            preamble_lines.append(raw_line)
        else:
            current_lines.append(raw_line)

    if current_heading is not None:
        sections.append((current_heading, current_lines))

    items: list[ImportSourceItem] = []
    has_prose, first_preamble_heading = _has_meaningful_preamble(preamble_lines)
    if has_prose:
        preamble_body = "".join(preamble_lines).lstrip("\r\n")
        if preamble_body and not preamble_body.endswith("\n"):
            preamble_body += "\n"
        preamble_title = first_preamble_heading or source_path.stem
        items.append(
            ImportSourceItem(
                source_key=f"{source_path.name}#sec-0",
                raw_text=render_new_card({"title": preamble_title}, preamble_body),
                suggested_rel=Path(f"{source_path.stem}_sec_0.md"),
                title_fallback=preamble_title,
            )
        )

    for idx, (heading_text, sec_lines) in enumerate(sections, start=1):
        sec_body = "".join(sec_lines).lstrip("\r\n")
        if sec_body and not sec_body.endswith("\n"):
            sec_body += "\n"
        items.append(
            ImportSourceItem(
                source_key=f"{source_path.name}#sec-{idx}",
                raw_text=render_new_card({"title": heading_text}, sec_body),
                suggested_rel=Path(f"{source_path.stem}_sec_{idx}.md"),
                title_fallback=heading_text,
            )
        )

    return import_business_items(
        items=items,
        target_space_root=target_space_root,
        memory_home=memory_home,
        space_id=space_id,
        target_layer=target_layer,
        dry_run=dry_run,
        allow_secrets=allow_secrets,
        link_people=link_people,
        update_existing=update_existing,
    )


@dataclass(frozen=True)
class _PeopleImportItem:
    """Normalized source record queued for external `<MEMORY_HOME>/people/` import."""

    source_key: str
    source_hash: str
    raw_source_text: str
    name: str
    aliases: list[str]
    disambiguation: str | None
    org: str | None
    role: str | None
    relationship: str | None
    tags: list[str]
    status: str
    identity_verified_as_of: str | None
    last_contact_at: str | None
    visibility: str
    updated: str
    body: str


def _assert_people_non_overlapping(resolved_source: Path, people_dir: Path) -> None:
    resolved_people = Path(os.path.realpath(os.fspath(people_dir)))
    if _is_inside_or_equal(resolved_people, resolved_source) or _is_inside_or_equal(
        resolved_source, resolved_people
    ):
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Source path and target people directory must not overlap.",
        )


def _is_people_placeholder(value: str) -> bool:
    stripped = value.strip()
    if stripped.casefold() in _PEOPLE_PLACEHOLDERS:
        return True
    if (stripped.startswith("(") and stripped.endswith(")")) or (
        stripped.startswith("（") and stripped.endswith("）")
    ):
        inner = stripped[1:-1].strip()
        if inner.casefold() in _PEOPLE_PLACEHOLDERS:
            return True
    return False


def _clean_people_scalar(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if _is_people_placeholder(text):
        return None
    return text


def _parse_people_multi_value(value: Any) -> list[str]:
    tokens: list[str] = []
    if isinstance(value, (list, tuple)):
        for entry in value:
            if entry is None or isinstance(entry, bool):
                continue
            for part in _PEOPLE_ALIAS_SPLIT_RE.split(str(entry)):
                cleaned = _clean_people_scalar(part)
                if cleaned is not None:
                    tokens.append(cleaned)
    elif isinstance(value, str):
        for part in _PEOPLE_ALIAS_SPLIT_RE.split(value):
            cleaned = _clean_people_scalar(part)
            if cleaned is not None:
                tokens.append(cleaned)

    deduped: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        if tok not in seen:
            seen.add(tok)
            deduped.append(tok)
    return deduped


def _extract_people_date(value: Any) -> str | None:
    cleaned = _clean_people_scalar(value)
    if cleaned is None:
        return None
    direct = _normalize_iso_date(cleaned)
    if direct is not None:
        return direct
    for match in _PEOPLE_EMBEDDED_DATE_RE.finditer(cleaned):
        candidate = match.group(1)
        try:
            date.fromisoformat(candidate)
        except ValueError:
            continue
        return candidate
    return None


def _normalize_people_status(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return "unverified"
    cleaned = str(value).strip()
    if not cleaned:
        return "unverified"
    lowered = cleaned.lower()
    if lowered in VALID_PERSON_STATUSES:
        return lowered
    if cleaned in _PEOPLE_STATUS_MAP:
        return _PEOPLE_STATUS_MAP[cleaned]
    return "unverified"


def _resolve_people_import_status(
    raw_status: Any,
    raw_verified_date: Any,
    parsed_verified_date: str | None,
    *,
    source_key: str,
    warnings: list[str],
) -> str:
    """Resolve imported person status without masking explicit placeholders or prose dates."""
    has_explicit_status = (
        raw_status is not None
        and not isinstance(raw_status, bool)
        and bool(str(raw_status).strip())
    )
    if has_explicit_status:
        return _normalize_people_status(raw_status)
    if parsed_verified_date is None:
        return "unverified"
    if _normalize_iso_date(raw_verified_date) is not None:
        _log(
            "INFO",
            f"{source_key}: defaulted status='verified' from standalone identity_verified_as_of={parsed_verified_date}.",
        )
        return "verified"
    msg = (
        f"{source_key}: extracted identity_verified_as_of={parsed_verified_date} from free text "
        "without explicit status; kept status='unverified' (set status='verified' after review)."
    )
    warnings.append(msg)
    _log("WARN", msg)
    return "unverified"


def _lookup_people_raw_status(fm: dict[str, Any]) -> Any:
    """Return raw frontmatter status if non-empty, preserving placeholders like 待确认/待核验."""
    if "status" in fm and fm["status"] is not None and not isinstance(fm["status"], bool):
        text = str(fm["status"]).strip()
        if text:
            return text
    for raw_key, raw_val in fm.items():
        if not isinstance(raw_key, str) or raw_val is None or isinstance(raw_val, bool):
            continue
        norm_key = " ".join(raw_key.strip().lower().split())
        if _PEOPLE_MD_KEY_MAP.get(norm_key) != "status":
            continue
        text = str(raw_val).strip()
        if text:
            return text
    return None


def _normalize_people_visibility(value: Any) -> str:
    cleaned = _clean_import_str(value)
    if cleaned is not None and cleaned.lower() == "shareable":
        return "shareable"
    return "private"


def _extract_first_h1(body: str) -> str | None:
    fence_char: str | None = None
    fence_len = 0
    for raw_line in _split_lines_keep_endings(body):
        line_no_eol = raw_line.rstrip("\r\n")
        in_fence = fence_char is not None
        fence_char, fence_len, is_fence_line = _update_fence_state(
            line_no_eol, fence_char, fence_len
        )
        if in_fence or is_fence_line:
            continue
        match = _ATX_H1_RE.match(line_no_eol)
        if match is not None:
            cleaned = _clean_people_scalar(match.group(1))
            if cleaned is not None:
                return cleaned
    return None


def _extract_people_bullets(body: str) -> dict[str, str]:
    extracted: dict[str, str] = {}
    fence_char: str | None = None
    fence_len = 0
    for raw_line in _split_lines_keep_endings(body):
        line_no_eol = raw_line.rstrip("\r\n")
        in_fence = fence_char is not None
        fence_char, fence_len, is_fence_line = _update_fence_state(
            line_no_eol, fence_char, fence_len
        )
        if in_fence or is_fence_line:
            continue
        match = _PEOPLE_BULLET_KV_RE.match(line_no_eol)
        if match is None:
            continue
        raw_key = match.group(1).strip(" \t*_`")
        norm_key = " ".join(raw_key.lower().split())
        canonical = _PEOPLE_MD_KEY_MAP.get(norm_key)
        if canonical is None or canonical in extracted:
            continue
        raw_val = match.group(2).strip()
        if canonical == "status":
            if raw_val:
                extracted[canonical] = raw_val
        elif not _is_people_placeholder(raw_val):
            extracted[canonical] = raw_val
    return extracted


def _lookup_people_fm(fm: dict[str, Any], canonical: str) -> Any:
    if canonical in fm and fm[canonical] is not None:
        val = fm[canonical]
        if isinstance(val, (list, tuple)):
            if _parse_people_multi_value(val):
                return val
        elif _clean_people_scalar(val) is not None:
            return val
    for raw_key, raw_val in fm.items():
        if not isinstance(raw_key, str) or raw_val is None:
            continue
        norm_key = " ".join(raw_key.strip().lower().split())
        if _PEOPLE_MD_KEY_MAP.get(norm_key) != canonical:
            continue
        if isinstance(raw_val, (list, tuple)):
            if _parse_people_multi_value(raw_val):
                return raw_val
        elif _clean_people_scalar(raw_val) is not None:
            return raw_val
    return None


def _is_people_template_file(stem: str, fm: dict[str, Any]) -> bool:
    stem_cf = stem.casefold()
    if "template" in stem_cf or "模板" in stem:
        return True
    fm_status = _clean_import_str(fm.get("status"))
    if fm_status is not None and (
        fm_status.casefold() == "template" or fm_status == "模板"
    ):
        return True
    return False


def _is_people_routing_index(stem: str, body: str) -> bool:
    stem_cf = stem.casefold()
    if "index" not in stem_cf and "索引" not in stem:
        return False
    return _PEOPLE_ROUTING_TABLE_RE.search(_strip_fenced_code_blocks(body)) is not None


def _collect_people_markdown_items(
    source_path: Path,
    people_dir: Path,
    today_str: str,
) -> tuple[list[_PeopleImportItem], int, list[str]]:
    if source_path.is_symlink() or not source_path.exists():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Source path does not exist or is a symlink.",
        )

    skipped_count = 0
    if source_path.is_file():
        resolved_source = _validate_source_file(
            source_path, allowed_suffixes=frozenset({".md"})
        )
        _assert_people_non_overlapping(resolved_source, people_dir)
        source_files = [(Path(source_path.name), source_path.name, resolved_source)]
    elif source_path.is_dir():
        resolved_source = _validate_source_dir(source_path)
        _assert_people_non_overlapping(resolved_source, people_dir)
        source_files, skipped_count, _skipped_hidden = _collect_directory_files(
            resolved_source,
            allowed_suffixes=frozenset({".md"}),
        )
    else:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Source path must be a .md file or directory for people-markdown.",
        )

    items: list[_PeopleImportItem] = []
    warnings: list[str] = []

    for rel, source_key, src_file in source_files:
        raw_text = _read_utf8_text(src_file, source_key)
        parsed = parse_document(raw_text)
        fm = dict(parsed.frontmatter) if isinstance(parsed.frontmatter, dict) else {}

        if _is_people_template_file(rel.stem, fm):
            skipped_count += 1
            msg = f"{source_key}: skipped people template file."
            warnings.append(msg)
            _log("WARN", msg)
            continue

        if _is_people_routing_index(rel.stem, parsed.body):
            skipped_count += 1
            msg = f"{source_key}: skipped people routing index file."
            warnings.append(msg)
            _log("WARN", msg)
            continue

        bullets = _extract_people_bullets(parsed.body)

        name = (
            _clean_people_scalar(fm.get("name"))
            or _clean_people_scalar(fm.get("title"))
            or _extract_first_h1(parsed.body)
            or rel.stem.strip()
        )

        fm_aliases = _lookup_people_fm(fm, "aliases")
        aliases = (
            _parse_people_multi_value(fm_aliases)
            if fm_aliases is not None
            else _parse_people_multi_value(bullets.get("aliases"))
        )

        fm_tags = _lookup_people_fm(fm, "tags")
        tags = (
            _parse_people_multi_value(fm_tags)
            if fm_tags is not None
            else _parse_people_multi_value(bullets.get("tags"))
        )

        org = _clean_people_scalar(_lookup_people_fm(fm, "org")) or _clean_people_scalar(
            bullets.get("org")
        )
        role = _clean_people_scalar(
            _lookup_people_fm(fm, "role")
        ) or _clean_people_scalar(bullets.get("role"))
        disambiguation = _clean_people_scalar(
            _lookup_people_fm(fm, "disambiguation")
        ) or _clean_people_scalar(bullets.get("disambiguation"))
        relationship = _clean_people_scalar(
            _lookup_people_fm(fm, "relationship")
        ) or _clean_people_scalar(bullets.get("relationship"))

        raw_status = _lookup_people_raw_status(fm)
        if raw_status is None:
            raw_status = bullets.get("status")

        raw_verified_fm = _lookup_people_fm(fm, "identity_verified_as_of")
        parsed_verified_fm = _extract_people_date(raw_verified_fm)
        if parsed_verified_fm is not None:
            raw_verified_val: Any = raw_verified_fm
            identity_verified_as_of = parsed_verified_fm
        else:
            raw_verified_val = bullets.get("identity_verified_as_of")
            identity_verified_as_of = _extract_people_date(raw_verified_val)

        status = _resolve_people_import_status(
            raw_status,
            raw_verified_val,
            identity_verified_as_of,
            source_key=source_key,
            warnings=warnings,
        )
        last_contact_at = _extract_people_date(
            _lookup_people_fm(fm, "last_contact_at")
        ) or _extract_people_date(bullets.get("last_contact_at"))

        raw_vis = _lookup_people_fm(fm, "visibility")
        if raw_vis is None:
            raw_vis = bullets.get("visibility")
        visibility = _normalize_people_visibility(raw_vis)

        updated = (
            _extract_people_date(fm.get("updated"))
            or _extract_people_date(fm.get("updated_at"))
            or today_str
        )

        items.append(
            _PeopleImportItem(
                source_key=source_key,
                source_hash=compute_source_hash(raw_text),
                raw_source_text=raw_text,
                name=name,
                aliases=aliases,
                disambiguation=disambiguation,
                org=org,
                role=role,
                relationship=relationship,
                tags=tags,
                status=status,
                identity_verified_as_of=identity_verified_as_of,
                last_contact_at=last_contact_at,
                visibility=visibility,
                updated=updated,
                body=parsed.body,
            )
        )

    return items, skipped_count, warnings


def _decode_csv_bytes(raw_bytes: bytes, filename: str) -> str:
    for encoding in _CSV_DECODE_CANDIDATES:
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise MemDockError(
        ErrorCode.INVALID_ARGUMENT,
        f"Unable to decode CSV file {filename} using UTF-8 or GB18030.",
    )


def _collect_people_csv_items(
    source_path: Path,
    people_dir: Path,
    today_str: str,
) -> tuple[list[_PeopleImportItem], int, list[str]]:
    resolved_source = _validate_source_file(
        source_path, allowed_suffixes=frozenset({".csv"})
    )
    _assert_people_non_overlapping(resolved_source, people_dir)

    raw_bytes = resolved_source.read_bytes()
    csv_text = _decode_csv_bytes(raw_bytes, source_path.name)
    if "\x00" in csv_text:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Malformed CSV file {source_path.name}: contains NUL byte.",
        )

    reader = csv.DictReader(io.StringIO(csv_text, newline=""), skipinitialspace=True)
    items: list[_PeopleImportItem] = []
    skipped_count = 0
    warnings: list[str] = []

    try:
        if reader.fieldnames is None:
            return items, skipped_count, warnings
        rows = list(enumerate(reader, start=1))
    except csv.Error as exc:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Malformed CSV file {source_path.name}: {exc}",
        ) from exc

    for row_num, row in rows:
        source_key = f"{source_path.name}#row-{row_num}"
        canonical_pairs: list[list[str]] = []
        raw_lines: list[str] = []

        mapped_scalars: dict[str, str] = {}
        mapped_aliases: list[str] = []
        mapped_tags: list[str] = []
        notes_parts: list[str] = []
        unknown_lines: list[str] = []

        for raw_col, raw_val in row.items():
            if raw_col is None:
                if isinstance(raw_val, list):
                    extra_vals = [
                        str(v).replace("\r\n", "\n").replace("\r", "\n")
                        for v in raw_val
                        if v is not None
                    ]
                    for idx, extra_val in enumerate(extra_vals, start=1):
                        canonical_pairs.append([f"_extra_{idx}", extra_val])
                        raw_lines.append(f"_extra_{idx}:\n{extra_val}")
                        if extra_val.strip():
                            unknown_lines.append(
                                f"- **_extra_{idx}**: {extra_val.strip()}"
                            )
                continue

            col_stripped = raw_col.strip()
            val_lf = (raw_val or "").replace("\r\n", "\n").replace("\r", "\n")
            canonical_pairs.append([col_stripped, val_lf])
            raw_lines.append(f"{col_stripped}:\n{val_lf}")

            val_stripped = val_lf.strip()
            norm_col = " ".join(col_stripped.lower().split())
            canonical = _PEOPLE_CSV_COL_MAP.get(norm_col)

            if canonical is None:
                if col_stripped and val_stripped:
                    unknown_lines.append(f"- **{col_stripped}**: {val_stripped}")
                continue

            if canonical == "aliases":
                for item_tok in _parse_people_multi_value(val_stripped):
                    if item_tok not in mapped_aliases:
                        mapped_aliases.append(item_tok)
            elif canonical == "tags":
                for item_tok in _parse_people_multi_value(val_stripped):
                    if item_tok not in mapped_tags:
                        mapped_tags.append(item_tok)
            elif canonical == "notes":
                if val_stripped:
                    notes_parts.append(val_stripped)
            elif canonical not in mapped_scalars and val_stripped:
                mapped_scalars[canonical] = val_stripped

        raw_name = mapped_scalars.get("name", "").strip()
        if not raw_name:
            skipped_count += 1
            msg = f"{source_key}: skipped CSV row with empty name."
            warnings.append(msg)
            _log("WARN", msg)
            continue

        canonical_json = json.dumps(
            canonical_pairs, ensure_ascii=False, separators=(",", ":")
        )
        source_hash = compute_source_hash(canonical_json)
        raw_source_text = "\n".join(raw_lines) + "\n"

        body_sections: list[str] = []
        if notes_parts:
            body_sections.append("\n\n".join(notes_parts))
        if unknown_lines:
            body_sections.append("\n".join(unknown_lines))
        body = ("\n\n".join(body_sections) + "\n") if body_sections else ""

        raw_verified_val = mapped_scalars.get("identity_verified_as_of")
        identity_verified_as_of = _extract_people_date(raw_verified_val)
        status = _resolve_people_import_status(
            mapped_scalars.get("status"),
            raw_verified_val,
            identity_verified_as_of,
            source_key=source_key,
            warnings=warnings,
        )

        items.append(
            _PeopleImportItem(
                source_key=source_key,
                source_hash=source_hash,
                raw_source_text=raw_source_text,
                name=raw_name,
                aliases=mapped_aliases,
                disambiguation=_clean_people_scalar(
                    mapped_scalars.get("disambiguation")
                ),
                org=_clean_people_scalar(mapped_scalars.get("org")),
                role=_clean_people_scalar(mapped_scalars.get("role")),
                relationship=_clean_people_scalar(mapped_scalars.get("relationship")),
                tags=mapped_tags,
                status=status,
                identity_verified_as_of=identity_verified_as_of,
                last_contact_at=_extract_people_date(
                    mapped_scalars.get("last_contact_at")
                ),
                visibility=_normalize_people_visibility(
                    mapped_scalars.get("visibility")
                ),
                updated=today_str,
                body=body,
            )
        )

    return items, skipped_count, warnings


def _pick_person_id(
    source_key: str,
    used_ids: set[str],
    used_filenames: set[str],
) -> str:
    digest = hashlib.sha256(f"people:{source_key}".encode("utf-8")).hexdigest()
    for length in range(8, len(digest) + 1):
        candidate = f"p_{digest[:length]}"
        if (
            candidate not in used_ids
            and os.path.normcase(f"{candidate}.md") not in used_filenames
        ):
            return candidate
    counter = 2
    while True:
        alt = hashlib.sha256(
            f"people:{source_key}:{counter}".encode("utf-8")
        ).hexdigest()[:8]
        candidate = f"p_{alt}"
        if (
            candidate not in used_ids
            and os.path.normcase(f"{candidate}.md") not in used_filenames
        ):
            return candidate
        counter += 1


def _render_person_card(
    pid: str,
    item: _PeopleImportItem,
    disambiguation: str | None,
) -> str:
    fm: dict[str, Any] = {
        "id": pid,
        "name": item.name,
    }
    if item.aliases:
        fm["aliases"] = item.aliases
    if disambiguation is not None:
        fm["disambiguation"] = disambiguation
    if item.org is not None:
        fm["org"] = item.org
    if item.role is not None:
        fm["role"] = item.role
    if item.relationship is not None:
        fm["relationship"] = item.relationship
    fm["status"] = item.status
    if item.identity_verified_as_of is not None:
        fm["identity_verified_as_of"] = item.identity_verified_as_of
    if item.last_contact_at is not None:
        fm["last_contact_at"] = item.last_contact_at
    fm["visibility"] = item.visibility
    if item.tags:
        fm["tags"] = item.tags
    fm["updated"] = item.updated
    fm["imported_from"] = item.source_key
    fm["imported_source_hash"] = item.source_hash
    return render_new_card(fm, item.body)


def import_people_source(
    *,
    fmt: str,
    source_path: Path,
    memory_home: Path,
    dry_run: bool = False,
    allow_secrets: bool = False,
    update_existing: bool = False,
) -> dict[str, Any]:
    """Import people cards from Markdown or CSV into external `<MEMORY_HOME>/people/`."""
    if fmt not in _PEOPLE_FORMATS:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Unsupported people import format {fmt!r}: expected 'people-markdown' or 'people-csv'.",
        )

    resolved_home = canonical_path(memory_home)
    people_dir = resolved_home / "people"
    today_str = date.today().isoformat()

    if fmt == "people-markdown":
        items, skipped_count, warnings = _collect_people_markdown_items(
            source_path, people_dir, today_str
        )
    else:
        items, skipped_count, warnings = _collect_people_csv_items(
            source_path, people_dir, today_str
        )

    if dry_run:
        lock_ctx: Any = nullcontext()
    else:
        locks_dir = resolved_home / "private" / "locks"
        locks_dir.mkdir(parents=True, exist_ok=True)
        lock_ctx = FileLock(locks_dir / "people.lock")

    skipped_unchanged = 0
    skipped_duplicates = 0
    skipped_secrets = 0
    changed_sources: list[str] = []
    potential_duplicates: list[dict[str, Any]] = []
    secret_findings_report: list[dict[str, Any]] = []
    allowed_secret_files: list[str] = []

    planned_creates: list[tuple[Path, str, bytes]] = []
    planned_updates: list[tuple[Path, str, str, bytes]] = []

    cfg = HubConfig(
        memory_home=resolved_home,
        read_only=True,
        profile=ProfileConfig(read_only=True),
        bindings=(),
    )

    with lock_ctx:
        existing_people = PeopleStore(cfg).list_all_people(tolerant=True)
        used_ids: set[str] = {p.id for p in existing_people}
        used_filenames: set[str] = set()
        if people_dir.is_dir():
            for entry in people_dir.iterdir():
                used_filenames.add(os.path.normcase(entry.name))

        existing_by_source: dict[str, PersonCard] = {}
        known_by_name_org: dict[tuple[str, str], list[str]] = defaultdict(list)
        known_by_name: dict[str, list[str]] = defaultdict(list)

        for person in existing_people:
            src_key = _clean_import_str(person.frontmatter.get("imported_from"))
            if src_key is not None:
                existing_by_source.setdefault(src_key, person)
            p_name = normalize_text(person.name)
            p_org = normalize_text(person.org or "")
            if p_name:
                known_by_name_org[(p_name, p_org)].append(person.id)
                known_by_name[p_name].append(person.id)

        def _handle_secret_findings(source_key: str, findings: list[Any]) -> bool:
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
            raw_findings = scan_card_text(item.raw_source_text)
            if raw_findings and _handle_secret_findings(item.source_key, raw_findings):
                continue

            existing_card = existing_by_source.get(item.source_key)
            norm_name = normalize_text(item.name)
            norm_org = normalize_text(item.org or "")
            disambiguation = item.disambiguation
            item_potential_dup: dict[str, Any] | None = None
            item_warnings: list[str] = []

            if existing_card is not None:
                existing_hash = _clean_import_str(
                    existing_card.frontmatter.get("imported_source_hash")
                )
                if existing_hash == item.source_hash:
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
                pid = existing_card.id
                other_same_name = [
                    eid
                    for eid in known_by_name.get(norm_name, ())
                    if eid != existing_card.id
                ]
                if disambiguation is None and other_same_name:
                    disambiguation = (
                        f"org: {item.org}" if item.org else "disambiguation needed"
                    )
            else:
                if norm_name and (norm_name, norm_org) in known_by_name_org:
                    skipped_duplicates += 1
                    msg = (
                        f"{item.source_key}: skipped duplicate person "
                        f"'{item.name}' (org={item.org or ''!r})."
                    )
                    warnings.append(msg)
                    _log("WARN", msg)
                    continue

                if norm_name and norm_name in known_by_name:
                    existing_ids = sorted(set(known_by_name[norm_name]))
                    if disambiguation is None:
                        disambiguation = (
                            f"org: {item.org}" if item.org else "disambiguation needed"
                        )
                    item_potential_dup = {
                        "source": item.source_key,
                        "name": item.name,
                        "org": item.org,
                        "existing_ids": existing_ids,
                    }
                    item_warnings.append(
                        f"{item.source_key}: potential duplicate name '{item.name}' "
                        f"with different org ({item.org or ''!r}); existing IDs: "
                        f"{', '.join(existing_ids)}."
                    )

                pid = _pick_person_id(item.source_key, used_ids, used_filenames)

            rendered_text = _render_person_card(pid, item, disambiguation)
            if not raw_findings:
                out_findings = scan_card_text(rendered_text)
                if out_findings and _handle_secret_findings(
                    item.source_key, out_findings
                ):
                    continue

            if existing_card is None:
                used_ids.add(pid)
                used_filenames.add(os.path.normcase(f"{pid}.md"))
            else:
                old_name = normalize_text(existing_card.name)
                old_org = normalize_text(existing_card.org or "")
                if (old_name, old_org) != (norm_name, norm_org):
                    old_bucket = known_by_name_org.get((old_name, old_org))
                    if old_bucket and pid in old_bucket:
                        old_bucket.remove(pid)
                        if not old_bucket:
                            del known_by_name_org[(old_name, old_org)]
                if old_name != norm_name:
                    old_name_bucket = known_by_name.get(old_name)
                    if old_name_bucket and pid in old_name_bucket:
                        old_name_bucket.remove(pid)
                        if not old_name_bucket:
                            del known_by_name[old_name]
            if norm_name:
                if pid not in known_by_name_org[(norm_name, norm_org)]:
                    known_by_name_org[(norm_name, norm_org)].append(pid)
                if pid not in known_by_name[norm_name]:
                    known_by_name[norm_name].append(pid)
            if item_potential_dup is not None:
                potential_duplicates.append(item_potential_dup)
            for msg in item_warnings:
                warnings.append(msg)
                _log("WARN", msg)

            out_bytes = rendered_text.encode("utf-8")
            if existing_card is not None:
                planned_updates.append(
                    (existing_card.file_path, existing_card.rel_path, pid, out_bytes)
                )
            else:
                dst_rel = f"{pid}.md"
                planned_creates.append((people_dir / dst_rel, dst_rel, out_bytes))

        if dry_run:
            return {
                "format": fmt,
                "target_dir": str(people_dir),
                "dry_run": True,
                "imported_count": len(planned_creates),
                "planned_files": [rel_dst for _dst, rel_dst, _data in planned_creates],
                "updated_count": len(planned_updates),
                "planned_updates": [
                    rel_dst for _dst, rel_dst, _pid, _data in planned_updates
                ],
                "skipped_count": skipped_count,
                "skipped_unchanged": skipped_unchanged,
                "skipped_duplicates": skipped_duplicates,
                "changed_sources": changed_sources,
                "potential_duplicates": potential_duplicates,
                "skipped_secrets": skipped_secrets,
                "secret_findings": secret_findings_report,
                "allowed_secret_files": allowed_secret_files,
                "warning_count": len(warnings),
                "warnings": warnings,
            }

        created_paths: list[Path] = []
        updated_backups: list[tuple[Path, bytes]] = []
        created_people_dir = bool(planned_creates) and not people_dir.exists()
        backups_dir = resolved_home / "private" / "backups"

        try:
            if planned_updates:
                backups_dir.mkdir(parents=True, exist_ok=True)
                for dst_path, _rel_dst, pid, out_bytes in planned_updates:
                    orig_bytes = dst_path.read_bytes()
                    backup_name = (
                        f"{_utc_timestamp()}_{secrets.token_hex(2)}_"
                        f"people_{_safe_filename_token(pid)}.md"
                    )
                    _write_bytes_fsync(backups_dir / backup_name, orig_bytes)
                    _atomic_write_bytes(dst_path, out_bytes)
                    updated_backups.append((dst_path, orig_bytes))

            if planned_creates:
                people_dir.mkdir(parents=True, exist_ok=True)
                for dst_path, _rel_dst, out_bytes in planned_creates:
                    if dst_path.exists():
                        raise MemDockError(
                            ErrorCode.GUARD_FAILED,
                            f"Refusing to overwrite existing person card: {dst_path.name}",
                        )
                    _atomic_write_bytes(dst_path, out_bytes)
                    created_paths.append(dst_path)

            verified_by_path: dict[str, PersonCard] = {}
            for written_path in [*created_paths, *(p for p, _ in updated_backups)]:
                card = load_person_card(people_dir, written_path)
                if not PERSON_ID_RE.fullmatch(card.id):
                    raise MemDockError(
                        ErrorCode.GUARD_FAILED,
                        f"Imported person card has invalid ID: {written_path.name}",
                    )
                verified_by_path[
                    os.path.normcase(os.path.realpath(os.fspath(written_path)))
                ] = card

            seen_ids: set[str] = set()
            if people_dir.is_dir():
                for entry in sorted(people_dir.iterdir(), key=lambda p: p.name):
                    if entry.name.startswith(".") or not entry.name.lower().endswith(
                        ".md"
                    ):
                        continue
                    if entry.is_symlink() or not entry.is_file():
                        continue
                    entry_key = os.path.normcase(os.path.realpath(os.fspath(entry)))
                    pcard = verified_by_path.get(entry_key)
                    if pcard is None:
                        try:
                            pcard = load_person_card(people_dir, entry)
                        except MemDockError:
                            continue
                    if pcard.id in seen_ids:
                        raise MemDockError(
                            ErrorCode.DUPLICATE_ID,
                            f"Duplicate person card ID '{pcard.id}' detected after import.",
                        )
                    seen_ids.add(pcard.id)
        except Exception:
            for created_path in reversed(created_paths):
                with suppress(OSError):
                    created_path.unlink(missing_ok=True)
            for updated_path, orig_bytes in reversed(updated_backups):
                with suppress(OSError):
                    _atomic_write_bytes(updated_path, orig_bytes)
            if created_people_dir:
                with suppress(OSError):
                    people_dir.rmdir()
            raise

    return {
        "format": fmt,
        "target_dir": str(people_dir),
        "dry_run": False,
        "imported_count": len(created_paths),
        "imported_files": [rel_dst for _dst, rel_dst, _data in planned_creates],
        "updated_count": len(updated_backups),
        "updated_files": [rel_dst for _dst, rel_dst, _pid, _data in planned_updates],
        "skipped_count": skipped_count,
        "skipped_unchanged": skipped_unchanged,
        "skipped_duplicates": skipped_duplicates,
        "changed_sources": changed_sources,
        "potential_duplicates": potential_duplicates,
        "skipped_secrets": skipped_secrets,
        "secret_findings": secret_findings_report,
        "allowed_secret_files": allowed_secret_files,
        "warning_count": len(warnings),
        "warnings": warnings,
    }
