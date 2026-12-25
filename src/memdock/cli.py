"""Unified `memdock` CLI entrypoint delegating across init, bind, admin, import, serve, and bench."""

from __future__ import annotations

import argparse
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib
from typing import Any

from memdock import __version__
from memdock import admin as admin_mod
from memdock import benchmark as benchmark_mod
from memdock import bind as bind_mod
from memdock import overview as overview_mod
from memdock import server as server_mod
from memdock.adapters import (
    VALID_LANGS,
    default_server_name,
    resolve_python_executable,
)
from memdock.bind import (
    attach_hub_to_workspace,
    bind_hub_workspace,
    bind_workspace,
    build_hub_global_snippet,
)
from memdock.config import (
    RESERVED_NEW_SPACE_IDS,
    VALID_CLIENTS,
    VALID_PEOPLE_ACCESS,
    canonical_key,
    canonical_path,
    load_config,
    resolve_memory_home,
)
from memdock.errors import ErrorCode, MemDockError
from memdock.importers import (
    import_json_source,
    import_memory_file,
    import_notion_directory,
    import_people_source,
)
from memdock.migrate import import_markdown_directory, stage_legacy_memory
from memdock.presets import PRESETS

_VALID_WRITE_POLICIES = ("ask_delete_only", "ask_all", "auto")
_BIND_DELEGATED = frozenset({"bind", "curate", "verify"})
_ADMIN_DELEGATED = frozenset({"doctor", "trash", "backups", "unlock", "unfreeze"})
_SLUG_INVALID_RE = re.compile(r"[^a-z0-9_-]+")
_SLUG_DASHES_RE = re.compile(r"-{2,}")
_LINK_BEGIN = "<!-- memdock:begin -->"
_LINK_END = "<!-- memdock:end -->"
_EXIT_NEEDS_CLIENT = 3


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


def _build_init_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memdock init",
        description="Initialize a MemDock space binding with out-of-the-box defaults.",
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Workspace directory to bind (default: Git root or current directory).",
    )
    parser.add_argument(
        "--space-id",
        default=None,
        help="Target space identifier (default: derived from workspace directory name).",
    )
    parser.add_argument(
        "--memory-home",
        type=Path,
        default=None,
        help="Memory Hub home directory (defaults via MEMDOCK_HOME / MEMORY_HOME / ~/.memdock).",
    )
    parser.add_argument(
        "--storage",
        choices=("external", "in-repo", "in_repo"),
        default="external",
        help="Storage mode: external (default) or in-repo.",
    )
    parser.add_argument(
        "--memory-subdir",
        default=None,
        help="Relative memory directory inside workspace for in-repo mode (default: .memdock).",
    )
    parser.add_argument(
        "--preset",
        choices=tuple(PRESETS.keys()),
        default="general",
        help="Built-in space preset (default: general).",
    )
    parser.add_argument(
        "--client",
        default=None,
        help=(
            "Target MCP client adapter(s), comma-separated or 'auto' "
            f"(valid: {', '.join(sorted(VALID_CLIENTS))})."
        ),
    )
    parser.add_argument(
        "--write-policy",
        choices=_VALID_WRITE_POLICIES,
        default="ask_delete_only",
        help="Write approval policy (default: ask_delete_only).",
    )
    parser.add_argument(
        "--read-only",
        choices=("true", "false"),
        default="false",
        help="Start space in read-only mode (default: false).",
    )
    parser.add_argument(
        "--people-access",
        choices=tuple(sorted(VALID_PEOPLE_ACCESS)),
        default=None,
        help="People store access for this workspace: none (default), read_only, or read_write.",
    )
    parser.add_argument(
        "--lang",
        choices=VALID_LANGS,
        default="en",
        help="Language for generated workspace rule files (default: en).",
    )
    parser.add_argument(
        "--with-l0-guard",
        action="store_true",
        help="Install and enable the bundled work_l0_guard.py for this space.",
    )
    parser.add_argument(
        "--no-git-exclude",
        action="store_true",
        help="Skip updating .git/info/exclude.",
    )
    parser.add_argument(
        "--allow-update",
        action="store_true",
        help="Allow updating an existing binding.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned binding and files without writing anything.",
    )
    parser.add_argument(
        "--link-rules",
        action="store_true",
        help="Append an idempotent rule reference block into AGENTS.md / CLAUDE.md.",
    )
    parser.add_argument(
        "--allow-ephemeral",
        action="store_true",
        help="Allow binding even when running from an ephemeral uvx/cache Python environment.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional output file path for generated client JSON snippet.",
    )
    parser.add_argument("--json", action="store_true", help="Emit result as JSON.")
    return parser


def _build_import_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memdock import",
        description=(
            "Import legacy, Markdown, Obsidian, Notion, JSON, memory-file, "
            "or people notes into MemDock."
        ),
    )
    parser.add_argument(
        "--from",
        dest="import_from",
        choices=(
            "legacy",
            "markdown",
            "obsidian",
            "notion",
            "json",
            "memory-file",
            "people-markdown",
            "people-csv",
        ),
        required=True,
        help=(
            "Source format: legacy, markdown, obsidian, notion, json, "
            "memory-file, people-markdown, or people-csv."
        ),
    )
    parser.add_argument(
        "--source",
        required=True,
        type=Path,
        help="Source file or directory to import from (strictly read-only).",
    )
    parser.add_argument(
        "--target",
        type=Path,
        default=None,
        help="Optional target space directory (defaults to resolving space-id from config.toml).",
    )
    parser.add_argument(
        "--memory-home",
        type=Path,
        default=None,
        help="Memory Hub home directory (defaults via MEMDOCK_HOME / MEMORY_HOME / ~/.memdock).",
    )
    parser.add_argument(
        "--space-id",
        default=None,
        help=(
            "Target space identifier (required for business formats; "
            "default 'work' for legacy; disallowed for people formats)."
        ),
    )
    parser.add_argument(
        "--target-layer",
        choices=("L1", "L2"),
        default="L1",
        help="Destination layer for business imports (default: L1).",
    )
    parser.add_argument(
        "--link-people",
        action="store_true",
        help="Auto-link unambiguous [[Name]]/[[Alias]] mentions to existing people IDs.",
    )
    parser.add_argument(
        "--update-existing",
        action="store_true",
        help="Update previously imported cards in place when source content changed.",
    )
    parser.add_argument(
        "--split-level",
        type=int,
        choices=(1, 2),
        default=None,
        help="Heading split level (1 or 2) for --from memory-file imports.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned import without writing any files.",
    )
    parser.add_argument(
        "--allow-secrets",
        action="store_true",
        help="Allow importing files that match potential credential patterns (still emits warnings).",
    )
    parser.add_argument("--json", action="store_true", help="Emit import report as JSON.")
    return parser


def _build_top_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memdock",
        description="MemDock — Local-first MCP personal memory hub and context overlay for AI agents.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="Initialize a workspace binding with out-of-the-box defaults.")
    sub.add_parser("bind", help="Deterministically bind a workspace (legacy-compatible defaults).")
    sub.add_parser("hub", help="Configure personal Hub mode (standalone, --attach, or --global-snippet).")
    sub.add_parser("curate", help="Configure a dedicated profile_curation workspace.")
    sub.add_parser("verify", help="Verify all workspace bindings and client configs are aligned.")
    sub.add_parser("doctor", help="Check config, freeze state, locks, counts, and alignment.")
    sub.add_parser("overview", help="Summarize spaces, people, and digests (optionally write user/catalog.md).")
    sub.add_parser("dream-audit", help="Run a strictly read-only offline audit for recent changes and link health.")
    sub.add_parser("trash", help="Inspect or restore soft-deleted cards in private/trash/.")
    sub.add_parser("backups", help="Inspect or restore pre-write backups in private/backups/.")
    sub.add_parser("unlock", help="Remove stale dead-PID lockfiles in private/locks/.")
    sub.add_parser("unfreeze", help="Remove private/locks/FROZEN sentinel.")
    sub.add_parser(
        "import",
        help="Import legacy, Markdown, Obsidian, Notion, JSON, memory-file, or people notes.",
    )
    sub.add_parser("serve", help="Run the MemDock MCP stdio server.")
    sub.add_parser("bench", help="Run synthetic scan and search benchmarks.")
    return parser


def _find_git_root(start: Path) -> Path | None:
    cur = canonical_path(start)
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _resolve_default_workspace(raw_workspace: Path | None) -> Path:
    if raw_workspace is not None:
        return raw_workspace
    cwd = Path.cwd()
    return _find_git_root(cwd) or cwd


def _load_existing_bindings(memory_home: Path) -> list[dict[str, Any]]:
    cfg_path = canonical_path(memory_home) / "config.toml"
    if not cfg_path.is_file():
        return []
    try:
        data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return []
    raw = data.get("bindings")
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw if isinstance(item, dict)]


def _derive_space_id(workspace: Path, existing_bindings: list[dict[str, Any]]) -> str:
    ws_canon = canonical_path(workspace)
    ws_key = canonical_key(ws_canon)
    used_ids: set[str] = set(RESERVED_NEW_SPACE_IDS)
    for binding in existing_bindings:
        b_ws = binding.get("workspace")
        b_sid = binding.get("space_id")
        if isinstance(b_sid, str) and b_sid.strip():
            used_ids.add(b_sid.strip().lower())
            if isinstance(b_ws, str) and canonical_key(Path(b_ws)) == ws_key:
                return b_sid.strip()

    raw_name = ws_canon.name.lower()
    slug = _SLUG_INVALID_RE.sub("-", raw_name)
    slug = _SLUG_DASHES_RE.sub("-", slug).strip("-_")
    if not slug or not slug[0].isalnum():
        slug = "project"
    slug = slug[:64]

    if slug.lower() not in used_ids:
        return slug

    suffix = 2
    while True:
        tail = f"-{suffix}"
        candidate = f"{slug[: 64 - len(tail)]}{tail}"
        if candidate.lower() not in used_ids:
            return candidate
        suffix += 1


def _is_ephemeral_python(python_exe: Path) -> bool:
    norm = str(python_exe).replace("\\", "/").lower()
    if any(
        marker in norm
        for marker in (
            "/uv/cache/archive-v",
            "/uv/cache/builds-v",
            "/uv/cache/environments-v",
        )
    ):
        return True
    uv_cache = os.environ.get("UV_CACHE_DIR", "").strip()
    if uv_cache:
        cache_norm = str(canonical_path(Path(uv_cache))).replace("\\", "/").lower().rstrip("/")
        if norm.startswith(cache_norm + "/"):
            return True
    return False


def _parse_client_list(raw: str) -> list[str]:
    clients: list[str] = []
    for part in raw.split(","):
        token = part.strip().lower()
        if not token:
            continue
        if token not in VALID_CLIENTS:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid client '{token}'. Expected one of: {', '.join(sorted(VALID_CLIENTS))}, or 'auto'.",
            )
        if token not in clients:
            clients.append(token)
    if not clients:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Client list cannot be empty. Expected one of: {', '.join(sorted(VALID_CLIENTS))}, or 'auto'.",
        )
    return clients


def _detect_workspace_clients(workspace: Path) -> list[str]:
    detected: list[str] = []
    if (workspace / ".agents").exists():
        detected.append("antigravity")
    if (workspace / ".codex").exists():
        detected.append("codex")
    if (workspace / ".cursor").exists():
        detected.append("cursor")
    if (workspace / ".mcp.json").exists() or (workspace / "CLAUDE.md").exists():
        detected.append("claude-code")
    return detected


def _resolve_init_clients(
    raw_client: str | None,
    workspace: Path,
    *,
    explicit_legacy_args: bool,
) -> list[str]:
    if raw_client is not None and raw_client.strip().lower() != "auto":
        return _parse_client_list(raw_client)

    env_client = os.environ.get("MEMDOCK_CLIENT", "").strip()
    if env_client:
        return _parse_client_list(env_client)

    detected = _detect_workspace_clients(workspace)
    if detected:
        return detected

    if raw_client is None and explicit_legacy_args:
        return ["generic"]
    return []


def _relativize_path(path: Path, workspace: Path, memory_home: Path) -> str:
    ws_canon = canonical_path(workspace)
    mh_canon = canonical_path(memory_home)
    p_canon = canonical_path(path)
    try:
        return p_canon.relative_to(ws_canon).as_posix()
    except ValueError:
        pass
    try:
        rel_mh = p_canon.relative_to(mh_canon).as_posix()
        return f"<memory_home>/{rel_mh}"
    except ValueError:
        return p_canon.name


def _planned_client_files(client: str, space_id: str) -> list[str]:
    slug = space_id.lower()
    if client == "antigravity":
        base = f".agents/plugins/memory-hub-{slug}"
        return [
            f"{base}/plugin.json",
            f"{base}/mcp_config.json",
            f"{base}/hooks.json",
            f"{base}/hooks/mem_write_gate.py",
            f"{base}/rules/AGENTS.md",
        ]
    if client == "codex":
        return [".codex/config.toml", ".codex/memdock-rules.md"]
    if client == "claude-code":
        return [".mcp.json", ".memdock-rules.md"]
    if client == "cursor":
        return [".cursor/mcp.json", ".cursor/rules/memdock.mdc"]
    return []


def _is_git_tracked(workspace: Path, rel_posix: str) -> bool:
    if _find_git_root(workspace) is None:
        return False
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--error-unmatch", rel_posix],
            cwd=str(workspace),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _link_rules_for_clients(
    workspace: Path, clients: list[str]
) -> tuple[list[Path], list[dict[str, str]]]:
    written: list[Path] = []
    extra_steps: list[dict[str, str]] = []
    targets: list[tuple[str, str]] = []
    if "codex" in clients:
        targets.append(("AGENTS.md", ".codex/memdock-rules.md"))
    if "claude-code" in clients:
        targets.append(("CLAUDE.md", ".memdock-rules.md"))

    for target_rel, rules_rel in targets:
        target_path = workspace / target_rel
        block = (
            f"{_LINK_BEGIN}\n"
            f"For MemDock memory usage rules in this workspace, follow `{rules_rel}`.\n"
            f"{_LINK_END}\n"
        )
        if target_path.is_file():
            existing = target_path.read_text(encoding="utf-8")
            start_idx = existing.find(_LINK_BEGIN)
            end_idx = existing.find(_LINK_END)
            if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
                end_after = end_idx + len(_LINK_END)
                if end_after < len(existing) and existing[end_after] == "\n":
                    end_after += 1
                updated = existing[:start_idx] + block + existing[end_after:]
            else:
                sep = "" if (not existing or existing.endswith("\n\n")) else ("\n" if existing.endswith("\n") else "\n\n")
                updated = existing + sep + block
        else:
            updated = block
        target_path.write_text(updated, encoding="utf-8", newline="\n")
        written.append(target_path)
        if _is_git_tracked(workspace, target_rel):
            extra_steps.append(
                {
                    "id": f"git_tracked_{target_rel}",
                    "text": f"Note: {target_rel} is tracked by Git; the appended MemDock reference block will appear in git diff.",
                }
            )
    return written, extra_steps


def _build_next_steps(
    clients: list[str], *, link_rules: bool, extra_steps: list[dict[str, str]]
) -> list[dict[str, str]]:
    steps: list[dict[str, str]] = [
        {
            "id": "reload_host",
            "text": "Restart or reload MCP servers in your client so the new MemDock server becomes active.",
        }
    ]
    if not link_rules:
        if "codex" in clients:
            steps.append(
                {
                    "id": "link_rules_codex",
                    "text": "Optional: reference .codex/memdock-rules.md from AGENTS.md (core guidance is also delivered via MCP instructions).",
                }
            )
        if "claude-code" in clients:
            steps.append(
                {
                    "id": "link_rules_claude_code",
                    "text": "Optional: reference .memdock-rules.md from CLAUDE.md (core guidance is also delivered via MCP instructions).",
                }
            )
    if any(c in {"claude-desktop", "generic"} for c in clients):
        steps.append(
            {
                "id": "paste_snippet",
                "text": "Paste the generated mcpServers JSON snippet into your MCP client configuration.",
            }
        )
    steps.extend(extra_steps)
    return steps


def _handle_init(rest: list[str]) -> int:
    parser = _build_init_parser()
    args = parser.parse_args(rest)
    mem_home = resolve_memory_home(args.memory_home)
    workspace = _resolve_default_workspace(args.workspace)
    if not workspace.is_dir():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Workspace directory does not exist: {workspace}",
        )

    py_exe = resolve_python_executable()
    if not args.allow_ephemeral and _is_ephemeral_python(py_exe):
        raise MemDockError(
            ErrorCode.GUARD_FAILED,
            "Detected an ephemeral uvx/cache Python environment. "
            "Install MemDock permanently with `uv tool install git+https://github.com/littleshell112/MemDock` "
            "before running `memdock init` (or pass --allow-ephemeral to override).",
        )

    existing_bindings = _load_existing_bindings(mem_home)
    space_id = args.space_id or _derive_space_id(workspace, existing_bindings)
    norm_storage = "in_repo" if args.storage == "in-repo" else args.storage
    memory_subdir = args.memory_subdir
    if norm_storage == "in_repo" and memory_subdir is None:
        memory_subdir = ".memdock"
    read_only = args.read_only == "true"

    explicit_legacy_args = args.workspace is not None and args.space_id is not None
    clients = _resolve_init_clients(
        args.client,
        workspace,
        explicit_legacy_args=explicit_legacy_args,
    )
    if not clients:
        payload = {
            "status": "needs_client",
            "space_id": space_id,
            "candidates": sorted(VALID_CLIENTS),
            "hint": "No MCP client markers found in workspace. Re-run with --client <name> (e.g. codex, claude-code, cursor, antigravity, claude-desktop, generic).",
            "verify_command": "memdock doctor --json",
        }
        if args.json:
            _emit_json(payload)
        else:
            _emit_text(f"NEEDS_CLIENT: {payload['hint']}\n")
        return _EXIT_NEEDS_CLIENT

    primary_client = clients[0]
    ws_canon = canonical_path(workspace)
    ws_key = canonical_key(ws_canon)
    existing_match = next(
        (
            b
            for b in existing_bindings
            if isinstance(b.get("workspace"), str)
            and canonical_key(Path(b["workspace"])) == ws_key
        ),
        None,
    )

    req_people_access = (
        args.people_access
        if args.people_access is not None
        else (
            str(existing_match.get("people_access", "none"))
            if (existing_match is not None and args.allow_update)
            else "none"
        )
    )

    if args.dry_run:
        planned: list[str] = ["<memory_home>/config.toml"]
        for c in clients:
            planned.extend(_planned_client_files(c, space_id))
        if args.link_rules:
            if "codex" in clients:
                planned.append("AGENTS.md")
            if "claude-code" in clients:
                planned.append("CLAUDE.md")
        payload = {
            "status": "dry_run",
            "space_id": space_id,
            "storage_mode": norm_storage,
            "memory_subdir": memory_subdir,
            "preset": args.preset,
            "client": primary_client,
            "clients": clients,
            "people_access": req_people_access,
            "read_only": read_only,
            "write_policy": args.write_policy,
            "files_written": [],
            "planned_files": planned,
            "next_steps": _build_next_steps(
                clients, link_rules=bool(args.link_rules), extra_steps=[]
            ),
            "verify_command": "memdock doctor --json",
        }
        if args.json:
            _emit_json(payload)
        else:
            _emit_text(
                f"DRY_RUN: {space_id} (clients={','.join(clients)}, storage={norm_storage}, "
                f"planned_files={len(planned)})\n"
            )
        return 0

    # Idempotent fast-path: same workspace and identical parameters -> already_bound.
    all_client_files_present = all(
        (ws_canon / rel).is_file()
        for c in clients
        for rel in _planned_client_files(c, space_id)
    )
    existing_clients: list[str] = []
    if existing_match is not None:
        raw_existing_clients = existing_match.get("clients")
        if isinstance(raw_existing_clients, list) and raw_existing_clients:
            existing_clients = [str(c) for c in raw_existing_clients]
        else:
            existing_clients = [str(existing_match.get("client", "antigravity"))]
    if (
        existing_match is not None
        and not args.allow_update
        and not args.link_rules
        and all_client_files_present
        and str(existing_match.get("space_id", "")).lower() == space_id.lower()
        and str(existing_match.get("storage_mode", "external")) == norm_storage
        and existing_match.get("memory_subdir") == memory_subdir
        and str(existing_match.get("preset", "general")) == args.preset
        and bool(existing_match.get("read_only", True)) == read_only
        and str(existing_match.get("client", "antigravity")) == primary_client
        and existing_clients == clients
        and str(existing_match.get("people_access", "none")) == req_people_access
    ):
        payload = {
            "status": "already_bound",
            "space_id": str(existing_match["space_id"]),
            "storage_mode": norm_storage,
            "memory_subdir": memory_subdir,
            "preset": args.preset,
            "client": primary_client,
            "clients": clients,
            "people_access": str(existing_match.get("people_access", "none")),
            "server_name": default_server_name(str(existing_match["space_id"]), primary_client),
            "read_only": read_only,
            "write_policy": args.write_policy,
            "files_written": [],
            "next_steps": _build_next_steps(clients, link_rules=False, extra_steps=[]),
            "verify_command": "memdock doctor --json",
        }
        if args.json:
            _emit_json(payload)
        else:
            _emit_text(
                f"ALREADY_BOUND: {payload['space_id']} (client={primary_client}, storage={norm_storage})\n"
            )
        return 0

    res = bind_workspace(
        memory_home=mem_home,
        workspace=ws_canon,
        space_id=space_id,
        read_only=read_only,
        write_policy=args.write_policy,
        allow_update=bool(args.allow_update),
        storage_mode=norm_storage,
        memory_subdir=memory_subdir,
        preset=args.preset,
        client=primary_client,
        clients=clients,
        people_access=args.people_access,
        git_exclude=False if args.no_git_exclude else None,
        lang=args.lang,
        with_l0_guard=bool(args.with_l0_guard),
        output_path=args.output,
    )

    written_paths: list[Path] = [Path(p) for p in res.get("files_written", [])]
    notes: list[str] = list(res.get("notes", []))
    snippet = res.get("snippet")

    extra_steps: list[dict[str, str]] = []
    if args.link_rules:
        linked_paths, extra_steps = _link_rules_for_clients(ws_canon, clients)
        written_paths.extend(linked_paths)

    rel_written = [
        _relativize_path(p, ws_canon, mem_home) for p in written_paths
    ]
    next_steps = _build_next_steps(
        clients, link_rules=bool(args.link_rules), extra_steps=extra_steps
    )

    _log(
        "INFO",
        f"Initialized space '{res['space_id']}' "
        f"(clients={','.join(clients)}, storage={res['storage_mode']}, "
        f"read_only={res['read_only']}, write_policy={res['write_policy']}).",
    )

    if args.json:
        json_payload: dict[str, Any] = {
            "status": "bound",
            "space_id": res["space_id"],
            "storage_mode": res["storage_mode"],
            "memory_subdir": res["memory_subdir"],
            "preset": res["preset"],
            "client": primary_client,
            "clients": clients,
            "people_access": res["people_access"],
            "hub_clients": res.get("hub_clients", []),
            "plugin_name": res["plugin_name"],
            "server_name": res["server_name"],
            "read_only": res["read_only"],
            "global_read_only": res["global_read_only"],
            "write_policy": res["write_policy"],
            "git_exclude_updated": res["git_exclude_updated"],
            "snippet": snippet,
            "notes": notes,
            "files_written": rel_written,
            "next_steps": next_steps,
            "verify_command": "memdock doctor --json",
        }
        _emit_json(json_payload)
    else:
        lines = [
            f"INITIALIZED: {res['space_id']} -> {res['server_name']} "
            f"(clients={','.join(clients)}, storage={res['storage_mode']}, "
            f"read_only={res['read_only']}, write_policy={res['write_policy']})",
            f"SPACE_ROOT: {res['space_root']}",
            "SAFETY: Every write creates a pre-write snapshot in private/backups/ and deletes move to private/trash/ (recoverable via `memdock backups` / `memdock trash`).",
        ]
        for note in notes:
            lines.append(f"NOTE: {note}")
        for step in next_steps:
            lines.append(f"NEXT: {step['text']}")
        if snippet:
            lines.append(str(snippet).rstrip("\n"))
        _emit_text("\n".join(lines) + "\n")
    return 0


def _format_import_summary(import_from: str, report: dict[str, Any]) -> str:
    parts = [
        f"IMPORT ({import_from}):",
        f"dry_run={report['dry_run']}",
        f"imported={report['imported_count']}",
        f"updated={report.get('updated_count', 0)}",
        f"skipped_unchanged={report.get('skipped_unchanged', 0)}",
        f"changed_sources={len(report.get('changed_sources', ()))}",
        f"secrets_skipped={report.get('skipped_secrets', 0)}",
    ]
    if import_from in {"people-markdown", "people-csv"}:
        parts.extend(
            [
                f"skipped_duplicates={report.get('skipped_duplicates', 0)}",
                f"potential_duplicates={len(report.get('potential_duplicates', ()))}",
            ]
        )
    else:
        parts.extend(
            [
                f"linked_people={report.get('linked_people_count', 0)}",
                f"ambiguous_people={len(report.get('ambiguous_people_links', ()))}",
            ]
        )
    return " ".join(parts)


def _handle_import(rest: list[str]) -> int:
    parser = _build_import_parser()
    args = parser.parse_args(rest)
    mem_home = resolve_memory_home(args.memory_home)
    import_from = args.import_from

    if import_from == "legacy":
        if args.link_people or args.update_existing or args.split_level is not None:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "--link-people, --update-existing, and --split-level are not supported for "
                "--from legacy: it is a one-shot empty-target staging path "
                "(use --from markdown for incremental or linked imports).",
            )
        space_id = args.space_id or "work"
        if args.target is not None:
            target_dir = args.target
        else:
            target_dir = load_config(mem_home).resolve_space_root(space_id)
        report = stage_legacy_memory(
            args.source,
            target_dir,
            space_id=space_id,
            dry_run=bool(args.dry_run),
            allow_secrets=bool(args.allow_secrets),
        )
        _log(
            "INFO",
            f"Legacy import complete (dry_run={report['dry_run']}): "
            f"staged={report['staged_card_count']}, secrets_skipped={report.get('skipped_secrets', 0)}, "
            f"verified={report['verified']}.",
        )
    elif import_from in {"people-markdown", "people-csv"}:
        if (
            args.space_id
            or args.target is not None
            or args.link_people
            or args.split_level is not None
        ):
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"--space-id, --target, --link-people, and --split-level are not supported "
                f"for --from {import_from}: people imports write directly to <MEMORY_HOME>/people/.",
            )
        report = import_people_source(
            fmt=import_from,
            source_path=args.source,
            memory_home=mem_home,
            dry_run=bool(args.dry_run),
            allow_secrets=bool(args.allow_secrets),
            update_existing=bool(args.update_existing),
        )
        _log("INFO", _format_import_summary(import_from, report))
    else:
        if args.split_level is not None and import_from != "memory-file":
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "--split-level is only supported for --from memory-file.",
            )
        if not args.space_id:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"--space-id is required for {import_from} import.",
            )
        if args.target is not None:
            target_space_root = args.target
        else:
            target_space_root = load_config(mem_home).resolve_space_root(args.space_id)

        common_kwargs = {
            "target_space_root": target_space_root,
            "memory_home": mem_home,
            "space_id": args.space_id,
            "target_layer": args.target_layer,
            "dry_run": bool(args.dry_run),
            "allow_secrets": bool(args.allow_secrets),
            "link_people": bool(args.link_people),
            "update_existing": bool(args.update_existing),
        }
        if import_from in {"markdown", "obsidian"}:
            report = import_markdown_directory(source_dir=args.source, **common_kwargs)
        elif import_from == "notion":
            report = import_notion_directory(source_dir=args.source, **common_kwargs)
        elif import_from == "json":
            report = import_json_source(source_path=args.source, **common_kwargs)
        elif import_from == "memory-file":
            report = import_memory_file(
                source_path=args.source,
                split_level=args.split_level,
                **common_kwargs,
            )
        else:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                f"Unsupported import format: {import_from}",
            )
        _log("INFO", _format_import_summary(import_from, report))

    if args.json:
        _emit_json(report)
    elif import_from == "legacy":
        _emit_text("\n".join(f"{k}: {v}" for k, v in report.items()) + "\n")
    else:
        lines = [_format_import_summary(import_from, report)]
        target_label = report.get("target_space_root") or report.get("target_dir")
        if target_label:
            lines.append(f"target: {target_label}")
        for warn in report.get("warnings", ()):
            lines.append(f"WARNING: {warn}")
        _emit_text("\n".join(lines) + "\n")
    return 0


def _build_hub_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memdock hub",
        description="Configure MemDock personal Hub mode (standalone workspace, --attach, or --global-snippet).",
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Target workspace directory (required for standalone and --attach; forbidden for --global-snippet).",
    )
    parser.add_argument(
        "--memory-home",
        type=Path,
        default=None,
        help="Memory Hub home directory (defaults via MEMDOCK_HOME / MEMORY_HOME / ~/.memdock).",
    )
    parser.add_argument(
        "--attach",
        action="store_true",
        help="Attach a strictly read-only Hub server to an existing bound workspace.",
    )
    parser.add_argument(
        "--global-snippet",
        action="store_true",
        help="Emit a copy-paste global Hub MCP snippet and rules without modifying global configs.",
    )
    parser.add_argument(
        "--client",
        default=None,
        help=f"Target MCP client adapter ({', '.join(sorted(VALID_CLIENTS))}).",
    )
    parser.add_argument(
        "--allowed-spaces",
        default=None,
        help="Comma-separated space IDs or '*' (default: '*').",
    )
    parser.add_argument(
        "--exclude-spaces",
        default=None,
        help="Comma-separated space IDs to exclude from Hub access.",
    )
    parser.add_argument(
        "--write-policy",
        choices=("ask_all", "ask_delete_only", "auto"),
        default="ask_all",
        help="Write approval policy for standalone or writable global Hub (default: ask_all).",
    )
    parser.add_argument(
        "--hub-read-only",
        action="store_true",
        help="Keep global snippet Hub strictly read-only (default for --global-snippet).",
    )
    parser.add_argument(
        "--allow-hub-write",
        action="store_true",
        help="Emit --write-policy instead of --hub-read-only in --global-snippet mode.",
    )
    parser.add_argument(
        "--people-read-only",
        choices=("true", "false"),
        default=None,
        help="Set [people].read_only when bootstrapping config.toml (or updating with --allow-update).",
    )
    parser.add_argument(
        "--digest-read-only",
        choices=("true", "false"),
        default=None,
        help="Set [digest].read_only when bootstrapping config.toml (or updating with --allow-update).",
    )
    parser.add_argument(
        "--allow-update",
        action="store_true",
        help="Allow updating [people]/[digest] read_only flags in an existing config.toml.",
    )
    parser.add_argument(
        "--no-git-exclude",
        action="store_true",
        help="Skip updating .git/info/exclude.",
    )
    parser.add_argument(
        "--lang",
        choices=VALID_LANGS,
        default="en",
        help="Language for generated Hub rules (default: en).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned Hub configuration without writing files or config.toml.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional file path to write generated snippet (global-snippet or claude-desktop/generic).",
    )
    parser.add_argument("--json", action="store_true", help="Emit result as JSON.")
    return parser


def _split_csv_arg(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    return [item.strip() for item in raw.split(",") if item.strip()]


def _handle_hub(rest: list[str]) -> int:
    parser = _build_hub_parser()
    args = parser.parse_args(rest)

    if args.attach and args.global_snippet:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "--attach and --global-snippet are mutually exclusive.",
        )

    mem_home = resolve_memory_home(args.memory_home)
    allowed_spaces = _split_csv_arg(args.allowed_spaces)
    exclude_spaces = _split_csv_arg(args.exclude_spaces)
    people_ro = None if args.people_read_only is None else (args.people_read_only == "true")
    digest_ro = None if args.digest_read_only is None else (args.digest_read_only == "true")

    if args.global_snippet:
        if args.workspace is not None:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "--workspace cannot be used with --global-snippet.",
            )
        if args.hub_read_only and args.allow_hub_write:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "--hub-read-only and --allow-hub-write are mutually exclusive.",
            )
        hub_read_only = not bool(args.allow_hub_write)
        res = build_hub_global_snippet(
            mem_home,
            client=args.client or "generic",
            allowed_spaces=allowed_spaces,
            exclude_spaces=exclude_spaces,
            hub_read_only=hub_read_only,
            write_policy=args.write_policy,
            people_read_only=people_ro,
            digest_read_only=digest_ro,
            lang=args.lang,
            dry_run=bool(args.dry_run),
            output_path=args.output,
        )
        if args.json:
            _emit_json(res)
        else:
            lines = [
                f"HUB_GLOBAL_SNIPPET: client={res['client']} hub_read_only={res['hub_read_only']}",
                res["snippet"].rstrip("\n"),
                "",
                "--- GLOBAL RULES ---",
                res["rules"].rstrip("\n"),
                "",
            ]
            for note in res.get("security_notes", []):
                lines.append(f"SECURITY: {note}")
            _emit_text("\n".join(lines) + "\n")
        return 0

    if args.attach:
        if args.workspace is None:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "--workspace is required for `memdock hub --attach`.",
            )
        if args.allow_hub_write:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "Attached workspace Hub is always read-only; --allow-hub-write is not allowed with --attach.",
            )
        res = attach_hub_to_workspace(
            mem_home,
            args.workspace,
            client=args.client,
            allowed_spaces=allowed_spaces,
            exclude_spaces=exclude_spaces,
            git_exclude=False if args.no_git_exclude else None,
            lang=args.lang,
            dry_run=bool(args.dry_run),
        )
        if args.json:
            _emit_json(res)
        else:
            _emit_text(
                f"HUB_ATTACHED: space={res['space_id']} clients={','.join(res['hub_clients'])} "
                f"hub_read_only=True\n"
            )
        return 0

    # Standalone Hub workspace (default)
    if args.workspace is None:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "--workspace is required for standalone `memdock hub` (or use --global-snippet).",
        )
    if args.hub_read_only:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "--hub-read-only is not supported in standalone `memdock hub` mode; "
            "control write gates via --people-read-only / --digest-read-only, "
            "or use --global-snippet / --attach for read-only Hub.",
        )
    if args.allow_hub_write:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            "--allow-hub-write is only valid with --global-snippet; "
            "standalone `memdock hub` controls write gates via --people-read-only / --digest-read-only.",
        )
    res = bind_hub_workspace(
        mem_home,
        args.workspace,
        allowed_spaces=allowed_spaces,
        exclude_spaces=exclude_spaces,
        client=args.client or "antigravity",
        write_policy=args.write_policy,
        people_read_only=people_ro,
        digest_read_only=digest_ro,
        allow_update=bool(args.allow_update),
        git_exclude=False if args.no_git_exclude else None,
        lang=args.lang,
        dry_run=bool(args.dry_run),
        output_path=args.output,
    )
    if args.json:
        _emit_json(res)
    else:
        lines = [
            f"HUB_STANDALONE: server={res['server_name']} client={res['client']} "
            f"write_policy={res['write_policy']} bootstrapped={res['config_bootstrapped']}",
        ]
        for note in res.get("notes", []):
            lines.append(f"NOTE: {note}")
        if res.get("snippet"):
            lines.append(str(res["snippet"]).rstrip("\n"))
        _emit_text("\n".join(lines) + "\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Unified CLI entry point for `memdock`."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if not raw_argv or raw_argv[0] in {"-h", "--help", "-V", "--version"}:
        _build_top_parser().parse_args(raw_argv)
        return 0

    subcmd = raw_argv[0]
    rest = raw_argv[1:]

    if subcmd in _BIND_DELEGATED:
        return bind_mod.main([subcmd, *rest])
    if subcmd in _ADMIN_DELEGATED:
        return admin_mod.main([subcmd, *rest])
    if subcmd == "overview":
        return overview_mod.main_overview(rest)
    if subcmd == "dream-audit":
        return overview_mod.main_dream_audit(rest)
    if subcmd == "serve":
        return server_mod.main(rest)
    if subcmd == "bench":
        return benchmark_mod.main(rest)

    try:
        if subcmd == "init":
            return _handle_init(rest)
        if subcmd == "hub":
            return _handle_hub(rest)
        if subcmd == "import":
            return _handle_import(rest)
    except MemDockError as exc:
        _log("ERROR", f"{exc.code}: {exc.message}")
        return 1
    except OSError as exc:
        _log("ERROR", f"OS error ({type(exc).__name__}): {exc}")
        return 1

    # Fall through to top-level parser to report unknown subcommand cleanly.
    _build_top_parser().parse_args(raw_argv)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
