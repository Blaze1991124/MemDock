"""Tests for top-level user profile and curation session (Stage 3)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import time

import pytest

from memdock.config import load_config
from memdock.errors import ErrorCode, MemDockError
from memdock.index import ScanIndexBackend
from memdock.profile import PROFILE_ID, ProfileStore
from memdock.security import SourceTokenRegistry
from conftest import SandboxEnv


def _make_store(
    env: SandboxEnv,
    *,
    tokens: SourceTokenRegistry | None = None,
    host_approval_verified: bool = True,
) -> tuple[ProfileStore, SourceTokenRegistry]:
    config = load_config(env.memory_home)
    index = ScanIndexBackend(env.memory_home)
    registry = tokens if tokens is not None else SourceTokenRegistry()
    store = ProfileStore(
        config,
        index,
        registry,
        host_approval_verified=host_approval_verified,
    )
    return store, registry


def _seed_three_spaces(sandbox_home: SandboxEnv) -> dict[str, Path]:
    """Seed active profile-hint cards in work & family, plus body-only & non-hint cards."""
    paths: dict[str, Path] = {}
    paths["work_hint"] = sandbox_home.write_card(
        "work",
        "L1/work_style.md",
        {
            "id": "m_work01",
            "title": "工作沟通偏好",
            "layer": "L1",
            "validity": "current",
            "tags": ["communication", "concise"],
            "updated": "2026-04-01",
            "profile_hint": "偏好先给结论再展开细节的简洁风格",
        },
        body="SECRET_WORK_BODY_ALPHA 内部季度项目复盘细节不应出现在画像候选读取中。",
    )
    paths["work_no_hint"] = sandbox_home.write_card(
        "work",
        "L1/work_internal.md",
        {
            "id": "m_work02",
            "title": "无画像提示卡片",
            "layer": "L1",
            "validity": "current",
            "tags": ["internal"],
            "updated": "2026-04-02",
        },
        body="NO_HINT_WORK_BODY 仅限工作空间内部使用。",
    )
    paths["work_inactive"] = sandbox_home.write_card(
        "work",
        "L1/work_old.md",
        {
            "id": "m_work03",
            "title": "已过期偏好",
            "layer": "L1",
            "validity": "historical",
            "updated": "2026-01-01",
            "profile_hint": "历史上喜欢长篇报告",
        },
        body="OLD_WORK_BODY",
    )
    paths["family_hint"] = sandbox_home.write_card(
        "family",
        "L2/family_schedule.md",
        {
            "id": "m_fam001",
            "title": "家庭日程习惯",
            "layer": "L2",
            "tags": ["schedule"],
            "updated": "2026-04-03",
            "profile_hint": "周末晚上避免安排需要长时专注的任务",
        },
        body="SECRET_FAMILY_BODY_BETA 家庭私有日程安排细节。",
    )
    paths["investing_hint"] = sandbox_home.write_card(
        "investing",
        "L1/investing_pref.md",
        {
            "id": "m_inv001",
            "title": "投资分析口径",
            "layer": "L1",
            "validity": "current",
            "tags": ["finance"],
            "updated": "2026-04-04",
            "profile_hint": "风险提示需同时列出最大回撤情景",
        },
        body="SECRET_INVESTING_BODY_GAMMA 持仓细节。",
    )
    return paths


def test_curation_lists_only_authorized_profile_hints_never_bodies(
    sandbox_home: SandboxEnv,
) -> None:
    """Only active profile_hint cards in allowed_spaces appear; never bodies or paths."""
    _seed_three_spaces(sandbox_home)
    sandbox_home.write_config(read_only=True, profile_read_only=True)
    store, _ = _make_store(sandbox_home, host_approval_verified=False)

    page = store.list_curation_entries(["work"])
    assert len(page.items) == 1
    assert page.next_cursor is None
    entry = page.items[0]
    assert entry.id.startswith("tok_")
    assert entry.layer == "L1"
    assert entry.title == "工作沟通偏好"
    assert entry.snippet == "偏好先给结论再展开细节的简洁风格"
    entry_serialized = json.dumps(entry.to_dict(), ensure_ascii=False)
    for forbidden in (
        "SECRET_WORK_BODY_ALPHA",
        "SECRET_FAMILY_BODY_BETA",
        "SECRET_INVESTING_BODY_GAMMA",
        "m_work01",
        "m_work02",
        "m_work03",
        "m_fam001",
        "m_inv001",
        "work_style.md",
        "L1/",
        "family",
        "investing",
        str(sandbox_home.memory_home),
    ):
        assert forbidden not in entry_serialized

    # Query must NOT match card body text.
    body_search = store.list_curation_entries(["work"], query="SECRET_WORK_BODY_ALPHA")
    assert body_search.items == []

    # Query matches title, tags, and profile_hint.
    assert len(store.list_curation_entries(["work"], query="concise").items) == 1
    assert len(store.list_curation_entries(["work"], query="先给结论").items) == 1

    # read_curation_candidate returns only hint/title/tags/token/version, no body/path.
    cand = store.read_curation_candidate(["work"], entry.id)
    assert cand["layer"] == "profile_candidate"
    assert cand["title"] == "工作沟通偏好"
    assert cand["tags"] == ["communication", "concise"]
    assert cand["profile_hint"] == "偏好先给结论再展开细节的简洁风格"
    assert cand["source_token"].startswith("tok_")
    assert cand["source_version"].startswith("v_")
    assert "body" not in cand
    assert "rel_path" not in cand
    assert "file_path" not in cand
    cand_serialized = json.dumps(cand, ensure_ascii=False)
    assert "SECRET_WORK_BODY_ALPHA" not in cand_serialized
    assert "work_style.md" not in cand_serialized
    assert "m_work01" not in cand_serialized

    # Unauthorized space cannot resolve work token.
    with pytest.raises(MemDockError) as exc_info:
        store.read_curation_candidate(["family"], entry.id)
    assert exc_info.value.code == ErrorCode.NOT_FOUND.value

    # Unknown/forged token returns NOT_FOUND.
    with pytest.raises(MemDockError) as exc_info:
        store.read_curation_candidate(["work"], "tok_deadbeef")
    assert exc_info.value.code == ErrorCode.NOT_FOUND.value

    # Empty or unconfigured allowed_spaces fails with SPACE_UNBOUND.
    with pytest.raises(MemDockError) as exc_info:
        store.list_curation_entries([])
    assert exc_info.value.code == ErrorCode.SPACE_UNBOUND.value

    with pytest.raises(MemDockError) as exc_info:
        store.list_curation_entries(["unknown_space"])
    assert exc_info.value.code == ErrorCode.SPACE_UNBOUND.value

    # layer="profile" returns empty list before profile exists.
    assert store.list_curation_entries(["work"], layer="profile").items == []


def test_two_spaces_curate_third_space_reads_without_source_leak(
    sandbox_home: SandboxEnv,
) -> None:
    """Curating from work+family works with project spaces read-only; normal reads leak nothing."""
    _seed_three_spaces(sandbox_home)
    # Source project spaces remain read_only=True; only global + profile are writable.
    sandbox_home.write_config(
        sandbox_home.default_bindings(
            work_read_only=True,
            family_read_only=True,
            investing_read_only=True,
        ),
        read_only=False,
        profile_read_only=False,
    )
    store, _ = _make_store(sandbox_home, host_approval_verified=True)

    page = store.list_curation_entries(["work", "family"])
    assert len(page.items) == 2
    candidates = [
        store.read_curation_candidate(["work", "family"], item.id)
        for item in page.items
    ]
    by_hint = {c["profile_hint"]: c for c in candidates}
    work_cand = by_hint["偏好先给结论再展开细节的简洁风格"]
    fam_cand = by_hint["周末晚上避免安排需要长时专注的任务"]

    created = store.write_profile(
        ["work", "family"],
        "create",
        changes={
            "add_items": [
                {
                    "text": "回答优先给结论，再补充关键依据。",
                    "sources": [
                        {
                            "source_token": work_cand["source_token"],
                            "source_version": work_cand["source_version"],
                        }
                    ],
                },
                {
                    "text": "避免在周末晚间安排长时间深度任务。",
                    "sources": [
                        {
                            "source_token": fam_cand["source_token"],
                            "source_version": fam_cand["source_version"],
                        }
                    ],
                },
            ]
        },
        summary="初始化通用偏好画像",
        evidence="用户确认纳入工作与家庭两条通用偏好",
    )
    assert created["status"] == "created"
    assert created["id"] == PROFILE_ID
    assert created["layer"] == "profile"
    assert created["version"].startswith("v_")
    assert created["item_count"] == 2

    # Switch to a read-only normal session (third space `investing`, fresh registry).
    sandbox_home.write_config(read_only=True, profile_read_only=True)
    reader, _ = _make_store(sandbox_home, host_approval_verified=False)

    idx_entry = reader.get_profile_index_entry()
    assert idx_entry is not None
    assert idx_entry.id == PROFILE_ID
    assert idx_entry.layer == "profile"
    assert idx_entry.status_summary == "approved"
    assert idx_entry.business_fact_as_of is None
    assert idx_entry.version == created["version"]

    normal = reader.read_profile_for_normal_session()
    assert normal["id"] == PROFILE_ID
    assert normal["layer"] == "profile"
    assert normal["is_current"] is True
    assert normal["business_fact_as_of"] is None
    assert normal["version"] == created["version"]
    assert len(normal["items"]) == 2
    assert set(normal["items"][0].keys()) == {"item_id", "text"}
    assert normal["items"][0]["item_id"].startswith("pref_")
    assert "回答优先给结论，再补充关键依据。" in normal["content"]
    assert "避免在周末晚间安排长时间深度任务。" in normal["content"]
    assert "MEMDOCK_PROFILE_INTERNAL" not in normal["content"]

    serialized = json.dumps(normal, ensure_ascii=False)
    idx_serialized = json.dumps(idx_entry.to_dict(), ensure_ascii=False)
    for forbidden in (
        "work",
        "family",
        "m_work01",
        "m_fam001",
        "work_style.md",
        "family_schedule.md",
        "sources",
        "card_id",
        "card_version",
        "space_id",
        "SECRET_WORK_BODY_ALPHA",
        "SECRET_FAMILY_BODY_BETA",
        str(sandbox_home.memory_home),
    ):
        assert forbidden not in serialized
        assert forbidden not in idx_serialized

    # In curation listing with empty query and layer=None, user_profile appears at top.
    listed = reader.list_curation_entries(["investing"])
    assert listed.items[0].id == PROFILE_ID
    assert listed.items[0].layer == "profile"
    # With layer="profile", only user_profile is returned.
    only_profile = reader.list_curation_entries(["investing"], layer="profile")
    assert [entry.id for entry in only_profile.items] == [PROFILE_ID]


def test_partial_space_curation_preserves_unauthorized_items(
    sandbox_home: SandboxEnv,
) -> None:
    """Partial-space curation preserves family items verbatim and rejects editing/removing them."""
    _seed_three_spaces(sandbox_home)
    sandbox_home.write_config(read_only=False, profile_read_only=False)
    store, _ = _make_store(sandbox_home, host_approval_verified=True)

    page = store.list_curation_entries(["work", "family"])
    cands = {
        c["profile_hint"]: c
        for c in (
            store.read_curation_candidate(["work", "family"], e.id) for e in page.items
        )
    }
    work_cand = cands["偏好先给结论再展开细节的简洁风格"]
    fam_cand = cands["周末晚上避免安排需要长时专注的任务"]

    created = store.write_profile(
        ["work", "family"],
        "create",
        changes={
            "add_items": [
                {
                    "text": "工作偏好条目",
                    "sources": [
                        {
                            "source_token": work_cand["source_token"],
                            "source_version": work_cand["source_version"],
                        }
                    ],
                },
                {
                    "text": "家庭偏好条目",
                    "sources": [
                        {
                            "source_token": fam_cand["source_token"],
                            "source_version": fam_cand["source_version"],
                        }
                    ],
                },
            ]
        },
        summary="创建双空间画像",
        evidence="用户确认",
    )

    # New curation session authorized ONLY for `work`.
    work_store, _ = _make_store(sandbox_home, host_approval_verified=True)
    curated = work_store.read_profile_for_curation(["work"])
    items_by_text = {item["text"]: item for item in curated["items"]}
    work_item = items_by_text["工作偏好条目"]
    fam_item = items_by_text["家庭偏好条目"]

    assert work_item["editable"] is True
    assert work_item["status"] == "active"
    assert fam_item["editable"] is False
    assert fam_item["status"] == "active"
    # Unauthorized space names and card IDs must be hidden.
    fam_serialized = json.dumps(fam_item, ensure_ascii=False)
    assert "family" not in fam_serialized
    assert "m_fam001" not in fam_serialized

    # Re-fetch fresh work candidate token in work_store.
    work_page = work_store.list_curation_entries(["work"], layer="L1")
    work_cand2 = work_store.read_curation_candidate(["work"], work_page.items[0].id)

    # Attempt to update family item -> rejected.
    with pytest.raises(MemDockError) as exc_info:
        work_store.write_profile(
            ["work"],
            "update",
            base_version=created["version"],
            changes={
                "update_items": [
                    {
                        "item_id": fam_item["item_id"],
                        "text": "试图越权修改家庭条目",
                        "sources": [
                            {
                                "source_token": work_cand2["source_token"],
                                "source_version": work_cand2["source_version"],
                            }
                        ],
                    }
                ]
            },
            summary="越权更新测试",
            evidence="不应成功",
        )
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT.value

    # Attempt to remove family item -> rejected.
    with pytest.raises(MemDockError) as exc_info:
        work_store.write_profile(
            ["work"],
            "update",
            base_version=created["version"],
            changes={"remove_item_ids": [fam_item["item_id"]]},
            summary="越权删除测试",
            evidence="不应成功",
        )
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT.value

    # Updating authorized work item preserves family item verbatim.
    updated = work_store.write_profile(
        ["work"],
        "update",
        base_version=created["version"],
        changes={
            "update_items": [
                {
                    "item_id": work_item["item_id"],
                    "text": "工作偏好条目（已修订）",
                    "sources": [
                        {
                            "source_token": work_cand2["source_token"],
                            "source_version": work_cand2["source_version"],
                        }
                    ],
                }
            ]
        },
        summary="修订工作偏好",
        evidence="用户确认更新",
    )
    assert updated["status"] == "updated"
    assert updated["item_count"] == 2

    after = work_store.read_profile_for_curation(["work", "family"])
    after_by_id = {item["item_id"]: item for item in after["items"]}
    assert after_by_id[work_item["item_id"]]["text"] == "工作偏好条目（已修订）"
    assert after_by_id[fam_item["item_id"]]["text"] == "家庭偏好条目"
    assert after_by_id[fam_item["item_id"]]["status"] == "active"

    # Also confirm family source metadata in profile.md is byte-meaningfully preserved.
    raw_profile = work_store.profile_path().read_text(encoding="utf-8")
    assert "m_fam001" in raw_profile
    assert fam_cand["source_version"] in raw_profile


def test_rename_keeps_citation_valid_while_edit_demote_delete_revoke_suppresses_readonly(
    sandbox_home: SandboxEnv,
) -> None:
    """Rename keeps citation valid; edit/demote/remove-hint/trash immediately hide item read-only."""
    paths = _seed_three_spaces(sandbox_home)
    sandbox_home.write_config(read_only=False, profile_read_only=False)
    store, _ = _make_store(sandbox_home, host_approval_verified=True)

    work_page = store.list_curation_entries(["work"])
    cand = store.read_curation_candidate(["work"], work_page.items[0].id)
    store.write_profile(
        ["work"],
        "create",
        changes={
            "add_items": [
                {
                    "text": "结论优先",
                    "sources": [
                        {
                            "source_token": cand["source_token"],
                            "source_version": cand["source_version"],
                        }
                    ],
                }
            ]
        },
        summary="创建测试画像",
        evidence="用户确认",
    )

    # Switch to strict read-only mode and snapshot user/profile.md bytes + mtime_ns.
    sandbox_home.write_config(read_only=True, profile_read_only=True)
    ro_store, _ = _make_store(sandbox_home, host_approval_verified=False)
    profile_file = ro_store.profile_path()
    orig_bytes = profile_file.read_bytes()
    orig_mtime_ns = profile_file.stat().st_mtime_ns

    def _assert_profile_untouched() -> None:
        assert profile_file.read_bytes() == orig_bytes
        assert profile_file.stat().st_mtime_ns == orig_mtime_ns

    def _assert_suppressed(label: str) -> None:
        normal = ro_store.read_profile_for_normal_session()
        assert normal["items"] == [], f"expected suppressed after {label}"
        assert normal["content"] == "", f"expected empty content after {label}"
        assert ro_store.get_profile_index_entry() is None
        curated = ro_store.read_profile_for_curation(["work"])
        assert curated["items"][0]["status"] == "pending_review"
        _assert_profile_untouched()

    # Wait briefly to make sure any accidental write changes mtime_ns.
    time.sleep(0.02)

    # 1. Rename source card file preserving id and bytes -> STILL VALID.
    work_card_path = paths["work_hint"]
    work_card_bytes = work_card_path.read_bytes()
    renamed_path = work_card_path.parent / "work_style_renamed.md"
    os.replace(work_card_path, renamed_path)
    assert len(ro_store.read_profile_for_normal_session()["items"]) == 1
    assert ro_store.get_profile_index_entry() is not None
    assert ro_store.read_profile_for_curation(["work"])["items"][0]["status"] == "active"
    _assert_profile_untouched()

    # 2. Edit profile_hint -> IMMEDIATELY SUPPRESSED.
    orig_card_text = work_card_bytes.decode("utf-8")
    edited_hint = orig_card_text.replace(
        "偏好先给结论再展开细节的简洁风格",
        "改为先展开背景再总结",
    )
    renamed_path.write_text(edited_hint, encoding="utf-8", newline="\n")
    _assert_suppressed("edit profile_hint")

    # Restore exact bytes -> valid again.
    renamed_path.write_bytes(work_card_bytes)
    assert len(ro_store.read_profile_for_normal_session()["items"]) == 1

    # 3. Demote validity to historical -> IMMEDIATELY SUPPRESSED.
    demoted = orig_card_text.replace("validity: current", "validity: historical")
    renamed_path.write_text(demoted, encoding="utf-8", newline="\n")
    _assert_suppressed("demote validity")

    # Restore exact bytes -> valid again.
    renamed_path.write_bytes(work_card_bytes)
    assert len(ro_store.read_profile_for_normal_session()["items"]) == 1

    # 4. Remove profile_hint -> IMMEDIATELY SUPPRESSED.
    removed_hint = "\n".join(
        line
        for line in orig_card_text.splitlines()
        if not line.startswith("profile_hint:")
    ) + "\n"
    renamed_path.write_text(removed_hint, encoding="utf-8", newline="\n")
    _assert_suppressed("remove profile_hint")

    # Restore exact bytes -> valid again.
    renamed_path.write_bytes(work_card_bytes)
    assert len(ro_store.read_profile_for_normal_session()["items"]) == 1

    # 5. Trash / delete source card -> IMMEDIATELY SUPPRESSED.
    trash_path = sandbox_home.private_dir / "trash" / "work_style_renamed.md"
    os.replace(renamed_path, trash_path)
    _assert_suppressed("trash source card")


def test_write_profile_requires_valid_source_token_and_double_gate(
    sandbox_home: SandboxEnv,
) -> None:
    """Reject sourceless items, forged tokens, stale versions, delete, read_only, unapproved."""
    paths = _seed_three_spaces(sandbox_home)
    profile_file = sandbox_home.memory_home / "user" / "profile.md"

    # Global read_only=True, profile read_only=False -> READ_ONLY.
    sandbox_home.write_config(read_only=True, profile_read_only=False)
    store_ro_global, _ = _make_store(sandbox_home, host_approval_verified=True)
    with pytest.raises(MemDockError) as exc_info:
        store_ro_global.write_profile(
            ["work"],
            "create",
            changes={"add_items": [{"text": "x", "sources": []}]},
            summary="s",
            evidence="e",
        )
    assert exc_info.value.code == ErrorCode.READ_ONLY.value
    assert not profile_file.exists()

    # Global read_only=False, profile read_only=True -> READ_ONLY.
    sandbox_home.write_config(read_only=False, profile_read_only=True)
    store_ro_profile, _ = _make_store(sandbox_home, host_approval_verified=True)
    with pytest.raises(MemDockError) as exc_info:
        store_ro_profile.write_profile(
            ["work"],
            "create",
            changes={"add_items": [{"text": "x", "sources": []}]},
            summary="s",
            evidence="e",
        )
    assert exc_info.value.code == ErrorCode.READ_ONLY.value
    assert not profile_file.exists()

    # Writable config, host_approval_verified=False -> APPROVAL_UNVERIFIED.
    sandbox_home.write_config(read_only=False, profile_read_only=False)
    store_unapproved, _ = _make_store(sandbox_home, host_approval_verified=False)
    with pytest.raises(MemDockError) as exc_info:
        store_unapproved.write_profile(
            ["work"],
            "create",
            changes={"add_items": [{"text": "x", "sources": []}]},
            summary="s",
            evidence="e",
        )
    assert exc_info.value.code == ErrorCode.APPROVAL_UNVERIFIED.value
    assert not profile_file.exists()

    # Now fully writable & approved.
    store, _ = _make_store(sandbox_home, host_approval_verified=True)
    work_page = store.list_curation_entries(["work"])
    cand = store.read_curation_candidate(["work"], work_page.items[0].id)

    # action="delete" forbidden.
    with pytest.raises(MemDockError) as exc_info:
        store.write_profile(["work"], "delete", summary="s", evidence="e")
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT.value
    assert not profile_file.exists()

    # Sourceless item rejected.
    with pytest.raises(MemDockError) as exc_info:
        store.write_profile(
            ["work"],
            "create",
            changes={"add_items": [{"text": "无来源偏好", "sources": []}]},
            summary="s",
            evidence="e",
        )
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT.value
    assert not profile_file.exists()

    # Forged token rejected.
    with pytest.raises(MemDockError) as exc_info:
        store.write_profile(
            ["work"],
            "create",
            changes={
                "add_items": [
                    {
                        "text": "伪造令牌",
                        "sources": [
                            {
                                "source_token": "tok_forged_000000",
                                "source_version": cand["source_version"],
                            }
                        ],
                    }
                ]
            },
            summary="s",
            evidence="e",
        )
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT.value
    assert not profile_file.exists()

    # Token from unauthorized space rejected.
    fam_page = store.list_curation_entries(["family"])
    fam_cand = store.read_curation_candidate(["family"], fam_page.items[0].id)
    with pytest.raises(MemDockError) as exc_info:
        store.write_profile(
            ["work"],
            "create",
            changes={
                "add_items": [
                    {
                        "text": "跨空间引用",
                        "sources": [
                            {
                                "source_token": fam_cand["source_token"],
                                "source_version": fam_cand["source_version"],
                            }
                        ],
                    }
                ]
            },
            summary="s",
            evidence="e",
        )
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT.value
    assert not profile_file.exists()

    # Stale source_version (mismatched with token) -> VERSION_CONFLICT.
    with pytest.raises(MemDockError) as exc_info:
        store.write_profile(
            ["work"],
            "create",
            changes={
                "add_items": [
                    {
                        "text": "版本不匹配",
                        "sources": [
                            {
                                "source_token": cand["source_token"],
                                "source_version": "v_000000000000",
                            }
                        ],
                    }
                ]
            },
            summary="s",
            evidence="e",
        )
    assert exc_info.value.code == ErrorCode.VERSION_CONFLICT.value
    assert not profile_file.exists()

    # Card modified on disk after token issued -> VERSION_CONFLICT.
    orig_work_bytes = paths["work_hint"].read_bytes()
    paths["work_hint"].write_text(
        orig_work_bytes.decode("utf-8") + "\n额外更新一行。\n",
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(MemDockError) as exc_info:
        store.write_profile(
            ["work"],
            "create",
            changes={
                "add_items": [
                    {
                        "text": "卡片已变化",
                        "sources": [
                            {
                                "source_token": cand["source_token"],
                                "source_version": cand["source_version"],
                            }
                        ],
                    }
                ]
            },
            summary="s",
            evidence="e",
        )
    assert exc_info.value.code == ErrorCode.VERSION_CONFLICT.value
    assert not profile_file.exists()


def test_curation_can_remove_authorized_item_and_unchanged_short_circuits(
    sandbox_home: SandboxEnv,
) -> None:
    """Authorized item removal works; unchanged updates skip disk write and backup."""
    _seed_three_spaces(sandbox_home)
    sandbox_home.write_config(read_only=False, profile_read_only=False)
    store, _ = _make_store(sandbox_home, host_approval_verified=True)

    page = store.list_curation_entries(["work"])
    cand = store.read_curation_candidate(["work"], page.items[0].id)
    created = store.write_profile(
        ["work"],
        "create",
        changes={
            "add_items": [
                {
                    "text": "偏好简洁结论",
                    "sources": [
                        {
                            "source_token": cand["source_token"],
                            "source_version": cand["source_version"],
                        }
                    ],
                }
            ]
        },
        summary="创建画像",
        evidence="用户确认",
    )
    curated = store.read_profile_for_curation(["work"])
    item_id = curated["items"][0]["item_id"]

    backups_dir = sandbox_home.private_dir / "backups"
    backups_before = sorted(backups_dir.iterdir())
    profile_file = store.profile_path()
    bytes_before = profile_file.read_bytes()

    # Unchanged update (identical text & sources) short-circuits without backup or write.
    unchanged = store.write_profile(
        ["work"],
        "update",
        base_version=created["version"],
        changes={
            "update_items": [
                {
                    "item_id": item_id,
                    "text": "偏好简洁结论",
                    "sources": [
                        {
                            "source_token": cand["source_token"],
                            "source_version": cand["source_version"],
                        }
                    ],
                }
            ]
        },
        summary="无实质变更",
        evidence="测试幂等短路径",
    )
    assert unchanged == {
        "status": "unchanged",
        "id": PROFILE_ID,
        "layer": "profile",
        "version": created["version"],
    }
    assert sorted(backups_dir.iterdir()) == backups_before
    assert profile_file.read_bytes() == bytes_before

    # Removing the authorized item succeeds and creates a backup.
    removed = store.write_profile(
        ["work"],
        "update",
        base_version=created["version"],
        changes={"remove_item_ids": [item_id]},
        summary="移除偏好条目",
        evidence="用户撤回授权",
    )
    assert removed["status"] == "updated"
    assert removed["item_count"] == 0
    assert removed["version"] != created["version"]
    assert len(list(backups_dir.iterdir())) == len(backups_before) + 1
    assert store.get_profile_index_entry() is None
    assert store.read_profile_for_normal_session()["items"] == []
    # Curation session can still discover the existing profile file via layer="profile".
    curation_page = store.list_curation_entries(["work"], layer="profile")
    assert len(curation_page.items) == 1
    assert curation_page.items[0].id == PROFILE_ID


def test_profile_conflicts_pagination_frozen_and_comment_escape(
    sandbox_home: SandboxEnv,
) -> None:
    """Cover create/update version conflicts, pagination, frozen sentinel, and HTML-comment escaping."""
    paths = _seed_three_spaces(sandbox_home)
    sandbox_home.write_config(read_only=False, profile_read_only=False)
    store, _ = _make_store(sandbox_home, host_approval_verified=True)

    # Update before create -> NOT_FOUND.
    with pytest.raises(MemDockError) as exc_info:
        store.write_profile(
            ["work"],
            "update",
            base_version="v_000000000000",
            changes={},
            summary="更新不存在画像",
            evidence="测试",
        )
    assert exc_info.value.code == ErrorCode.NOT_FOUND.value

    # Pagination across work + family with limit=1.
    page1 = store.list_curation_entries(["work", "family"], limit=1)
    assert len(page1.items) == 1
    assert page1.next_cursor == "offset:1"
    page2 = store.list_curation_entries(["work", "family"], limit=1, cursor=page1.next_cursor)
    assert len(page2.items) == 1
    assert page2.next_cursor is None
    assert page1.items[0].id != page2.items[0].id

    cands = [
        store.read_curation_candidate(["work", "family"], page1.items[0].id),
        store.read_curation_candidate(["work", "family"], page2.items[0].id),
    ]
    by_hint = {c["profile_hint"]: c for c in cands}
    work_cand = by_hint["偏好先给结论再展开细节的简洁风格"]
    fam_cand = by_hint["周末晚上避免安排需要长时专注的任务"]

    # Create with text containing `-->` to ensure internal JSON block stays safely parseable.
    created = store.write_profile(
        ["work", "family"],
        "create",
        changes={
            "add_items": [
                {
                    "text": "箭头风格：前提 --> 结论",
                    "sources": [
                        {
                            "source_token": work_cand["source_token"],
                            "source_version": work_cand["source_version"],
                        }
                    ],
                },
                {
                    "text": "夜间勿排深度任务",
                    "sources": [
                        {
                            "source_token": fam_cand["source_token"],
                            "source_version": fam_cand["source_version"],
                        }
                    ],
                },
            ]
        },
        summary="创建含特殊字符画像",
        evidence="用户确认",
    )
    assert created["item_count"] == 2

    # Duplicate create -> VERSION_CONFLICT.
    with pytest.raises(MemDockError) as exc_info:
        store.write_profile(
            ["work"],
            "create",
            changes={
                "add_items": [
                    {
                        "text": "重复创建",
                        "sources": [
                            {
                                "source_token": work_cand["source_token"],
                                "source_version": work_cand["source_version"],
                            }
                        ],
                    }
                ]
            },
            summary="重复创建",
            evidence="测试",
        )
    assert exc_info.value.code == ErrorCode.VERSION_CONFLICT.value

    # Stale base_version on update -> VERSION_CONFLICT.
    with pytest.raises(MemDockError) as exc_info:
        store.write_profile(
            ["work"],
            "update",
            base_version="v_000000000000",
            changes={},
            summary="错误版本",
            evidence="测试",
        )
    assert exc_info.value.code == ErrorCode.VERSION_CONFLICT.value

    # Demote family card -> only live work item appears in normal read & index snippet.
    fam_text = paths["family_hint"].read_text(encoding="utf-8")
    paths["family_hint"].write_text(
        fam_text.replace("tags:", "validity: historical\ntags:", 1),
        encoding="utf-8",
        newline="\n",
    )
    normal = store.read_profile_for_normal_session()
    assert [item["text"] for item in normal["items"]] == ["箭头风格：前提 --> 结论"]
    idx_entry = store.get_profile_index_entry()
    assert idx_entry is not None
    assert "箭头风格：前提 --> 结论" in idx_entry.snippet
    assert "夜间勿排深度任务" not in idx_entry.snippet

    # Frozen sentinel blocks writes.
    sentinel = sandbox_home.private_dir / "locks" / "FROZEN"
    sentinel.write_text("frozen test\n", encoding="utf-8")
    with pytest.raises(MemDockError) as exc_info:
        store.write_profile(
            ["work"],
            "update",
            base_version=created["version"],
            changes={},
            summary="冻结测试",
            evidence="测试",
        )
    assert exc_info.value.code == ErrorCode.FROZEN.value


def test_duplicate_id_error_omits_space_and_card_id_in_curation(
    sandbox_home: SandboxEnv,
) -> None:
    """DUPLICATE_ID errors never leak space_id or raw card_id in profile_curation mode."""
    _seed_three_spaces(sandbox_home)
    sandbox_home.write_config(read_only=False, profile_read_only=False)
    store, _ = _make_store(sandbox_home, host_approval_verified=True)

    page = store.list_curation_entries(["work"])
    cand = store.read_curation_candidate(["work"], page.items[0].id)

    sandbox_home.write_card(
        "work",
        "L1/work_dup.md",
        {
            "id": "m_work01",
            "title": "重复编号卡片",
            "layer": "L1",
            "validity": "current",
            "profile_hint": "重复提示",
        },
        body="DUP_WORK_BODY",
    )

    with pytest.raises(MemDockError) as list_exc:
        store.list_curation_entries(["work"])
    assert list_exc.value.code == ErrorCode.DUPLICATE_ID.value
    assert "work" not in list_exc.value.message
    assert "m_work01" not in list_exc.value.message

    with pytest.raises(MemDockError) as read_exc:
        store.read_curation_candidate(["work"], page.items[0].id)
    assert read_exc.value.code == ErrorCode.DUPLICATE_ID.value
    assert "work" not in read_exc.value.message
    assert "m_work01" not in read_exc.value.message

    with pytest.raises(MemDockError) as write_exc:
        store.write_profile(
            ["work"],
            "create",
            changes={
                "add_items": [
                    {
                        "text": "不应成功写入",
                        "sources": [
                            {
                                "source_token": cand["source_token"],
                                "source_version": cand["source_version"],
                            }
                        ],
                    }
                ]
            },
            summary="重复 ID 回归测试",
            evidence="用户确认",
        )
    assert write_exc.value.code == ErrorCode.DUPLICATE_ID.value
    assert "work" not in write_exc.value.message
    assert "m_work01" not in write_exc.value.message


def test_profile_avoids_n_plus_one_scans_and_flattens_multiline_bullets(
    sandbox_home: SandboxEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three items citing one space scan that space once per call; multiline bullets match."""
    import memdock.profile as profile_mod

    for idx in range(1, 4):
        sandbox_home.write_card(
            "work",
            f"L1/pref_{idx}.md",
            {
                "id": f"m_pref0{idx}",
                "title": f"偏好卡片 {idx}",
                "layer": "L1",
                "validity": "current",
                "profile_hint": f"偏好提示 {idx}",
                "updated": f"2026-04-0{idx}",
            },
            body=f"BODY_{idx}",
        )

    sandbox_home.write_config(read_only=False, profile_read_only=False)
    store, _ = _make_store(sandbox_home, host_approval_verified=True)
    listed = store.list_curation_entries(["work"])
    cands = [
        store.read_curation_candidate(["work"], entry.id) for entry in listed.items
    ]
    store.write_profile(
        ["work"],
        "create",
        changes={
            "add_items": [
                {
                    "text": f"第一行 {idx}\n第二行 {idx}",
                    "sources": [
                        {
                            "source_token": cand["source_token"],
                            "source_version": cand["source_version"],
                        }
                    ],
                }
                for idx, cand in enumerate(cands, start=1)
            ]
        },
        summary="创建三条多行偏好",
        evidence="用户确认",
    )

    # Verify multiline bullets in profile.md match read_profile_for_normal_session()["content"].
    normal_no_spy = store.read_profile_for_normal_session()
    profile_md = store.profile_path().read_text(encoding="utf-8")
    for idx in range(1, 4):
        expected_bullet = f"- 第一行 {idx} 第二行 {idx}"
        assert expected_bullet in profile_md
        assert expected_bullet in normal_no_spy["content"]
        assert f"第一行 {idx}\n第二行 {idx}" not in normal_no_spy["content"]

    # Count disk scans per space for each profile read method.
    real_scan = profile_mod.scan_space_cards
    scan_calls: list[str] = []

    def counting_scan(memory_home: Path, space_id: str) -> list[object]:
        scan_calls.append(space_id)
        return real_scan(memory_home, space_id)

    monkeypatch.setattr(profile_mod, "scan_space_cards", counting_scan)

    scan_calls.clear()
    assert store.get_profile_index_entry() is not None
    assert scan_calls == ["work"]

    scan_calls.clear()
    assert len(store.read_profile_for_normal_session()["items"]) == 3
    assert scan_calls == ["work"]

    scan_calls.clear()
    assert len(store.read_profile_for_curation(["work"])["items"]) == 3
    assert scan_calls == ["work"]

    # Item with empty sources is marked editable=False in curation view.
    raw_profile = store.profile_path().read_text(encoding="utf-8")
    marker = '"items": ['
    empty_src_item = json.dumps(
        {
            "item_id": "pref_empty001",
            "text": "无来源条目",
            "confirmed": False,
            "sources": [],
        },
        ensure_ascii=False,
    )
    store.profile_path().write_text(
        raw_profile.replace(marker, f"{marker}\n    {empty_src_item},", 1),
        encoding="utf-8",
        newline="\n",
    )
    curated = store.read_profile_for_curation(["work"])
    by_id = {item["item_id"]: item for item in curated["items"]}
    assert by_id["pref_empty001"]["editable"] is False
    assert by_id["pref_empty001"]["status"] == "pending_review"
