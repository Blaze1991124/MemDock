"""Integration and unit tests for MemDock V1.6 features (F1-F6, H1-H2)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import json
from pathlib import Path
import subprocess
from typing import Any

import anyio
from mcp.client.session import ClientSession
from mcp.shared.memory import create_client_server_memory_streams
import mcp.types as types
import pytest

from conftest import SandboxEnv
from memdock import __version__, cli
from memdock.adapters import apply_client_adapter
from memdock.cards import (
    L0_VALID_LIFECYCLES,
    L1_VALID_VALIDITY,
    VALID_VISIBILITIES,
    build_outline,
    extract_section,
    find_private_ranges,
    strip_private_blocks,
)
from memdock.config import load_config
from memdock.errors import ErrorCode, MemDockError
from memdock.index import ScanIndexBackend
from memdock.migrate import import_markdown_directory, stage_legacy_memory
from memdock.presets import get_preset
from memdock.profile import PROFILE_ID, ProfileStore
from memdock.security import SourceTokenRegistry
from memdock.server import (
    DATA_BOUNDARY_NOTICE,
    _SERVER_VERSION,
    build_server_instructions,
    create_server,
)
from memdock.writer import MemoryWriter


def _fake_gh_token() -> str:
    return "ghp_" + ("Ab12Cd34Ef56" * 3)


def _decode_result(result: types.CallToolResult) -> dict[str, Any]:
    assert len(result.content) == 1
    block = result.content[0]
    assert isinstance(block, types.TextContent)
    return json.loads(block.text)


@asynccontextmanager
async def _in_process_session(
    server_kwargs: dict[str, Any],
) -> AsyncIterator[tuple[ClientSession, types.InitializeResult]]:
    server = create_server(**server_kwargs)
    async with create_client_server_memory_streams() as (
        (client_read, client_write),
        (server_read, server_write),
    ):
        async with anyio.create_task_group() as tg:
            tg.start_soon(
                server.run,
                server_read,
                server_write,
                server.create_initialization_options(),
                False,
            )
            async with ClientSession(client_read, client_write) as session:
                init_res = await session.initialize()
                yield session, init_res
            tg.cancel_scope.cancel()


# ---------------------------------------------------------------------------
# H2: Version consistency
# ---------------------------------------------------------------------------


def test_version_matches_package_metadata() -> None:
    assert __version__ == "0.4.0"
    assert _SERVER_VERSION == "0.4.0"


# ---------------------------------------------------------------------------
# F2 + F5: ToolAnnotations, instructions, and changes schema
# ---------------------------------------------------------------------------


def test_mcp_tool_annotations_instructions_and_changes_schema(
    sandbox_home: SandboxEnv,
) -> None:
    sandbox_home.write_config(
        [
            {
                "workspace": sandbox_home.ws_work,
                "space_id": "work",
                "read_only": False,
                "allowed_extra_fields": ["owner", "review_due"],
            }
        ],
        read_only=False,
    )

    async def _run() -> None:
        async with _in_process_session(
            {
                "memory_home": sandbox_home.memory_home,
                "explicit_workspace": sandbox_home.ws_work,
                "host_approval_verified": True,
            }
        ) as (session, init_res):
            # F5: Initialization instructions
            assert init_res.instructions is not None
            assert "space_id=work" in init_res.instructions
            assert "owner, review_due" in init_res.instructions
            assert "SECRET_DETECTED" in init_res.instructions
            assert str(sandbox_home.memory_home) not in init_res.instructions
            assert str(sandbox_home.ws_work) not in init_res.instructions

            # F2: ToolAnnotations
            listed = await session.list_tools()
            assert [t.name for t in listed.tools] == ["mem_index", "mem_read", "mem_write"]
            by_name = {t.name: t for t in listed.tools}

            for ro_name in ("mem_index", "mem_read"):
                ann = by_name[ro_name].annotations
                assert ann is not None
                assert ann.read_only_hint is True
                assert ann.destructive_hint is False
                assert ann.idempotent_hint is True
                assert ann.open_world_hint is False
                dumped = by_name[ro_name].model_dump(by_alias=True, exclude_none=True)
                assert dumped["annotations"]["readOnlyHint"] is True

            w_ann = by_name["mem_write"].annotations
            assert w_ann is not None
            assert w_ann.read_only_hint is False
            assert w_ann.destructive_hint is True
            assert w_ann.idempotent_hint is False
            assert w_ann.open_world_hint is False

            # F5: mem_write.changes schema enums match source constants
            changes_schema = by_name["mem_write"].input_schema["properties"]["changes"]
            props = changes_schema["properties"]
            assert props["lifecycle"]["enum"] == sorted(L0_VALID_LIFECYCLES)
            assert props["validity"]["enum"] == sorted(L1_VALID_VALIDITY)
            assert props["visibility"]["enum"] == sorted(VALID_VISIBILITIES)
            assert props["replace"]["required"] == ["before", "after"]
            assert changes_schema["additionalProperties"] is True

        # profile_curation mode has distinct instructions and profile schema
        async with _in_process_session(
            {
                "memory_home": sandbox_home.memory_home,
                "mode": "profile_curation",
                "allowed_spaces": ["work"],
            }
        ) as (session, init_res):
            assert init_res.instructions is not None
            assert "profile_curation" in init_res.instructions
            listed = await session.list_tools()
            w_changes = next(t for t in listed.tools if t.name == "mem_write").input_schema[
                "properties"
            ]["changes"]
            assert "add_items" in w_changes["properties"]

    anyio.run(_run)


# ---------------------------------------------------------------------------
# F3 + F4: Section line numbers & <private> blocks
# ---------------------------------------------------------------------------


def test_section_line_numbers_and_edge_cases() -> None:
    body = (
        "Preamble line 1\n"
        "Preamble line 2\n"
        "# First\n"
        "```python\n"
        "# not a heading\n"
        "```\n"
        "## Second\n"
        "Last line\n"
    )
    outline = build_outline(body)
    assert [(s.section_id, s.heading, s.start_line, s.end_line) for s in outline] == [
        ("sec_0", "Preamble", 1, 2),
        ("sec_1", "First", 3, 6),
        ("sec_2", "Second", 7, 8),
    ]
    sec1 = extract_section(body, "sec_1")
    assert (sec1.start_line, sec1.end_line) == (3, 6)

    # CRLF matches LF
    outline_crlf = build_outline(body.replace("\n", "\r\n"))
    assert [(s.start_line, s.end_line) for s in outline_crlf] == [
        (s.start_line, s.end_line) for s in outline
    ]

    # No headings
    no_h = build_outline("line a\nline b\n")
    assert [(s.start_line, s.end_line) for s in no_h] == [(1, 2)]

    # Empty body
    empty = build_outline("")
    assert [(s.start_line, s.end_line) for s in empty] == [(0, 0)]


def test_private_blocks_detection_and_stripping() -> None:
    body = (
        "Public line 1\n"
        "<private>\n"
        "Secret thought 3\n"
        "<PRIVATE>nested 4</private>\n"
        "</private>\n"
        "```\n"
        "<private>inside fence ignored</private>\n"
        "```\n"
        "</private> orphan ignored\n"
        "Inline <private>hidden</private> visible\n"
        "Unclosed <private>tail\n"
        "still hidden\n"
    )
    ranges = find_private_ranges(body)
    assert ranges == [(2, 5), (10, 12)]

    stripped = strip_private_blocks(body)
    assert "Secret thought" not in stripped
    assert "nested 4" not in stripped
    assert "hidden" not in stripped
    assert "still hidden" not in stripped
    assert "inside fence ignored" in stripped
    assert "Public line 1" in stripped
    assert "visible" in stripped
    assert "[private]" in stripped


def test_mem_read_line_numbers_private_blocks_and_index_snippet_redaction(
    sandbox_home: SandboxEnv,
) -> None:
    token = _fake_gh_token()
    card_body = (
        "# Overview\n"
        "Public summary line.\n"
        f"Legacy leaked token {token} here.\n"
        "## Personal\n"
        "<private>\n"
        "My confidential personal judgment.\n"
        "</private>\n"
    )
    sandbox_home.write_card(
        "work",
        "L1/priv_card.md",
        {
            "id": "m_priv0001",
            "title": "Decision With Private Notes",
            "layer": "L1",
            "validity": "current",
            "visibility": "shareable",
        },
        card_body,
    )

    async def _run() -> None:
        async with _in_process_session(
            {
                "memory_home": sandbox_home.memory_home,
                "explicit_workspace": sandbox_home.ws_work,
            }
        ) as (session, _init):
            # mem_index snippet must redact both <private> and legacy credentials, keeping 8 keys
            idx_res = _decode_result(await session.call_tool("mem_index", {"query": "Decision"}))
            assert len(idx_res["items"]) == 1
            entry = idx_res["items"][0]
            assert set(entry.keys()) == {
                "id",
                "layer",
                "title",
                "status_summary",
                "business_fact_as_of",
                "updated",
                "version",
                "snippet",
            }
            assert "confidential personal judgment" not in entry["snippet"]
            assert token not in entry["snippet"]
            assert "[redacted]" in entry["snippet"]

            # mem_read outline mode
            out_res = _decode_result(
                await session.call_tool("mem_read", {"id": "m_priv0001", "mode": "outline"})
            )
            assert out_res["has_private_blocks"] is True
            assert out_res["private_line_ranges"] == [[5, 7]]
            assert out_res["outline"][0]["start_line"] == 1
            assert out_res["outline"][0]["end_line"] == 3
            assert out_res["outline"][0]["has_private_blocks"] is False
            assert out_res["outline"][1]["start_line"] == 4
            assert out_res["outline"][1]["end_line"] == 7
            assert out_res["outline"][1]["has_private_blocks"] is True
            assert "<private>" in DATA_BOUNDARY_NOTICE
            assert "regardless of card visibility" in DATA_BOUNDARY_NOTICE

            # mem_read section mode
            sec_res = _decode_result(
                await session.call_tool(
                    "mem_read",
                    {"id": "m_priv0001", "mode": "section", "section": "sec_1"},
                )
            )
            assert sec_res["section"]["start_line"] == 4
            assert sec_res["section"]["end_line"] == 7
            assert sec_res["section"]["has_private_blocks"] is True

            # mem_read full mode
            full_res = _decode_result(
                await session.call_tool("mem_read", {"id": "m_priv0001", "mode": "full"})
            )
            assert full_res["line_count"] == 7
            assert full_res["has_private_blocks"] is True

    anyio.run(_run)


# ---------------------------------------------------------------------------
# F1: Secret scanning on write, profile, in_repo, and import/stage
# ---------------------------------------------------------------------------


def test_writer_rejects_secrets_before_disk_and_allows_delete(
    sandbox_home: SandboxEnv,
) -> None:
    sandbox_home.write_config(
        [
            {
                "workspace": sandbox_home.ws_work,
                "space_id": "work",
                "read_only": False,
                "allowed_extra_fields": ["owner"],
            }
        ],
        read_only=False,
    )
    cfg = load_config(sandbox_home.memory_home)
    index = ScanIndexBackend(sandbox_home.memory_home, config=cfg)
    writer = MemoryWriter(cfg, index, host_approval_verified=True)
    token = _fake_gh_token()

    # 1. create rejected before any file or backup is created
    before_files = set((sandbox_home.spaces["work"] / "L1").glob("*"))
    before_backups = set((sandbox_home.private_dir / "backups").glob("*"))
    with pytest.raises(MemDockError) as exc_info:
        writer.write_card(
            "work",
            "create",
            layer="L1",
            changes={"title": "Leaky", "body": f"token={token}\n"},
            summary="try create with secret",
            evidence="unit test",
        )
    assert exc_info.value.code == ErrorCode.SECRET_DETECTED.value
    assert token not in exc_info.value.message
    assert "github_token" in exc_info.value.message
    assert set((sandbox_home.spaces["work"] / "L1").glob("*")) == before_files
    assert set((sandbox_home.private_dir / "backups").glob("*")) == before_backups

    # 2. Pre-existing card with secret: updating unrelated field rejected with guidance;
    #    removing secret via update succeeds; deleting succeeds.
    legacy_path = sandbox_home.write_card(
        "work",
        "L1/legacy_secret.md",
        {"id": "m_legsec01", "title": "Legacy", "layer": "L1", "validity": "current"},
        f"old token {token}\n",
    )
    orig_bytes = legacy_path.read_bytes()
    card = index.resolve("work", "m_legsec01")
    assert card is not None

    with pytest.raises(MemDockError) as upd_exc:
        writer.write_card(
            "work",
            "update",
            card_id="m_legsec01",
            base_version=card.version,
            changes={"title": "Renamed"},
            summary="rename",
            evidence="unit test",
        )
    assert upd_exc.value.code == ErrorCode.SECRET_DETECTED.value
    assert "Existing card content" in upd_exc.value.message
    assert legacy_path.read_bytes() == orig_bytes

    # Delete must succeed even when card contains a secret
    del_res = writer.write_card(
        "work",
        "delete",
        card_id="m_legsec01",
        base_version=card.version,
        summary="remove leaky card",
        evidence="unit test",
    )
    assert del_res["status"] == "deleted"

    # 3. Actionable field errors (F5)
    with pytest.raises(MemDockError) as field_exc:
        writer.write_card(
            "work",
            "create",
            layer="L1",
            changes={"title": "Test", "unknown_col": "x"},
            summary="bad field",
            evidence="unit test",
        )
    assert "Allowed fields:" in field_exc.value.message
    assert "owner" in field_exc.value.message

    with pytest.raises(MemDockError) as lc_exc:
        writer.write_card(
            "work",
            "create",
            layer="L0",
            changes={"title": "Test", "lifecycle": "invalid_state"},
            summary="bad lifecycle",
            evidence="unit test",
        )
    assert "active" in lc_exc.value.message
    assert "closed" in lc_exc.value.message


def test_profile_write_rejects_secrets(sandbox_home: SandboxEnv) -> None:
    sandbox_home.write_config(read_only=False, profile_read_only=False)
    sandbox_home.write_card(
        "work",
        "L1/hint.md",
        {
            "id": "m_hint0001",
            "title": "Hint",
            "layer": "L1",
            "validity": "current",
            "profile_hint": "prefers concise",
        },
        "body\n",
    )
    cfg = load_config(sandbox_home.memory_home)
    index = ScanIndexBackend(sandbox_home.memory_home, config=cfg)
    tokens = SourceTokenRegistry()
    store = ProfileStore(cfg, index, tokens, host_approval_verified=True)
    page = store.list_curation_entries(["work"])
    cand = next(item for item in page.items if item.id != PROFILE_ID)
    cand_read = store.read_curation_candidate(["work"], cand.id)
    token = _fake_gh_token()

    with pytest.raises(MemDockError) as exc_info:
        store.write_profile(
            ["work"],
            "create",
            changes={
                "add_items": [
                    {
                        "text": f"My token is {token}",
                        "sources": [
                            {
                                "source_token": cand_read["source_token"],
                                "source_version": cand_read["source_version"],
                            }
                        ],
                    },
                ]
            },
            summary="add leaky profile item",
            evidence="unit test",
        )
    assert exc_info.value.code == ErrorCode.SECRET_DETECTED.value
    assert token not in exc_info.value.message


def test_mcp_mem_write_and_in_repo_reject_secrets(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    home = tmp_path / "home"
    code = cli.main(
        [
            "init",
            "--workspace",
            str(ws),
            "--space-id",
            "repo",
            "--memory-home",
            str(home),
            "--storage",
            "in-repo",
            "--client",
            "codex",
            "--json",
        ]
    )
    assert code == 0
    capsys.readouterr()

    token = _fake_gh_token()
    before = sorted(p.relative_to(ws / ".memdock").as_posix() for p in (ws / ".memdock").rglob("*"))

    async def _run() -> None:
        async with _in_process_session(
            {
                "memory_home": home,
                "explicit_workspace": ws,
                "host_approval_verified": True,
            }
        ) as (session, _init):
            res = await session.call_tool(
                "mem_write",
                {
                    "action": "create",
                    "layer": "L1",
                    "changes": {"title": "Secrets", "body": f"PAT: {token}\n"},
                    "summary": "try write secret",
                    "evidence": "unit test",
                },
            )
            assert res.is_error is True
            payload = _decode_result(res)
            assert payload["error"]["code"] == ErrorCode.SECRET_DETECTED.value
            assert token not in payload["error"]["message"]

    anyio.run(_run)
    after = sorted(p.relative_to(ws / ".memdock").as_posix() for p in (ws / ".memdock").rglob("*"))
    assert after == before


def test_import_and_stage_skip_secrets_by_default_and_allow_with_flag(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    token = _fake_gh_token()
    src = tmp_path / "notes"
    src.mkdir()
    (src / "clean.md").write_text("# Clean\nAll good.\n", encoding="utf-8")
    (src / "leaky.md").write_text(f"# Leaky\ntoken={token}\n", encoding="utf-8")

    home = tmp_path / "memory_home"
    target = home / "spaces" / "demo"

    # Dry-run skips leaky.md and reports finding without echoing token
    dry = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="demo",
        dry_run=True,
    )
    err_out = capsys.readouterr().err
    assert dry["imported_count"] == 1
    assert dry["skipped_secrets"] == 1
    assert len(dry["secret_findings"]) == 1
    assert dry["secret_findings"][0]["source"] == "leaky.md"
    assert token not in err_out
    assert "[WARN]" in err_out

    # Real import skips leaky.md
    applied = import_markdown_directory(
        source_dir=src,
        target_space_root=target,
        memory_home=home,
        space_id="demo",
        dry_run=False,
    )
    assert applied["imported_count"] == 1
    assert applied["skipped_secrets"] == 1

    # With allow_secrets=True into a fresh target, imports both with warning
    target2 = home / "spaces" / "demo2"
    allowed = import_markdown_directory(
        source_dir=src,
        target_space_root=target2,
        memory_home=home,
        space_id="demo2",
        dry_run=False,
        allow_secrets=True,
    )
    assert allowed["imported_count"] == 2
    assert allowed["skipped_secrets"] == 0
    assert allowed["allowed_secret_files"] == ["leaky.md"]

    # Legacy stage path
    legacy_src = tmp_path / "legacy_src"
    (legacy_src / "L1").mkdir(parents=True)
    (legacy_src / "L1" / "ok.md").write_text(
        "---\ntitle: OK\nlayer: L1\nvalidity: current\n---\nclean\n", encoding="utf-8"
    )
    (legacy_src / "L1" / "bad.md").write_text(
        f"---\ntitle: Bad\nlayer: L1\nvalidity: current\n---\n{token}\n", encoding="utf-8"
    )
    stage_target = tmp_path / "staged_space"
    staged = stage_legacy_memory(legacy_src, stage_target, space_id="work")
    assert staged["staged_card_count"] == 1
    assert staged["skipped_secrets"] == 1
    assert staged["verified"] is True


# ---------------------------------------------------------------------------
# F5: Rules authoring conventions + Cursor single alwaysApply
# ---------------------------------------------------------------------------


def test_cursor_rules_has_authoring_conventions_and_single_always_apply(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    home = tmp_path / "home"
    apply_client_adapter(
        client="cursor",
        workspace=ws,
        memory_home=home,
        space_id="demo",
        server_name="memdock-demo",
        write_policy="ask_delete_only",
        read_only=False,
        storage_mode="external",
        memory_subdir=None,
        preset=get_preset("general"),
        git_exclude=False,
    )
    mdc = (ws / ".cursor" / "rules" / "memdock.mdc").read_text(encoding="utf-8")
    assert mdc.count("alwaysApply: true") == 1
    assert "Card Authoring Conventions" in mdc
    assert "SECRET_DETECTED" in mdc
    assert "<private>" in mdc

    apply_client_adapter(
        client="cursor",
        workspace=ws,
        memory_home=home,
        space_id="demo",
        server_name="memdock-demo",
        write_policy="ask_delete_only",
        read_only=False,
        storage_mode="external",
        memory_subdir=None,
        preset=get_preset("general"),
        git_exclude=False,
        lang="zh",
    )
    mdc_zh = (ws / ".cursor" / "rules" / "memdock.mdc").read_text(encoding="utf-8")
    assert mdc_zh.count("alwaysApply: true") == 1
    assert "写卡规范" in mdc_zh
    assert "SECRET_DETECTED" in mdc_zh
    assert "<private>" in mdc_zh


# ---------------------------------------------------------------------------
# F6: Zero-config memdock init
# ---------------------------------------------------------------------------


def test_zero_config_init_git_root_slug_detection_idempotency_and_dry_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "My Cool Repo!"
    sub = repo / "src" / "pkg"
    sub.mkdir(parents=True)
    (repo / ".git").mkdir()
    home = tmp_path / "memory_home"

    monkeypatch.chdir(sub)
    monkeypatch.delenv("MEMDOCK_CLIENT", raising=False)

    # 1. No client markers -> exit code 3 + needs_client JSON
    code = cli.main(["init", "--memory-home", str(home), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 3
    assert payload["status"] == "needs_client"
    assert payload["space_id"] == "my-cool-repo"
    assert str(home) not in json.dumps(payload)

    # 2. Add two client markers -> auto-detects both; dry-run writes nothing
    (repo / ".codex").mkdir()
    (repo / ".cursor").mkdir()

    code = cli.main(["init", "--memory-home", str(home), "--dry-run", "--json"])
    dry = json.loads(capsys.readouterr().out)
    assert code == 0
    assert dry["status"] == "dry_run"
    assert dry["clients"] == ["codex", "cursor"]
    assert not (home / "config.toml").exists()
    assert not (repo / ".codex" / "config.toml").exists()

    # 3. Actual zero-config init binds Git root and configures both clients
    code = cli.main(["init", "--memory-home", str(home), "--json"])
    res = json.loads(capsys.readouterr().out)
    assert code == 0
    assert res["status"] == "bound"
    assert res["space_id"] == "my-cool-repo"
    assert res["clients"] == ["codex", "cursor"]
    assert res["verify_command"] == "memdock doctor --json"
    assert (repo / ".codex" / "config.toml").is_file()
    assert (repo / ".cursor" / "mcp.json").is_file()
    # Both clients' ignore entries must survive in .git/info/exclude
    exclude_path = repo / ".git" / "info" / "exclude"
    assert exclude_path.is_file()
    exclude_text = exclude_path.read_text(encoding="utf-8")
    for pat in (
        ".codex/config.toml",
        ".codex/memdock-rules.md",
        ".cursor/mcp.json",
        ".cursor/rules/memdock.mdc",
    ):
        assert pat in exclude_text
    # config.toml persists full client list and doctor verifies all clients
    import tomllib

    cfg_data = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    assert cfg_data["bindings"][0]["clients"] == ["codex", "cursor"]
    # Relative paths only, no memory_home absolute path leaked
    assert all(not Path(p).is_absolute() for p in res["files_written"])
    assert str(home) not in json.dumps(res)

    # 4. Repeat init is idempotent (already_bound, exit 0)
    codex_before = (repo / ".codex" / "config.toml").read_bytes()
    code = cli.main(["init", "--memory-home", str(home), "--json"])
    again = json.loads(capsys.readouterr().out)
    assert code == 0
    assert again["status"] == "already_bound"
    assert again["files_written"] == []
    assert (repo / ".codex" / "config.toml").read_bytes() == codex_before


def test_init_link_rules_idempotent_and_ephemeral_python_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = tmp_path / "中文目录"
    ws.mkdir()
    (ws / ".codex").mkdir()
    (ws / "AGENTS.md").write_text("# Project Agents\nKeep this.\n", encoding="utf-8")
    home = tmp_path / "memory_home"

    # Ephemeral uv cache python rejected unless --allow-ephemeral
    fake_ephemeral = tmp_path / "uv" / "cache" / "archive-v0" / "abc" / "python.exe"
    monkeypatch.setattr(cli, "resolve_python_executable", lambda *a, **k: fake_ephemeral)
    code = cli.main(["init", "--workspace", str(ws), "--memory-home", str(home), "--json"])
    assert code != 0
    err = capsys.readouterr().err
    assert "uv tool install" in err

    # Restore real python and test --link-rules + non-ASCII directory slug fallback
    monkeypatch.undo()
    code = cli.main(
        ["init", "--workspace", str(ws), "--memory-home", str(home), "--link-rules", "--json"]
    )
    res = json.loads(capsys.readouterr().out)
    assert code == 0
    assert res["space_id"] == "project"
    agents_text = (ws / "AGENTS.md").read_text(encoding="utf-8")
    assert "Keep this." in agents_text
    assert agents_text.count("<!-- memdock:begin -->") == 1
    assert ".codex/memdock-rules.md" in agents_text

    # Re-running with --allow-update --link-rules replaces block idempotently
    code = cli.main(
        [
            "init",
            "--workspace",
            str(ws),
            "--memory-home",
            str(home),
            "--allow-update",
            "--link-rules",
            "--json",
        ]
    )
    assert code == 0
    capsys.readouterr()
    agents_text2 = (ws / "AGENTS.md").read_text(encoding="utf-8")
    assert agents_text2.count("<!-- memdock:begin -->") == 1
    assert "Keep this." in agents_text2
