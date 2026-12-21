"""Unified `memdock` CLI entrypoint delegating across init, bind, admin, import, serve, and bench."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from memdock import admin as admin_mod
from memdock import benchmark as benchmark_mod
from memdock import bind as bind_mod
from memdock import server as server_mod
from memdock.bind import bind_workspace
from memdock.config import VALID_CLIENTS, load_config, resolve_memory_home
from memdock.errors import ErrorCode, MemDockError
from memdock.migrate import import_markdown_directory, stage_legacy_memory
from memdock.presets import PRESETS

_VALID_WRITE_POLICIES = ("ask_delete_only", "ask_all", "auto")
_BIND_DELEGATED = frozenset({"bind", "curate", "verify"})
_ADMIN_DELEGATED = frozenset({"doctor", "trash", "backups", "unlock", "unfreeze"})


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
    parser.add_argument("--workspace", required=True, type=Path, help="Workspace directory to bind.")
    parser.add_argument("--space-id", required=True, help="Target space identifier.")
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
        choices=tuple(sorted(VALID_CLIENTS)),
        default="generic",
        help="Target MCP client adapter (default: generic).",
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
        description="Import legacy, Markdown, or Obsidian notes into a MemDock space.",
    )
    parser.add_argument(
        "--from",
        dest="import_from",
        choices=("legacy", "markdown", "obsidian"),
        required=True,
        help="Source format: legacy, markdown, or obsidian.",
    )
    parser.add_argument(
        "--source",
        required=True,
        type=Path,
        help="Source directory to import from (strictly read-only).",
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
        help="Target space identifier (required for markdown/obsidian; default 'work' for legacy).",
    )
    parser.add_argument(
        "--target-layer",
        choices=("L1", "L2"),
        default="L1",
        help="Destination layer for markdown/obsidian imports (default: L1).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned import without writing any files.",
    )
    parser.add_argument("--json", action="store_true", help="Emit import report as JSON.")
    return parser


def _build_top_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memdock",
        description="MemDock — Local-first MCP personal memory hub and context overlay for AI agents.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="Initialize a workspace binding with out-of-the-box defaults.")
    sub.add_parser("bind", help="Deterministically bind a workspace (legacy-compatible defaults).")
    sub.add_parser("curate", help="Configure a dedicated profile_curation workspace.")
    sub.add_parser("verify", help="Verify all workspace bindings and client configs are aligned.")
    sub.add_parser("doctor", help="Check config, freeze state, locks, counts, and alignment.")
    sub.add_parser("trash", help="Inspect or restore soft-deleted cards in private/trash/.")
    sub.add_parser("backups", help="Inspect or restore pre-write backups in private/backups/.")
    sub.add_parser("unlock", help="Remove stale dead-PID lockfiles in private/locks/.")
    sub.add_parser("unfreeze", help="Remove private/locks/FROZEN sentinel.")
    sub.add_parser("import", help="Import legacy, Markdown, or Obsidian notes into a space.")
    sub.add_parser("serve", help="Run the MemDock MCP stdio server.")
    sub.add_parser("bench", help="Run synthetic scan and search benchmarks.")
    return parser


def _handle_init(rest: list[str]) -> int:
    parser = _build_init_parser()
    args = parser.parse_args(rest)
    mem_home = resolve_memory_home(args.memory_home)
    norm_storage = "in_repo" if args.storage == "in-repo" else args.storage
    memory_subdir = args.memory_subdir
    if norm_storage == "in_repo" and memory_subdir is None:
        memory_subdir = ".memdock"

    res = bind_workspace(
        memory_home=mem_home,
        workspace=args.workspace,
        space_id=args.space_id,
        read_only=(args.read_only == "true"),
        write_policy=args.write_policy,
        allow_update=bool(args.allow_update),
        storage_mode=norm_storage,
        memory_subdir=memory_subdir,
        preset=args.preset,
        client=args.client,
        git_exclude=False if args.no_git_exclude else None,
        with_l0_guard=bool(args.with_l0_guard),
        output_path=args.output,
    )
    _log(
        "INFO",
        f"Initialized space '{res['space_id']}' "
        f"(client={res['client']}, storage={res['storage_mode']}, "
        f"read_only={res['read_only']}, write_policy={res['write_policy']}).",
    )
    if args.json:
        _emit_json(res)
    else:
        lines = [
            f"INITIALIZED: {res['space_id']} -> {res['server_name']} "
            f"(client={res['client']}, storage={res['storage_mode']}, "
            f"read_only={res['read_only']}, write_policy={res['write_policy']})",
            f"SPACE_ROOT: {res['space_root']}",
            "SAFETY: Every write creates a pre-write snapshot in private/backups/ and deletes move to private/trash/ (recoverable via `memdock backups` / `memdock trash`).",
        ]
        for note in res.get("notes", []):
            lines.append(f"NOTE: {note}")
        if res.get("snippet"):
            lines.append(str(res["snippet"]).rstrip("\n"))
        _emit_text("\n".join(lines) + "\n")
    return 0


def _handle_import(rest: list[str]) -> int:
    parser = _build_import_parser()
    args = parser.parse_args(rest)
    mem_home = resolve_memory_home(args.memory_home)

    if args.import_from == "legacy":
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
        )
        _log(
            "INFO",
            f"Legacy import complete (dry_run={report['dry_run']}): "
            f"staged={report['staged_card_count']}, verified={report['verified']}.",
        )
    else:
        if not args.space_id:
            raise MemDockError(
                ErrorCode.INVALID_ARGUMENT,
                "--space-id is required for markdown/obsidian import.",
            )
        if args.target is not None:
            target_space_root = args.target
        else:
            target_space_root = load_config(mem_home).resolve_space_root(args.space_id)
        report = import_markdown_directory(
            source_dir=args.source,
            target_space_root=target_space_root,
            memory_home=mem_home,
            space_id=args.space_id,
            target_layer=args.target_layer,
            dry_run=bool(args.dry_run),
        )
        _log(
            "INFO",
            f"{args.import_from.capitalize()} import complete (dry_run={report['dry_run']}): "
            f"imported={report['imported_count']}, skipped={report['skipped_count']}, "
            f"warnings={report['warning_count']}.",
        )

    if args.json:
        _emit_json(report)
    else:
        _emit_text("\n".join(f"{k}: {v}" for k, v in report.items()) + "\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Unified CLI entry point for `memdock`."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if not raw_argv or raw_argv[0] in {"-h", "--help"}:
        _build_top_parser().parse_args(raw_argv)
        return 0

    subcmd = raw_argv[0]
    rest = raw_argv[1:]

    if subcmd in _BIND_DELEGATED:
        return bind_mod.main([subcmd, *rest])
    if subcmd in _ADMIN_DELEGATED:
        return admin_mod.main([subcmd, *rest])
    if subcmd == "serve":
        return server_mod.main(rest)
    if subcmd == "bench":
        return benchmark_mod.main(rest)

    try:
        if subcmd == "init":
            return _handle_init(rest)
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
