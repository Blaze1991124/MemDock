"""Offline human operations CLI (`memdock-admin`) for MemDock recovery and diagnostics.

Strictly local human administration tool — NEVER expose any function here as an MCP tool.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import sys
from typing import Any

from memdock.bind import verify_bindings
from memdock.cards import MANAGED_DIR_TO_LAYER, load_card
from memdock.config import (
    _SPACE_ID_RE,
    canonical_path,
    load_config,
    resolve_memory_home,
)
from memdock.digest import load_digest_card
from memdock.errors import ErrorCode, MemDockError
from memdock.people import load_person_card
from memdock.security import assert_within_root
from memdock.writer import (
    FileLock,
    _atomic_write_bytes,
    _is_pid_alive,
    _safe_filename_token,
    _utc_timestamp,
    _write_bytes_fsync,
)

_VALID_ENTITY_KINDS: frozenset[str] = frozenset({"space", "people", "digest"})
_PEOPLE_FILENAME_RE = re.compile(r"^p_[a-f0-9]+\.md$")
_DIGEST_FILENAME_RE = re.compile(r"^d_[a-f0-9]+\.md$")


def _log(level: str, msg: str) -> None:
    line = f"[{level}] {msg}\n"
    sys.stderr.buffer.write(line.encode("utf-8", errors="replace"))
    sys.stderr.buffer.flush()


def _emit_json(payload: Any) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def _read_lock_info(lock_path: Path) -> dict[str, Any]:
    pid: int | None = None
    created_at: float | int | None = None
    alive: bool | None = None
    try:
        raw = lock_path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        data = None
    if isinstance(data, dict):
        raw_pid = data.get("pid")
        if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and raw_pid > 0:
            pid = raw_pid
            alive = _is_pid_alive(pid)
        raw_created = data.get("created_at")
        if isinstance(raw_created, (int, float)) and not isinstance(raw_created, bool):
            created_at = raw_created
    return {
        "file": lock_path.name,
        "pid": pid,
        "alive": alive,
        "stale": alive is False,
        "created_at": created_at,
    }


def _validate_single_md_filename(filename: str, base_dir: Path, label: str) -> Path:
    if (
        not isinstance(filename, str)
        or not filename
        or "/" in filename
        or "\\" in filename
        or ":" in filename
        or "\x00" in filename
        or filename in {".", ".."}
        or filename.startswith(".")
        or Path(filename).name != filename
        or not filename.lower().endswith(".md")
    ):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Invalid {label} filename: {filename!r}.",
        )
    if not base_dir.is_dir():
        raise MemDockError(
            ErrorCode.NOT_FOUND,
            f"{label.capitalize()} file not found: {filename}.",
        )
    candidate = base_dir / filename
    if candidate.is_symlink():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Refusing symlink {label} file: {filename!r}.",
        )
    resolved = assert_within_root(candidate, base_dir, allow_private=True)
    if not resolved.is_file():
        raise MemDockError(
            ErrorCode.NOT_FOUND,
            f"{label.capitalize()} file not found: {filename}.",
        )
    return resolved


def _validate_restore_rel_path(space_root: Path, rel_path: str) -> Path:
    if (
        not isinstance(rel_path, str)
        or not rel_path.strip()
        or "\x00" in rel_path
        or rel_path.startswith(("/", "\\"))
    ):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "rel_path must be a safe relative Markdown path within the space.",
        )
    rel_obj = Path(rel_path)
    if rel_obj.is_absolute() or rel_obj.drive:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "rel_path must be a relative path within the space.",
        )
    parts_norm = rel_path.replace("\\", "/").split("/")
    if any(part in {"", ".."} or part.startswith(".") for part in parts_norm):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "rel_path contains invalid path segments.",
        )
    if len(parts_norm) < 2 or parts_norm[0] not in MANAGED_DIR_TO_LAYER:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "rel_path must point inside a managed layer directory (L0/L0_Active/L0_Closed/L1/L2).",
        )
    if not parts_norm[-1].lower().endswith(".md"):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "rel_path must target a .md file.",
        )
    return assert_within_root(space_root / rel_obj, space_root)


def _validate_entity_rel_path(
    entity_dir: Path,
    rel_path: str,
    filename_re: re.Pattern[str],
    entity_kind: str,
) -> Path:
    if (
        not isinstance(rel_path, str)
        or not rel_path
        or "/" in rel_path
        or "\\" in rel_path
        or ":" in rel_path
        or "\x00" in rel_path
        or rel_path in {".", ".."}
        or rel_path.startswith(".")
        or Path(rel_path).name != rel_path
        or not filename_re.fullmatch(rel_path)
    ):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"rel_path for {entity_kind} must be a single safe filename matching {filename_re.pattern}.",
        )
    candidate = entity_dir / rel_path
    if candidate.is_symlink():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Refusing symlink target for {entity_kind}: {rel_path!r}.",
        )
    return assert_within_root(candidate, entity_dir)


def _scan_entity_dir_health(
    mem_home: Path,
    entity_dir: Path,
    loader: Callable[[Path, Path], Any],
) -> tuple[int, list[str]]:
    if not entity_dir.is_dir():
        return (0, [])
    try:
        resolved_dir = assert_within_root(entity_dir, mem_home)
    except MemDockError:
        return (0, [])

    id_counts: dict[str, int] = {}
    try:
        with os.scandir(resolved_dir) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError:
        return (0, [])

    for entry in entries:
        name = entry.name
        if name.startswith(".") or not name.lower().endswith(".md"):
            continue
        is_link = entry.is_symlink()
        if not is_link and not entry.is_file(follow_symlinks=False):
            continue
        try:
            card = loader(resolved_dir, Path(entry.path))
        except (MemDockError, OSError):
            continue
        card_id = getattr(card, "id", None)
        if isinstance(card_id, str) and card_id:
            id_counts[card_id] = id_counts.get(card_id, 0) + 1

    duplicate_ids = sorted(cid for cid, count in id_counts.items() if count > 1)
    return (len(id_counts), duplicate_ids)


def _resolve_admin_space_root(mem_home: Path, space_id: str) -> Path:
    """Resolve space_root via config.toml when present, else fall back to spaces/<space_id>."""
    if (mem_home / "config.toml").is_file():
        cfg = load_config(mem_home)
        return cfg.resolve_space_root(space_id)
    if (
        not isinstance(space_id, str)
        or not _SPACE_ID_RE.fullmatch(space_id)
        or space_id.lower() == "private"
    ):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Invalid space_id: {space_id!r}.",
        )
    spaces_root = mem_home / "spaces"
    return assert_within_root(spaces_root / space_id, spaces_root)


def _save_pre_restore_backup(
    memory_home: Path,
    space_id: str,
    card_id: str,
    orig_bytes: bytes,
) -> str:
    backups_dir = memory_home / "private" / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    backup_name = (
        f"{_utc_timestamp()}_{secrets.token_hex(2)}_"
        f"{_safe_filename_token(f'{space_id}_{card_id}')}.md"
    )
    _write_bytes_fsync(backups_dir / backup_name, orig_bytes)
    return backup_name


def doctor(memory_home: Path) -> dict[str, Any]:
    """Inspect config, freeze sentinel, lock files, trash/backup counts, and plugin alignment."""
    mem_home = canonical_path(memory_home)

    config_valid = False
    config_error: str | None = None
    global_read_only: bool | None = None
    profile_read_only: bool | None = None
    people_read_only: bool | None = None
    digest_read_only: bool | None = None
    spaces: dict[str, bool] = {}

    try:
        cfg = load_config(mem_home)
    except MemDockError as exc:
        config_error = f"{exc.code}: {exc.message}"
    else:
        config_valid = True
        global_read_only = cfg.read_only
        profile_read_only = cfg.profile.read_only
        people_read_only = cfg.people.read_only
        digest_read_only = cfg.digest.read_only
        for binding in cfg.bindings:
            spaces[binding.space_id] = binding.read_only

    locks_dir = mem_home / "private" / "locks"
    frozen_path = locks_dir / "FROZEN"
    frozen = frozen_path.is_file()
    frozen_reason: str | None = None
    if frozen:
        try:
            frozen_reason = frozen_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            frozen_reason = "<unreadable>"

    locks: list[dict[str, Any]] = []
    if locks_dir.is_dir():
        for lock_path in sorted(locks_dir.glob("*.lock")):
            if lock_path.is_file():
                locks.append(_read_lock_info(lock_path))

    has_dead_locks = any(item["alive"] is False for item in locks)

    trash_dir = mem_home / "private" / "trash"
    trash_count = (
        sum(1 for p in trash_dir.glob("*.md") if p.is_file() and not p.is_symlink())
        if trash_dir.is_dir()
        else 0
    )

    backups_dir = mem_home / "private" / "backups"
    backup_count = len(_iter_backup_files(backups_dir))

    if config_valid:
        try:
            alignment = verify_bindings(mem_home)
        except MemDockError as exc:
            alignment = {
                "aligned": False,
                "bindings_checked": 0,
                "issues": [{"space_id": "", "issue": f"{exc.code}: {exc.message}"}],
            }
    else:
        alignment = {
            "aligned": False,
            "bindings_checked": 0,
            "issues": [{"space_id": "", "issue": "config_invalid"}],
        }

    people_count, people_duplicate_ids = _scan_entity_dir_health(
        mem_home,
        mem_home / "people",
        load_person_card,
    )
    digest_count, digest_duplicate_ids = _scan_entity_dir_health(
        mem_home,
        mem_home / "user" / "digest",
        load_digest_card,
    )

    healthy = bool(
        config_valid
        and not frozen
        and not has_dead_locks
        and alignment.get("aligned") is True
        and not people_duplicate_ids
        and not digest_duplicate_ids
    )
    return {
        "memory_home": str(mem_home),
        "healthy": healthy,
        "config_valid": config_valid,
        "config_error": config_error,
        "global_read_only": global_read_only,
        "profile_read_only": profile_read_only,
        "people_read_only": people_read_only,
        "digest_read_only": digest_read_only,
        "people_count": people_count,
        "digest_count": digest_count,
        "people_duplicate_ids": people_duplicate_ids,
        "digest_duplicate_ids": digest_duplicate_ids,
        "spaces": spaces,
        "frozen": frozen,
        "frozen_reason": frozen_reason,
        "locks": locks,
        "trash_count": trash_count,
        "backup_count": backup_count,
        "alignment": alignment,
    }


def list_trash(memory_home: Path) -> list[dict[str, Any]]:
    """List recoverable `.md` items in `private/trash/` sorted newest-first."""
    mem_home = canonical_path(memory_home)
    trash_dir = mem_home / "private" / "trash"
    if not trash_dir.is_dir():
        return []

    rows: list[tuple[tuple[str, str], dict[str, Any]]] = []
    for md_path in trash_dir.glob("*.md"):
        if not md_path.is_file() or md_path.is_symlink():
            continue
        try:
            st = md_path.stat()
        except OSError:
            continue

        meta_path = md_path.with_suffix(".meta.json")
        meta: dict[str, Any] = {}
        has_meta = False
        if meta_path.is_file() and not meta_path.is_symlink():
            try:
                parsed = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    meta = parsed
                    has_meta = True
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                has_meta = False

        deleted_at = meta.get("deleted_at") if isinstance(meta.get("deleted_at"), str) else None
        sort_ts = deleted_at or datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime(
            "%Y%m%dT%H%M%S_%fZ"
        )
        raw_entity_kind = meta.get("entity_kind")
        entity_kind = (
            raw_entity_kind
            if isinstance(raw_entity_kind, str) and raw_entity_kind.strip()
            else "space"
        )
        entry = {
            "filename": md_path.name,
            "entity_kind": entity_kind,
            "space_id": meta.get("space_id"),
            "card_id": meta.get("card_id"),
            "rel_path": meta.get("rel_path"),
            "layer": meta.get("layer"),
            "deleted_at": deleted_at,
            "size_bytes": st.st_size,
            "has_meta": has_meta,
        }
        rows.append(((sort_ts, md_path.name), entry))

    rows.sort(key=lambda pair: pair[0], reverse=True)
    return [entry for _, entry in rows]


def restore_trash(
    memory_home: Path,
    trash_filename: str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Restore a soft-deleted card from `private/trash/` back to its recorded original path."""
    mem_home = canonical_path(memory_home)
    trash_dir = mem_home / "private" / "trash"
    trash_path = _validate_single_md_filename(trash_filename, trash_dir, "trash")
    meta_path = trash_path.with_suffix(".meta.json")
    if not meta_path.is_file() or meta_path.is_symlink():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Missing .meta.json sidecar; cannot determine original target path safely.",
        )

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Invalid .meta.json sidecar; cannot determine original target path safely.",
        ) from exc

    if not isinstance(meta, dict):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Invalid .meta.json sidecar; expected a JSON object.",
        )

    raw_entity_kind = meta.get("entity_kind", "space")
    if not isinstance(raw_entity_kind, str) or raw_entity_kind not in _VALID_ENTITY_KINDS:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Trash sidecar has invalid entity_kind: {raw_entity_kind!r}.",
        )
    entity_kind = raw_entity_kind
    rel_path = meta.get("rel_path")
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Trash sidecar is missing a valid rel_path.",
        )

    if entity_kind in {"people", "digest"}:
        if entity_kind == "people":
            entity_dir = assert_within_root(mem_home / "people", mem_home)
            target_path = _validate_entity_rel_path(
                entity_dir, rel_path, _PEOPLE_FILENAME_RE, "people"
            )
            lock_path = mem_home / "private" / "locks" / "people.lock"
            loader: Callable[[Path, Path], Any] = load_person_card
        else:
            entity_dir = assert_within_root(mem_home / "user" / "digest", mem_home)
            target_path = _validate_entity_rel_path(
                entity_dir, rel_path, _DIGEST_FILENAME_RE, "digest"
            )
            lock_path = mem_home / "private" / "locks" / "digest.lock"
            loader = load_digest_card

        with FileLock(lock_path):
            existed = target_path.exists()
            if existed and not force:
                raise MemDockError(
                    ErrorCode.GUARD_FAILED,
                    "Restore target already exists; pass --force to overwrite.",
                )

            restore_bytes = trash_path.read_bytes()
            orig_bytes: bytes | None = None
            backup_file: str | None = None
            if existed:
                orig_bytes = target_path.read_bytes()
                backup_file = _save_pre_restore_backup(
                    mem_home,
                    entity_kind,
                    str(meta.get("card_id") or target_path.stem),
                    orig_bytes,
                )

            target_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                _atomic_write_bytes(target_path, restore_bytes)
                entity_card = loader(entity_dir, target_path)
            except Exception as exc:
                with suppress(OSError):
                    if existed and orig_bytes is not None:
                        _atomic_write_bytes(target_path, orig_bytes)
                    else:
                        target_path.unlink(missing_ok=True)
                if isinstance(exc, MemDockError):
                    raise
                raise MemDockError(
                    ErrorCode.GUARD_FAILED,
                    f"Restored {entity_kind} card failed verification and was rolled back: {type(exc).__name__}.",
                ) from exc

            trash_path.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)

        return {
            "status": "restored",
            "entity_kind": entity_kind,
            "space_id": None,
            "card_id": entity_card.id or meta.get("card_id"),
            "rel_path": entity_card.rel_path,
            "layer": entity_kind,
            "version": entity_card.version,
            "overwrote": existed,
            "backup_file": backup_file,
            "trash_file": trash_path.name,
        }

    space_id = meta.get("space_id")
    if not isinstance(space_id, str) or not space_id.strip():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "Trash sidecar is missing a valid space_id.",
        )

    space_root = _resolve_admin_space_root(mem_home, space_id)
    target_path = _validate_restore_rel_path(space_root, rel_path)
    lock_path = mem_home / "private" / "locks" / f"space_{space_id}.lock"

    with FileLock(lock_path):
        existed = target_path.exists()
        if existed and not force:
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "Restore target already exists; pass --force to overwrite.",
            )

        restore_bytes = trash_path.read_bytes()
        orig_bytes = None
        backup_file = None
        if existed:
            orig_bytes = target_path.read_bytes()
            backup_file = _save_pre_restore_backup(
                mem_home,
                space_id,
                str(meta.get("card_id") or target_path.stem),
                orig_bytes,
            )

        target_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            _atomic_write_bytes(target_path, restore_bytes)
            card = load_card(space_id, space_root, target_path)
        except Exception as exc:
            with suppress(OSError):
                if existed and orig_bytes is not None:
                    _atomic_write_bytes(target_path, orig_bytes)
                else:
                    target_path.unlink(missing_ok=True)
            if isinstance(exc, MemDockError):
                raise
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                f"Restored card failed verification and was rolled back: {type(exc).__name__}.",
            ) from exc

        trash_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)

    return {
        "status": "restored",
        "entity_kind": "space",
        "space_id": space_id,
        "card_id": card.id or meta.get("card_id"),
        "rel_path": card.rel_path,
        "layer": card.layer,
        "version": card.version,
        "overwrote": existed,
        "backup_file": backup_file,
        "trash_file": trash_path.name,
    }


def _iter_backup_files(backups_dir: Path) -> list[tuple[str, Path]]:
    """Collect card `.md` backups in `private/backups/` and `.md`/`.toml` files in `config/`."""
    if not backups_dir.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    scan_specs = (
        ("", backups_dir, ("*.md",)),
        ("config/", backups_dir / "config", ("*.md", "*.toml")),
    )
    for prefix, directory, patterns in scan_specs:
        if not directory.is_dir():
            continue
        for pattern in patterns:
            for path in directory.glob(pattern):
                if not path.is_file() or path.is_symlink():
                    continue
                found.append((f"{prefix}{path.name}", path))
    return found


def list_backups(memory_home: Path) -> list[dict[str, Any]]:
    """List card `.md` backups in `private/backups/` and `.md`/`.toml` backups in `config/` newest-first."""
    mem_home = canonical_path(memory_home)
    backups_dir = mem_home / "private" / "backups"
    if not backups_dir.is_dir():
        return []

    rows: list[tuple[tuple[int, str], dict[str, Any]]] = []
    for rel_name, file_path in _iter_backup_files(backups_dir):
        try:
            st = file_path.stat()
        except OSError:
            continue
        mtime_iso = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
        rows.append(
            (
                (st.st_mtime_ns, rel_name),
                {
                    "filename": rel_name,
                    "size_bytes": st.st_size,
                    "mtime": mtime_iso,
                },
            )
        )

    rows.sort(key=lambda pair: pair[0], reverse=True)
    return [entry for _, entry in rows]


def restore_backup(
    memory_home: Path,
    backup_filename: str,
    space_id: str | None = None,
    rel_path: str = "",
    *,
    target_kind: str = "space",
    force: bool = False,
) -> dict[str, Any]:
    """Restore a `.md` backup from `private/backups/` into a validated space, people, or digest path."""
    if not isinstance(target_kind, str) or target_kind not in _VALID_ENTITY_KINDS:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"target_kind must be one of: {', '.join(sorted(_VALID_ENTITY_KINDS))}.",
        )

    mem_home = canonical_path(memory_home)
    backups_dir = mem_home / "private" / "backups"
    backup_path = _validate_single_md_filename(backup_filename, backups_dir, "backup")

    if target_kind in {"people", "digest"}:
        if target_kind == "people":
            entity_dir = assert_within_root(mem_home / "people", mem_home)
            target_path = _validate_entity_rel_path(
                entity_dir, rel_path, _PEOPLE_FILENAME_RE, "people"
            )
            lock_path = mem_home / "private" / "locks" / "people.lock"
            loader: Callable[[Path, Path], Any] = load_person_card
        else:
            entity_dir = assert_within_root(mem_home / "user" / "digest", mem_home)
            target_path = _validate_entity_rel_path(
                entity_dir, rel_path, _DIGEST_FILENAME_RE, "digest"
            )
            lock_path = mem_home / "private" / "locks" / "digest.lock"
            loader = load_digest_card

        with FileLock(lock_path):
            existed = target_path.exists()
            if existed and not force:
                raise MemDockError(
                    ErrorCode.GUARD_FAILED,
                    "Restore target already exists; pass --force to overwrite.",
                )

            backup_bytes = backup_path.read_bytes()
            orig_bytes: bytes | None = None
            pre_restore_backup: str | None = None
            if existed:
                orig_bytes = target_path.read_bytes()
                pre_restore_backup = _save_pre_restore_backup(
                    mem_home,
                    target_kind,
                    target_path.stem,
                    orig_bytes,
                )

            target_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                _atomic_write_bytes(target_path, backup_bytes)
                entity_card = loader(entity_dir, target_path)
            except Exception as exc:
                with suppress(OSError):
                    if existed and orig_bytes is not None:
                        _atomic_write_bytes(target_path, orig_bytes)
                    else:
                        target_path.unlink(missing_ok=True)
                if isinstance(exc, MemDockError):
                    raise
                raise MemDockError(
                    ErrorCode.GUARD_FAILED,
                    f"Restored {target_kind} backup failed verification and was rolled back: {type(exc).__name__}.",
                ) from exc

        return {
            "status": "restored",
            "entity_kind": target_kind,
            "space_id": None,
            "card_id": entity_card.id,
            "rel_path": entity_card.rel_path,
            "layer": target_kind,
            "version": entity_card.version,
            "overwrote": existed,
            "backup_file": backup_path.name,
            "pre_restore_backup": pre_restore_backup,
        }

    if not isinstance(space_id, str) or not space_id.strip():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "space_id is required when target_kind is 'space'.",
        )

    space_root = _resolve_admin_space_root(mem_home, space_id)
    target_path = _validate_restore_rel_path(space_root, rel_path)
    lock_path = mem_home / "private" / "locks" / f"space_{space_id}.lock"

    with FileLock(lock_path):
        existed = target_path.exists()
        if existed and not force:
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "Restore target already exists; pass --force to overwrite.",
            )

        backup_bytes = backup_path.read_bytes()
        orig_bytes = None
        pre_restore_backup = None
        if existed:
            orig_bytes = target_path.read_bytes()
            pre_restore_backup = _save_pre_restore_backup(
                mem_home,
                space_id,
                target_path.stem,
                orig_bytes,
            )

        target_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            _atomic_write_bytes(target_path, backup_bytes)
            card = load_card(space_id, space_root, target_path)
        except Exception as exc:
            with suppress(OSError):
                if existed and orig_bytes is not None:
                    _atomic_write_bytes(target_path, orig_bytes)
                else:
                    target_path.unlink(missing_ok=True)
            if isinstance(exc, MemDockError):
                raise
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                f"Restored backup failed verification and was rolled back: {type(exc).__name__}.",
            ) from exc

    return {
        "status": "restored",
        "entity_kind": "space",
        "space_id": space_id,
        "card_id": card.id,
        "rel_path": card.rel_path,
        "layer": card.layer,
        "version": card.version,
        "overwrote": existed,
        "backup_file": backup_path.name,
        "pre_restore_backup": pre_restore_backup,
    }


def unlock_stale(memory_home: Path, *, force: bool = False) -> dict[str, Any]:
    """Remove provably dead-PID lockfiles in `private/locks/` (or all when force=True)."""
    mem_home = canonical_path(memory_home)
    locks_dir = mem_home / "private" / "locks"
    if not locks_dir.is_dir():
        return {"removed": [], "skipped_live": []}

    removed: list[str] = []
    skipped_live: list[str] = []
    for lock_path in sorted(locks_dir.glob("*.lock")):
        if not lock_path.is_file():
            continue
        info = _read_lock_info(lock_path)
        if force or info["alive"] is False:
            lock_path.unlink(missing_ok=True)
            removed.append(lock_path.name)
        else:
            skipped_live.append(lock_path.name)
    return {"removed": removed, "skipped_live": skipped_live}


def unfreeze(memory_home: Path) -> dict[str, Any]:
    """Clear `private/locks/FROZEN` if present."""
    sentinel = canonical_path(memory_home) / "private" / "locks" / "FROZEN"
    if sentinel.exists():
        sentinel.unlink()
        return {"was_frozen": True}
    return {"was_frozen": False}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memdock-admin",
        description="Offline human administration CLI for MemDock (diagnostics, recovery, locks).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check config, freeze state, locks, counts, and alignment.")
    p_doc.add_argument("--memory-home", default=None, type=Path)
    p_doc.add_argument("--json", action="store_true")

    p_trash = sub.add_parser("trash", help="Inspect or restore soft-deleted cards in private/trash/.")
    trash_sub = p_trash.add_subparsers(dest="trash_command", required=True)
    p_t_list = trash_sub.add_parser("list", help="List soft-deleted cards newest-first.")
    p_t_list.add_argument("--memory-home", default=None, type=Path)
    p_t_list.add_argument("--json", action="store_true")
    p_t_res = trash_sub.add_parser("restore", help="Restore a soft-deleted card by filename.")
    p_t_res.add_argument("--memory-home", default=None, type=Path)
    p_t_res.add_argument("--file", required=True, help="Single-segment .md filename in private/trash/.")
    p_t_res.add_argument("--force", action="store_true", help="Overwrite existing target after backup.")
    p_t_res.add_argument("--json", action="store_true")

    p_bkp = sub.add_parser("backups", help="Inspect or restore pre-write backups in private/backups/.")
    bkp_sub = p_bkp.add_subparsers(dest="backups_command", required=True)
    p_b_list = bkp_sub.add_parser(
        "list",
        help="List card .md backups and config/ (.md/.toml) backups newest-first.",
    )
    p_b_list.add_argument("--memory-home", default=None, type=Path)
    p_b_list.add_argument("--json", action="store_true")
    p_b_res = bkp_sub.add_parser(
        "restore",
        help="Restore a card .md backup file to a target space/path (config/*.toml is read-only listing).",
    )
    p_b_res.add_argument("--memory-home", default=None, type=Path)
    p_b_res.add_argument(
        "--file",
        required=True,
        help="Single-segment card .md filename in private/backups/ (config/*.toml is not restorable here).",
    )
    p_b_res.add_argument(
        "--target-kind",
        choices=("space", "people", "digest"),
        default="space",
        help="Target store for restore: space (default), people, or digest.",
    )
    p_b_res.add_argument(
        "--space-id",
        default=None,
        help="Target space_id (required when --target-kind is space; omitted for people/digest).",
    )
    p_b_res.add_argument("--rel-path", required=True)
    p_b_res.add_argument("--force", action="store_true", help="Overwrite existing target after backup.")
    p_b_res.add_argument("--json", action="store_true")

    p_unlock = sub.add_parser("unlock", help="Remove stale dead-PID lockfiles in private/locks/.")
    p_unlock.add_argument("--memory-home", default=None, type=Path)
    p_unlock.add_argument("--force", action="store_true", help="Remove all lockfiles including live PIDs.")
    p_unlock.add_argument("--json", action="store_true")

    p_unfreeze = sub.add_parser("unfreeze", help="Remove private/locks/FROZEN sentinel.")
    p_unfreeze.add_argument("--memory-home", default=None, type=Path)
    p_unfreeze.add_argument("--json", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    memory_home = resolve_memory_home(args.memory_home)
    try:
        if args.command == "doctor":
            res = doctor(memory_home)
            if args.json:
                _emit_json(res)
            else:
                state = "HEALTHY" if res["healthy"] else "UNHEALTHY"
                print(
                    f"[{state}] config_valid={res['config_valid']} frozen={res['frozen']} "
                    f"locks={len(res['locks'])} trash={res['trash_count']} "
                    f"backups={res['backup_count']} people={res['people_count']} "
                    f"digest={res['digest_count']} aligned={res['alignment']['aligned']}"
                )
            return 0 if res["healthy"] else 2

        if args.command == "trash":
            if args.trash_command == "list":
                items = list_trash(memory_home)
                if args.json:
                    _emit_json(items)
                else:
                    print(f"TRASH: {len(items)} item(s)")
                    for item in items:
                        print(
                            f"  - {item['filename']} space={item['space_id']} "
                            f"id={item['card_id']} rel={item['rel_path']} meta={item['has_meta']}"
                        )
                return 0
            res = restore_trash(memory_home, args.file, force=bool(args.force))
            target_label = (
                f"{res['space_id']}:{res['rel_path']}"
                if res.get("space_id")
                else f"{res['layer']}:{res['rel_path']}"
            )
            _log("INFO", f"Restored trash '{res['trash_file']}' -> {target_label}.")
            if args.json:
                _emit_json(res)
            else:
                print(f"RESTORED: {target_label} (id={res['card_id']}, overwrote={res['overwrote']})")
            return 0

        if args.command == "backups":
            if args.backups_command == "list":
                items = list_backups(memory_home)
                if args.json:
                    _emit_json(items)
                else:
                    print(f"BACKUPS: {len(items)} file(s)")
                    for item in items:
                        print(f"  - {item['filename']} size={item['size_bytes']} mtime={item['mtime']}")
                return 0
            res = restore_backup(
                memory_home,
                args.file,
                args.space_id,
                args.rel_path,
                target_kind=args.target_kind,
                force=bool(args.force),
            )
            target_label = (
                f"{res['space_id']}:{res['rel_path']}"
                if res.get("space_id")
                else f"{res['layer']}:{res['rel_path']}"
            )
            _log("INFO", f"Restored backup '{res['backup_file']}' -> {target_label}.")
            if args.json:
                _emit_json(res)
            else:
                print(f"RESTORED: {target_label} (id={res['card_id']}, overwrote={res['overwrote']})")
            return 0

        if args.command == "unlock":
            res = unlock_stale(memory_home, force=bool(args.force))
            _log("INFO", f"Unlock removed={len(res['removed'])} skipped_live={len(res['skipped_live'])}.")
            if args.json:
                _emit_json(res)
            else:
                print(f"UNLOCK: removed={res['removed']} skipped_live={res['skipped_live']}")
            return 0

        res = unfreeze(memory_home)
        _log("INFO", f"Unfreeze was_frozen={res['was_frozen']}.")
        if args.json:
            _emit_json(res)
        else:
            print(f"UNFREEZE: was_frozen={res['was_frozen']}")
        return 0
    except MemDockError as exc:
        _log("ERROR", f"{exc.code}: {exc.message}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
