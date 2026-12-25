"""File locking, freeze sentinel, atomic write/rollback pipeline, and MemoryWriter."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
import ctypes
from datetime import date, datetime, timezone
import json
import os
import errno
from pathlib import Path
import re
import secrets
import shutil
import time
from typing import Any

from memdock.cards import (
    L0_CLOSED_LIFECYCLES,
    L0_VALID_LIFECYCLES,
    L1_VALID_VALIDITY,
    PERSON_ID_RE,
    VALID_VISIBILITIES,
    scan_space_cards,
)
from memdock.config import VALID_PEOPLE_ACCESS, HubConfig, SpaceBinding, canonical_key
from memdock.errors import ErrorCode, MemDockError
from memdock.frontmatter import (
    compute_version,
    parse_document,
    render_new_card,
    update_frontmatter_lines,
)
from memdock.guards import run_core_guard, run_external_guard
from memdock.index import IndexBackend
from memdock.secret_scan import format_findings, scan_card_text
from memdock.security import assert_within_root

CORE_WRITABLE_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "tags",
        "lifecycle",
        "validity",
        "business_fact_as_of",
        "profile_hint",
        "parent_id",
        "visibility",
        "people",
        "body",
        "replace",
    }
)
FORBIDDEN_SYSTEM_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "space_id",
        "layer",
        "version",
        "path",
        "file_path",
        "workspace",
        "updated",
        "approved",
        "scope",
        "related_cards",
        "imported_from",
        "imported_source_hash",
    }
)

_VALID_ACTIONS: frozenset[str] = frozenset({"create", "update", "delete"})
_VALID_LAYERS: frozenset[str] = frozenset({"L0", "L1", "L2"})
_SAFE_TOKEN_RE = re.compile(r"[^A-Za-z0-9._-]+")
_NOT_FOUND_MESSAGE = "Resource not found."


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")


def _safe_filename_token(value: str) -> str:
    cleaned = _SAFE_TOKEN_RE.sub("_", value).strip("._")
    return cleaned or "item"


def _frozen_sentinel_path(memory_home: Path) -> Path:
    return memory_home / "private" / "locks" / "FROZEN"


def _write_bytes_fsync(path: Path, data: bytes) -> None:
    with open(path, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _is_cross_device_error(exc: OSError) -> bool:
    return exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17


def _safe_replace_file(src: Path, dst: Path) -> None:
    """Move src to dst via os.replace, falling back to copy+fsync+replace+unlink on cross-device errors."""
    try:
        os.replace(src, dst)
        return
    except OSError as exc:
        if not _is_cross_device_error(exc):
            raise

    dst_existed = dst.exists()
    tmp_path = dst.parent / f".memdock_tmp_{secrets.token_hex(8)}.tmp"
    dst_placed = False
    try:
        with open(src, "rb") as src_fh, open(tmp_path, "wb") as dst_fh:
            shutil.copyfileobj(src_fh, dst_fh)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
        with suppress(OSError):
            shutil.copystat(src, tmp_path)
        os.replace(tmp_path, dst)
        dst_placed = True
        src.unlink()
    except Exception:
        with suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        if dst_placed and not dst_existed:
            with suppress(OSError):
                dst.unlink(missing_ok=True)
        raise


def _atomic_write_bytes(target_path: Path, data: bytes) -> None:
    tmp_path = target_path.parent / f".memdock_tmp_{secrets.token_hex(8)}.md"
    try:
        _write_bytes_fsync(tmp_path, data)
        os.replace(tmp_path, target_path)
    except Exception:
        with suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def _normalize_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _is_pid_alive(pid: int) -> bool | None:
    """Return True if alive, False if provably dead, None if indeterminate."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    if os.name == "nt":
        from ctypes import wintypes

        process_query_limited = 0x1000
        error_invalid_parameter = 87
        error_access_denied = 5
        still_active = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.OpenProcess(process_query_limited, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            if err == error_invalid_parameter:
                return False
            if err == error_access_denied:
                return True
            return None
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return None
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _is_lock_stale(lock_path: Path, stale_grace_seconds: float) -> bool:
    """Return True only when lock JSON names a provably dead PID past grace period."""
    try:
        raw = lock_path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    pid = data.get("pid")
    created_at = data.get("created_at")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if isinstance(created_at, bool) or not isinstance(created_at, (int, float)):
        return False
    age = time.time() - float(created_at)
    if age < stale_grace_seconds:
        return False
    return _is_pid_alive(pid) is False


def _try_reclaim_stale_lock(lock_path: Path, stale_grace_seconds: float) -> bool:
    """Atomically remove a dead-PID lockfile under a short-lived reclaim sentinel."""
    if not _is_lock_stale(lock_path, stale_grace_seconds):
        return False
    reclaim_path = lock_path.parent / f".{lock_path.name}.reclaim"
    try:
        rfd = os.open(os.fspath(reclaim_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
    except OSError:
        return False
    try:
        os.close(rfd)
        if _is_lock_stale(lock_path, stale_grace_seconds):
            with suppress(OSError):
                lock_path.unlink(missing_ok=True)
            return True
        return False
    finally:
        with suppress(OSError):
            reclaim_path.unlink(missing_ok=True)


class FileLock:
    """Exclusive cross-process lockfile acquired atomically with O_CREAT | O_EXCL."""

    def __init__(
        self,
        lock_path: Path,
        timeout_seconds: float = 5.0,
        poll_interval: float = 0.02,
        stale_grace_seconds: float = 0.5,
    ) -> None:
        self.lock_path = lock_path
        self.timeout_seconds = timeout_seconds
        self.poll_interval = poll_interval
        self.stale_grace_seconds = stale_grace_seconds
        self._acquired = False

    def __enter__(self) -> FileLock:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout_seconds

        while True:
            try:
                fd = os.open(
                    os.fspath(self.lock_path),
                    os.O_CREAT | os.O_EXCL | os.O_RDWR,
                )
            except FileExistsError:
                if _try_reclaim_stale_lock(self.lock_path, self.stale_grace_seconds):
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise MemDockError(
                        ErrorCode.LOCK_TIMEOUT,
                        "Timed out waiting to acquire write lock.",
                    ) from None
                time.sleep(min(self.poll_interval, remaining))
            except PermissionError:
                remaining = deadline - time.monotonic()
                if self.lock_path.exists() and remaining > 0:
                    time.sleep(min(self.poll_interval, remaining))
                    continue
                if self.lock_path.exists():
                    raise MemDockError(
                        ErrorCode.LOCK_TIMEOUT,
                        "Timed out waiting to acquire write lock.",
                    ) from None
                raise MemDockError(
                    ErrorCode.GUARD_FAILED,
                    "Failed to acquire write lock.",
                ) from None
            except OSError as exc:
                raise MemDockError(
                    ErrorCode.GUARD_FAILED,
                    "Failed to acquire write lock.",
                ) from exc
            else:
                payload = json.dumps(
                    {"pid": os.getpid(), "created_at": time.time()}
                ).encode("utf-8")
                try:
                    try:
                        os.write(fd, payload)
                    finally:
                        os.close(fd)
                except Exception:
                    with suppress(OSError):
                        self.lock_path.unlink(missing_ok=True)
                    raise
                self._acquired = True
                return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if self._acquired:
            self._acquired = False
            with suppress(OSError):
                self.lock_path.unlink(missing_ok=True)


def assert_not_frozen(memory_home: Path) -> None:
    """Raise FROZEN when the hub freeze sentinel is present."""
    if _frozen_sentinel_path(memory_home).exists():
        raise MemDockError(
            ErrorCode.FROZEN,
            "Memory hub is frozen pending manual recovery.",
        )


def write_frozen_sentinel(memory_home: Path, reason: str) -> None:
    """Persist the UTF-8 freeze sentinel without writing card body content."""
    sentinel = _frozen_sentinel_path(memory_home)
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    content = f"{_utc_timestamp()} {reason}\n".encode("utf-8")
    _write_bytes_fsync(sentinel, content)


def atomic_write_with_backup(
    memory_home: Path,
    target_path: Path,
    new_bytes: bytes,
    *,
    backup_id: str,
    old_path: Path | None = None,
    expected_orig_bytes: bytes | None = None,
    post_verify: Callable[[Path], None] | None = None,
) -> None:
    """Backup, atomically replace/move with fsync, verify, and roll back or freeze on error."""
    assert_not_frozen(memory_home)

    backups_dir = memory_home / "private" / "backups"
    target_path.parent.mkdir(parents=True, exist_ok=True)
    backups_dir.mkdir(parents=True, exist_ok=True)

    is_move = old_path is not None and canonical_key(old_path) != canonical_key(
        target_path
    )
    if is_move and target_path.exists():
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Move destination already exists; refusing to overwrite.",
        )

    orig_path: Path | None
    if old_path is not None and old_path.exists():
        orig_path = old_path
    elif target_path.exists():
        orig_path = target_path
    else:
        orig_path = None

    orig_bytes: bytes | None = None
    if orig_path is None and expected_orig_bytes is not None:
        raise MemDockError(
            ErrorCode.VERSION_CONFLICT,
            "Card version conflict; re-read the card before updating.",
        )
    if orig_path is not None:
        try:
            orig_bytes = orig_path.read_bytes()
        except OSError as exc:
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "Failed to back up original file before write.",
            ) from exc
        if expected_orig_bytes is not None and orig_bytes != expected_orig_bytes:
            raise MemDockError(
                ErrorCode.VERSION_CONFLICT,
                "Card version conflict; re-read the card before updating.",
            )
        try:
            backup_name = (
                f"{_utc_timestamp()}_{secrets.token_hex(2)}_"
                f"{_safe_filename_token(backup_id)}.md"
            )
            _write_bytes_fsync(backups_dir / backup_name, orig_bytes)
        except OSError as exc:
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "Failed to back up original file before write.",
            ) from exc

    tmp_path = target_path.parent / f".memdock_tmp_{secrets.token_hex(8)}.md"
    target_written = False
    old_removed = False
    try:
        _write_bytes_fsync(tmp_path, new_bytes)
        os.replace(tmp_path, target_path)
        target_written = True
        if is_move and old_path is not None and old_path.exists():
            old_path.unlink()
            old_removed = True
        if post_verify is not None:
            post_verify(target_path)
    except Exception as exc:
        with suppress(OSError):
            tmp_path.unlink(missing_ok=True)

        if target_written or old_removed:
            try:
                if orig_path is not None and orig_bytes is not None:
                    if is_move and old_path is not None and orig_path == old_path:
                        if old_removed or not old_path.exists():
                            _atomic_write_bytes(old_path, orig_bytes)
                        if target_written:
                            target_path.unlink(missing_ok=True)
                    else:
                        _atomic_write_bytes(orig_path, orig_bytes)
                elif target_written:
                    target_path.unlink(missing_ok=True)
            except Exception as rb_exc:
                write_frozen_sentinel(
                    memory_home,
                    f"rollback_failed: {type(rb_exc).__name__}",
                )
                raise MemDockError(
                    ErrorCode.FROZEN,
                    "Write failed and automatic rollback could not complete; hub is now frozen.",
                ) from rb_exc

        if isinstance(exc, MemDockError):
            raise
        if isinstance(exc, OSError):
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "Write operation failed and was rolled back.",
            ) from exc
        raise


def _validate_and_normalize_visibility(value: Any) -> str:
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


def _validate_people_list(value: Any) -> list[str]:
    """Validate and deduplicate a list of person IDs matching ^p_[a-f0-9]+$."""
    if not isinstance(value, list):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "people must be a list of person IDs matching '^p_[a-f0-9]+$'.",
        )
    normalized: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "people must be a list of person IDs matching '^p_[a-f0-9]+$'.",
            )
        cleaned = item.strip()
        if not PERSON_ID_RE.fullmatch(cleaned):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid person ID '{item}' in people; expected '^p_[a-f0-9]+$'.",
            )
        if cleaned not in seen:
            seen.add(cleaned)
            normalized.append(cleaned)
    return normalized


def _extract_existing_people(frontmatter: dict[str, Any]) -> set[str]:
    """Extract existing person IDs from a card's frontmatter without failing on stale values."""
    raw = frontmatter.get("people")
    existing: set[str] = set()
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, str) and item.strip():
                existing.add(item.strip())
    elif isinstance(raw, str) and raw.strip():
        existing.add(raw.strip())
    return existing


def _validate_changes_keys(
    changes: dict[str, Any] | None,
    binding: SpaceBinding,
    *,
    people_access: str = "none",
) -> None:
    if changes is None:
        return
    if not isinstance(changes, dict):
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "changes must be a mapping.",
        )
    allowed_keys = CORE_WRITABLE_FIELDS | set(binding.allowed_extra_fields)
    for key in changes:
        if not isinstance(key, str) or key in FORBIDDEN_SYSTEM_FIELDS:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Field '{key}' is a protected system field and cannot be written. "
                "System-managed fields cannot be written.",
            )
        if key not in allowed_keys:
            allowed_list = ", ".join(sorted(allowed_keys))
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Field '{key}' is not allowed for this space. "
                f"Allowed fields: {allowed_list}.",
            )
    if "visibility" in changes:
        _validate_and_normalize_visibility(changes["visibility"])
    if "people" in changes:
        if people_access == "none":
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "People access is disabled for this workspace (people_access='none').",
            )
        _validate_people_list(changes["people"])
    if "lifecycle" in changes and changes["lifecycle"] is not None:
        raw_lc = changes["lifecycle"]
        if not isinstance(raw_lc, str) or raw_lc.strip().lower() not in L0_VALID_LIFECYCLES:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"lifecycle must be one of: {', '.join(sorted(L0_VALID_LIFECYCLES))}.",
            )
    if "validity" in changes and changes["validity"] is not None:
        raw_val = changes["validity"]
        if not isinstance(raw_val, str) or raw_val.strip().lower() not in L1_VALID_VALIDITY:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"validity must be one of: {', '.join(sorted(L1_VALID_VALIDITY))}.",
            )


def _require_non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"{name} must be a non-empty string.",
        )
    return value.strip()


class MemoryWriter:
    """Space-scoped, locked, guarded, and rollback-safe card writer."""

    def __init__(
        self,
        config: HubConfig,
        index: IndexBackend,
        *,
        host_approval_verified: bool = False,
        lock_timeout_seconds: float = 5.0,
    ) -> None:
        self.config = config
        self.index = index
        self.host_approval_verified = host_approval_verified
        self.lock_timeout_seconds = lock_timeout_seconds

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

    def _verify_card(
        self,
        binding: SpaceBinding,
        space_root: Path,
        card_path: Path,
        action: str,
    ) -> None:
        if action != "delete":
            self._assert_no_secrets(card_path.read_bytes())
        run_core_guard(binding.space_id, space_root, card_path, self.config.memory_home)
        run_external_guard(binding, space_root, card_path, action)

    def _generate_unique_id(self, space_id: str, space_root: Path) -> str:
        existing_ids = {
            card.id
            for card in scan_space_cards(
                self.config.memory_home, space_id, space_root=space_root
            )
            if card.id
        }
        candidate = f"m_{secrets.token_hex(4)}"
        while candidate in existing_ids:
            candidate = f"m_{secrets.token_hex(4)}"
        return candidate

    def _validate_newly_added_people(
        self,
        normalized_people: list[str],
        existing_people: set[str],
    ) -> None:
        newly_added = [pid for pid in normalized_people if pid not in existing_people]
        if not newly_added:
            return
        # Lazy import avoids top-level circular dependency with people.py.
        from memdock.people import PeopleStore

        people_store = PeopleStore(self.config)
        for pid in newly_added:
            if people_store.resolve(pid) is None:
                raise MemDockError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Referenced person not found: '{pid}'.",
                )

    def write_card(
        self,
        space_id: str,
        action: str,
        *,
        layer: str | None = None,
        card_id: str | None = None,
        base_version: str | None = None,
        changes: dict[str, Any] | None = None,
        summary: str = "",
        evidence: str = "",
        people_access: str = "none",
    ) -> dict[str, Any]:
        """Create, update, or soft-delete (trash) a card inside the bound space."""
        if action not in _VALID_ACTIONS:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "action must be one of create, update, or delete.",
            )
        if people_access not in VALID_PEOPLE_ACCESS:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid people_access: {people_access!r}.",
            )
        _require_non_empty_str(summary, "summary")
        _require_non_empty_str(evidence, "evidence")

        binding = self.config.get_space_binding(space_id)
        if not self.config.is_space_writable(space_id):
            raise MemDockError(
                ErrorCode.READ_ONLY,
                "Writes are disabled for this space.",
            )
        if not self.host_approval_verified:
            raise MemDockError(
                ErrorCode.APPROVAL_UNVERIFIED,
                "Host write approval has not been verified.",
            )
        assert_not_frozen(self.config.memory_home)

        lock_path = self.config.memory_home / "private" / "locks" / f"space_{space_id}.lock"
        space_root = self.config.resolve_space_root(space_id)

        with FileLock(lock_path, timeout_seconds=self.lock_timeout_seconds):
            assert_not_frozen(self.config.memory_home)
            _validate_changes_keys(changes, binding, people_access=people_access)

            if action == "create":
                return self._handle_create(binding, space_root, layer, card_id, base_version, changes)
            if action == "update":
                return self._handle_update(binding, space_root, card_id, base_version, changes)
            return self._handle_delete(binding, space_root, card_id, base_version, changes)

    def _handle_create(
        self,
        binding: SpaceBinding,
        space_root: Path,
        layer: str | None,
        card_id: str | None,
        base_version: str | None,
        changes: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if layer not in _VALID_LAYERS:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "create requires layer to be one of L0, L1, or L2.",
            )
        if card_id is not None or base_version is not None:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "create must not specify card_id or base_version.",
            )
        if not isinstance(changes, dict) or "replace" in changes:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "create requires changes mapping without 'replace'.",
            )
        title = _require_non_empty_str(changes.get("title"), "title")

        normalized_people: list[str] | None = None
        if "people" in changes:
            normalized_people = _validate_people_list(changes["people"])
            self._validate_newly_added_people(normalized_people, set())

        raw_body = changes.get("body", "")
        if raw_body is None:
            body = ""
        elif isinstance(raw_body, str):
            body = raw_body
        else:
            raise MemDockError(ErrorCode.INVALID_ARGUMENT, "body must be a string.")

        if layer == "L0":
            target_subdir = "L0_Active" if (space_root / "L0_Active").is_dir() else "L0"
        else:
            target_subdir = layer

        new_id = self._generate_unique_id(binding.space_id, space_root)
        frontmatter: dict[str, Any] = {
            "id": new_id,
            "title": title,
            "layer": layer,
        }
        if layer == "L0":
            lifecycle_val = changes.get("lifecycle")
            frontmatter["lifecycle"] = "active" if lifecycle_val is None else lifecycle_val
        elif layer == "L1":
            validity_val = changes.get("validity")
            frontmatter["validity"] = "current" if validity_val is None else validity_val
        frontmatter["updated"] = date.today().isoformat()

        skip_keys = {"title", "body", "replace"}
        if layer == "L0":
            skip_keys.add("lifecycle")
        elif layer == "L1":
            skip_keys.add("validity")
        for key, value in changes.items():
            if key in skip_keys:
                continue
            if value is None or (key == "profile_hint" and value == ""):
                continue
            if key == "visibility":
                frontmatter[key] = _validate_and_normalize_visibility(value)
            elif key == "people":
                frontmatter[key] = normalized_people
            else:
                frontmatter[key] = value

        new_bytes = render_new_card(frontmatter, body).encode("utf-8")
        self._assert_no_secrets(new_bytes)
        target_path = space_root / target_subdir / f"{new_id}.md"
        resolved_target = assert_within_root(target_path, space_root)

        atomic_write_with_backup(
            self.config.memory_home,
            resolved_target,
            new_bytes,
            backup_id=f"{binding.space_id}_{new_id}",
            post_verify=lambda p: self._verify_card(binding, space_root, p, "create"),
        )
        self._invalidate_index(binding.space_id)
        return {
            "status": "created",
            "id": new_id,
            "layer": layer,
            "version": compute_version(new_bytes),
        }

    def _handle_update(
        self,
        binding: SpaceBinding,
        space_root: Path,
        card_id: str | None,
        base_version: str | None,
        changes: dict[str, Any] | None,
    ) -> dict[str, Any]:
        target_id = _require_non_empty_str(card_id, "card_id")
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

        card = self.index.resolve(binding.space_id, target_id)
        if card is None:
            raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)
        if card.version != expected_version:
            raise MemDockError(
                ErrorCode.VERSION_CONFLICT,
                "Card version conflict; re-read the card before updating.",
            )

        orig_bytes = card.file_path.read_bytes()
        if compute_version(orig_bytes) != expected_version:
            raise MemDockError(
                ErrorCode.VERSION_CONFLICT,
                "Card version conflict; re-read the card before updating.",
            )
        orig_text = orig_bytes.decode("utf-8")
        parsed = parse_document(orig_text)

        normalized_people: list[str] | None = None
        if "people" in changes:
            normalized_people = _validate_people_list(changes["people"])
            existing_people = _extract_existing_people(parsed.frontmatter)
            self._validate_newly_added_people(normalized_people, existing_people)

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

        meta_updates: dict[str, Any] = {}
        remove_keys: set[str] = set()
        for key, value in changes.items():
            if key in {"body", "replace"}:
                continue
            if value is None or (key == "profile_hint" and value == ""):
                remove_keys.add(key)
                continue
            if key == "title":
                meta_updates[key] = _require_non_empty_str(value, "title")
            elif key == "visibility":
                meta_updates[key] = _validate_and_normalize_visibility(value)
            elif key == "people":
                meta_updates[key] = normalized_people
            else:
                meta_updates[key] = value

        if card.layer == "L0" and (
            card.managed_dir in {"L0_Active", "L0_Closed"}
            or (space_root / "L0_Active").is_dir()
        ):
            if "lifecycle" in remove_keys:
                effective_lifecycle = ""
            elif "lifecycle" in meta_updates:
                effective_lifecycle = str(meta_updates["lifecycle"]).strip().lower()
            else:
                effective_lifecycle = (card.lifecycle or "").lower()
            dest_subdir = (
                "L0_Closed"
                if effective_lifecycle in L0_CLOSED_LIFECYCLES
                else "L0_Active"
            )
            target_path = space_root / dest_subdir / card.file_path.name
        else:
            target_path = card.file_path

        dir_changed = canonical_key(target_path) != canonical_key(card.file_path)
        candidate_bytes = update_frontmatter_lines(
            orig_text,
            meta_updates,
            new_body,
            remove_keys=remove_keys or None,
        ).encode("utf-8")

        if candidate_bytes == orig_bytes and not dir_changed:
            return {
                "status": "unchanged",
                "id": card.id,
                "layer": card.layer,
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

        resolved_target = assert_within_root(target_path, space_root)
        if dir_changed and resolved_target.exists():
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "Move destination already exists; refusing to overwrite.",
            )
        atomic_write_with_backup(
            self.config.memory_home,
            resolved_target,
            final_bytes,
            backup_id=f"{binding.space_id}_{card.id}",
            old_path=card.file_path,
            expected_orig_bytes=orig_bytes,
            post_verify=lambda p: self._verify_card(binding, space_root, p, "update"),
        )
        self._invalidate_index(binding.space_id)
        return {
            "status": "updated",
            "id": card.id,
            "layer": card.layer,
            "version": compute_version(final_bytes),
        }

    def _handle_delete(
        self,
        binding: SpaceBinding,
        space_root: Path,
        card_id: str | None,
        base_version: str | None,
        changes: dict[str, Any] | None,
    ) -> dict[str, Any]:
        target_id = _require_non_empty_str(card_id, "card_id")
        expected_version = _require_non_empty_str(base_version, "base_version")
        if changes:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "delete must not include changes.",
            )

        card = self.index.resolve(binding.space_id, target_id)
        if card is None:
            raise MemDockError(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE)
        if card.version != expected_version:
            raise MemDockError(
                ErrorCode.VERSION_CONFLICT,
                "Card version conflict; re-read the card before deleting.",
            )

        backups_dir = self.config.memory_home / "private" / "backups"
        trash_dir = self.config.memory_home / "private" / "trash"
        backups_dir.mkdir(parents=True, exist_ok=True)
        trash_dir.mkdir(parents=True, exist_ok=True)

        ts = _utc_timestamp()
        safe_space = _safe_filename_token(binding.space_id)
        safe_id = _safe_filename_token(card.id or target_id)
        backup_path = backups_dir / f"{ts}_{secrets.token_hex(2)}_{safe_space}_{safe_id}.md"
        trash_stem = f"{ts}_{safe_space}_{safe_id}"
        trash_path = trash_dir / f"{trash_stem}.md"
        meta_path = trash_dir / f"{trash_stem}.meta.json"

        try:
            orig_bytes = card.file_path.read_bytes()
        except OSError as exc:
            raise MemDockError(
                ErrorCode.GUARD_FAILED,
                "Failed to move card to recoverable trash.",
            ) from exc
        if compute_version(orig_bytes) != expected_version:
            raise MemDockError(
                ErrorCode.VERSION_CONFLICT,
                "Card version conflict; re-read the card before deleting.",
            )

        meta_bytes = json.dumps(
            {
                "space_id": binding.space_id,
                "card_id": card.id or target_id,
                "rel_path": card.rel_path,
                "layer": card.layer,
                "managed_dir": card.managed_dir,
                "version": expected_version,
                "deleted_at": ts,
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
                "Failed to move card to recoverable trash.",
            ) from exc

        if binding.guard_command is not None:
            try:
                run_external_guard(binding, space_root, trash_path, "delete")
            except Exception:
                try:
                    _safe_replace_file(trash_path, card.file_path)
                    with suppress(OSError):
                        meta_path.unlink(missing_ok=True)
                except Exception as rb_exc:
                    write_frozen_sentinel(
                        self.config.memory_home,
                        f"delete_rollback_failed: {type(rb_exc).__name__}",
                    )
                    raise MemDockError(
                        ErrorCode.FROZEN,
                        "Delete guard failed and restore could not complete; hub is now frozen.",
                    ) from rb_exc
                raise

        self._invalidate_index(binding.space_id)
        return {
            "status": "deleted",
            "id": card.id,
            "layer": card.layer,
            "recoverable": True,
        }

    def _invalidate_index(self, space_id: str) -> None:
        invalidate = getattr(self.index, "invalidate", None)
        if callable(invalidate):
            invalidate(space_id)
