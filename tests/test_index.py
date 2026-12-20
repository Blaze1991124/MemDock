"""Tests for IndexBackend protocol and ScanIndexBackend (Stage 1b)."""

from __future__ import annotations

import os

import pytest

from conftest import SandboxEnv
from memdock.cards import Card
from memdock.errors import ErrorCode, MemDockError
from memdock.index import IndexBackend, IndexEntry, IndexPage, ScanIndexBackend


def test_scan_index_backend_satisfies_protocol(sandbox_home: SandboxEnv) -> None:
    backend = ScanIndexBackend(sandbox_home.memory_home)
    assert isinstance(backend, IndexBackend)


def test_three_space_same_title_zero_leak(sandbox_home: SandboxEnv) -> None:
    sandbox_home.write_card(
        "work",
        "L0/plan.md",
        {
            "id": "m_work_plan_01",
            "title": "计划",
            "layer": "L0",
            "lifecycle": "active",
            "updated": "2026-04-01",
        },
        "工作空间的季度项目计划。",
    )
    sandbox_home.write_card(
        "family",
        "L0/plan.md",
        {
            "id": "m_family_plan_01",
            "title": "计划",
            "layer": "L0",
            "lifecycle": "active",
            "updated": "2026-04-02",
        },
        "家庭暑假旅行计划。",
    )
    sandbox_home.write_card(
        "investing",
        "L0/plan.md",
        {
            "id": "m_invest_plan_01",
            "title": "计划",
            "layer": "L0",
            "lifecycle": "active",
            "updated": "2026-04-03",
        },
        "投资仓位再平衡计划。",
    )

    backend = ScanIndexBackend(sandbox_home.memory_home)

    work_page = backend.search("work", query="计划")
    assert [entry.id for entry in work_page.items] == ["m_work_plan_01"]
    assert "工作空间" in work_page.items[0].snippet

    family_page = backend.search("family", query="计划")
    assert [entry.id for entry in family_page.items] == ["m_family_plan_01"]
    assert "家庭暑假" in family_page.items[0].snippet

    investing_page = backend.search("investing", query="计划")
    assert [entry.id for entry in investing_page.items] == ["m_invest_plan_01"]
    assert "再平衡" in investing_page.items[0].snippet

    # Cross-space resolve MUST return None
    assert backend.resolve("work", "m_family_plan_01") is None
    assert backend.resolve("work", "m_invest_plan_01") is None
    assert backend.resolve("family", "m_work_plan_01") is None
    assert backend.resolve("investing", "m_work_plan_01") is None

    # Same-space resolve returns the exact Card
    resolved = backend.resolve("work", "m_work_plan_01")
    assert isinstance(resolved, Card)
    assert resolved.id == "m_work_plan_01"
    assert resolved.space_id == "work"


def test_two_char_chinese_recall_and_ranking(sandbox_home: SandboxEnv) -> None:
    long_prefix = "前置说明内容。" * 35  # > 200 chars to verify windowing & <= 160 cap
    long_suffix = "后续补充说明。" * 35

    sandbox_home.write_card(
        "work",
        "L0/body_match.md",
        {
            "id": "m_body_only",
            "title": "日常工作记录",
            "layer": "L0",
            "lifecycle": "active",
            "updated": "2026-04-10",
            "tags": ["日常"],
        },
        f"{long_prefix}\n今天需要整理周报并发送给团队成员。\n{long_suffix}",
    )
    sandbox_home.write_card(
        "work",
        "L0/meta_match.md",
        {
            "id": "m_meta_match",
            "title": "研发节奏同步",
            "layer": "L0",
            "lifecycle": "active",
            "updated": "2026-04-09",
            "tags": ["周报"],
            "project": "团队效率",
        },
        "记录团队沟通事项。",
    )
    sandbox_home.write_card(
        "work",
        "L0/project_match.md",
        {
            "id": "m_project_match",
            "title": "项目复盘",
            "layer": "L0",
            "lifecycle": "active",
            "updated": "2026-04-11",
            "project": "周报自动化",
        },
        "汇总自动生成脚本方案。",
    )
    sandbox_home.write_card(
        "work",
        "L0/title_match.md",
        {
            "id": "m_title_match",
            "title": "团队周报模板",
            "layer": "L0",
            "lifecycle": "active",
            "updated": "2026-04-01",
            "business_fact_as_of": "2026-03-31",
        },
        "包含本周进展、下周计划与风险项。",
    )

    backend = ScanIndexBackend(sandbox_home.memory_home)
    page = backend.search("work", query="周报", limit=10)

    ids = [entry.id for entry in page.items]
    assert ids[0] == "m_title_match"
    # Metadata matches (tags/project) rank strictly above body-only match
    assert set(ids[1:3]) == {"m_project_match", "m_meta_match"}
    # Between equal-score metadata matches, newer updated date wins
    assert ids[1] == "m_project_match"
    assert ids[2] == "m_meta_match"
    assert ids[3] == "m_body_only"

    for entry in page.items:
        assert isinstance(entry, IndexEntry)
        assert len(entry.snippet) <= 160
        assert "\n" not in entry.snippet
        assert "\r" not in entry.snippet
        assert str(sandbox_home.memory_home) not in entry.snippet
        assert "L0/" not in entry.snippet
        payload = entry.to_dict()
        assert set(payload.keys()) == {
            "id",
            "layer",
            "title",
            "status_summary",
            "business_fact_as_of",
            "updated",
            "version",
            "snippet",
        }
        assert "file_path" not in payload
        assert "rel_path" not in payload
        assert "body" not in payload

    body_entry = page.items[3]
    assert "周报" in body_entry.snippet
    assert len(body_entry.snippet) <= 160
    assert len(body_entry.snippet) < len(long_prefix)

    title_entry = page.items[0]
    assert title_entry.business_fact_as_of == "2026-03-31"
    assert title_entry.status_summary == "active"


def test_empty_query_returns_active_l0_only_excluding_closed_and_index_files(
    sandbox_home: SandboxEnv,
) -> None:
    # Included active L0 cards (from both L0/ and L0_Active/)
    sandbox_home.write_card(
        "work",
        "L0/alpha.md",
        {
            "id": "m_l0_alpha",
            "title": "Alpha 任务",
            "layer": "L0",
            "lifecycle": "active",
            "updated": "2026-04-05",
        },
        "进行中的任务 A。",
    )
    sandbox_home.write_card(
        "work",
        "L0_Active/beta.md",
        {
            "id": "m_l0_beta",
            "title": "Beta 任务",
            "layer": "L0",
            "updated": "2026-04-06",
        },
        "默认 active 的任务 B。",
    )

    # Excluded L0 closed/archived/conflicting/private/index files
    sandbox_home.write_card(
        "work",
        "L0_Closed/done.md",
        {
            "id": "m_l0_closed_dir",
            "title": "已关闭目录卡片",
            "layer": "L0",
            "lifecycle": "active",
        },
        "不应该出现在默认检索。",
    )
    sandbox_home.write_card(
        "work",
        "L0/closed_lifecycle.md",
        {
            "id": "m_l0_closed_lc",
            "title": "关闭状态卡片",
            "layer": "L0",
            "lifecycle": "closed",
        },
        "不应该出现。",
    )
    sandbox_home.write_card(
        "work",
        "L0/archived_lifecycle.md",
        {
            "id": "m_l0_archived_lc",
            "title": "归档状态卡片",
            "layer": "L0",
            "lifecycle": "archived",
        },
        "不应该出现。",
    )
    sandbox_home.write_card(
        "work",
        "L0/private/secret.md",
        {
            "id": "m_l0_private",
            "title": "私有目录卡片",
            "layer": "L0",
            "lifecycle": "active",
        },
        "不应该被扫描。",
    )
    sandbox_home.write_card(
        "work",
        "L0/layer_conflict.md",
        {
            "id": "m_l0_conflict",
            "title": "层级冲突卡片",
            "layer": "L1",
            "lifecycle": "active",
        },
        "层级冲突应排除。",
    )
    sandbox_home.write_card(
        "work",
        "L0/MEMORY_INDEX.md",
        {
            "id": "m_mem_idx",
            "title": "Memory Index",
            "layer": "L0",
        },
        "索引文件应忽略。",
    )
    sandbox_home.write_card(
        "work",
        "L1/L1_CATALOG.md",
        {
            "id": "m_l1_cat",
            "title": "L1 Catalog",
            "layer": "L1",
            "validity": "current",
        },
        "目录索引文件应忽略。",
    )

    # L1 current vs non-current, and L2 active vs historical
    sandbox_home.write_card(
        "work",
        "L1/current_rule.md",
        {
            "id": "m_l1_current",
            "title": "当前规范",
            "layer": "L1",
            "validity": "current",
            "updated": "2026-04-08",
        },
        "有效规则。",
    )
    for bad_validity in ("historical", "superseded", "deprecated"):
        sandbox_home.write_card(
            "work",
            f"L1/{bad_validity}.md",
            {
                "id": f"m_l1_{bad_validity}",
                "title": f"旧规范 {bad_validity}",
                "layer": "L1",
                "validity": bad_validity,
            },
            "非 current 的 L1 必须排除。",
        )
    sandbox_home.write_card(
        "work",
        "L1/missing_validity.md",
        {
            "id": "m_l1_missing",
            "title": "缺少 validity 的 L1",
            "layer": "L1",
        },
        "缺少 validity 的 L1 必须排除。",
    )
    sandbox_home.write_card(
        "work",
        "L2/principle.md",
        {
            "id": "m_l2_active",
            "title": "核心原则",
            "layer": "L2",
            "updated": "2026-04-07",
        },
        "长期原则。",
    )
    sandbox_home.write_card(
        "work",
        "L2/old_principle.md",
        {
            "id": "m_l2_old",
            "title": "过期原则",
            "layer": "L2",
            "validity": "historical",
        },
        "过期原则应排除。",
    )

    backend = ScanIndexBackend(sandbox_home.memory_home)

    # Empty query + layer=None -> active L0 only, sorted by updated desc
    page_default = backend.search("work", query=None, layer=None, limit=10)
    assert [e.id for e in page_default.items] == ["m_l0_beta", "m_l0_alpha"]
    assert all(e.layer == "L0" for e in page_default.items)

    # Whitespace-only query + layer=None -> same behavior
    page_ws = backend.search("work", query="   \t\n  ", layer=None, limit=10)
    assert [e.id for e in page_ws.items] == ["m_l0_beta", "m_l0_alpha"]

    # Empty query + layer="L1" -> only current L1
    page_l1 = backend.search("work", query=None, layer="L1", limit=10)
    assert [e.id for e in page_l1.items] == ["m_l1_current"]
    assert page_l1.items[0].status_summary == "current"

    # Empty query + layer="L2" -> only active L2
    page_l2 = backend.search("work", query=None, layer="L2", limit=10)
    assert [e.id for e in page_l2.items] == ["m_l2_active"]
    assert page_l2.items[0].status_summary == "active"

    # Non-empty query without layer excludes closed/non-current/private/index/conflict
    page_q = backend.search("work", query="规范", limit=10)
    assert [e.id for e in page_q.items] == ["m_l1_current"]


def test_pagination_limit_clamped_and_cursor(sandbox_home: SandboxEnv) -> None:
    for idx in range(12):
        sandbox_home.write_card(
            "work",
            f"L0/card_{idx:02d}.md",
            {
                "id": f"m_card_{idx:02d}",
                "title": f"分页卡片 {idx:02d}",
                "layer": "L0",
                "lifecycle": "active",
                "updated": f"2026-04-{idx + 1:02d}",
            },
            f"正文 {idx:02d}",
        )

    backend = ScanIndexBackend(sandbox_home.memory_home)

    # Default limit is 5
    page1 = backend.search("work")
    assert isinstance(page1, IndexPage)
    assert len(page1.items) == 5
    assert page1.next_cursor is not None

    page2 = backend.search("work", cursor=page1.next_cursor)
    assert len(page2.items) == 5
    assert page2.next_cursor is not None

    page3 = backend.search("work", cursor=page2.next_cursor)
    assert len(page3.items) == 2
    assert page3.next_cursor is None

    collected_ids = [e.id for p in (page1, page2, page3) for e in p.items]
    assert len(collected_ids) == 12
    assert len(set(collected_ids)) == 12

    # Max limit is 10
    page_max = backend.search("work", limit=10)
    assert len(page_max.items) == 10
    assert page_max.next_cursor is not None

    # Numeric cursor string also accepted
    page_num = backend.search("work", limit=10, cursor="10")
    assert len(page_num.items) == 2
    assert page_num.next_cursor is None

    # Invalid limits
    for bad_limit in (0, -1, 11, True, False):
        with pytest.raises(MemDockError) as exc_info:
            backend.search("work", limit=bad_limit)  # type: ignore[arg-type]
        assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT.value

    # Invalid layers
    for bad_layer in ("", "L3", "l0", "user"):
        with pytest.raises(MemDockError) as exc_info:
            backend.search("work", layer=bad_layer)
        assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT.value

    # Invalid cursors
    for bad_cursor in ("", "-1", "offset:-1", "offset:", "offset:abc", "abc", "1.5"):
        with pytest.raises(MemDockError) as exc_info:
            backend.search("work", cursor=bad_cursor)
        assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT.value


def test_duplicate_id_raises_duplicate_id_error(sandbox_home: SandboxEnv) -> None:
    sandbox_home.write_card(
        "work",
        "L0/dup_a.md",
        {
            "id": "m_dup_1234",
            "title": "重复卡片 A",
            "layer": "L0",
            "lifecycle": "active",
        },
        "内容 A",
    )
    sandbox_home.write_card(
        "work",
        "L1/dup_b.md",
        {
            "id": "m_dup_1234",
            "title": "重复卡片 B",
            "layer": "L1",
            "validity": "current",
        },
        "内容 B",
    )

    backend = ScanIndexBackend(sandbox_home.memory_home)

    with pytest.raises(MemDockError) as search_exc:
        backend.search("work", query="重复")
    assert search_exc.value.code == ErrorCode.DUPLICATE_ID.value

    with pytest.raises(MemDockError) as resolve_exc:
        backend.resolve("work", "m_dup_1234")
    assert resolve_exc.value.code == ErrorCode.DUPLICATE_ID.value


def test_resolve_returns_same_space_historical_and_closed_cards_but_none_cross_space(
    sandbox_home: SandboxEnv,
) -> None:
    sandbox_home.write_card(
        "work",
        "L0_Closed/closed_item.md",
        {
            "id": "m_work_closed",
            "title": "已关闭项目",
            "layer": "L0",
            "lifecycle": "closed",
        },
        "项目复盘正文。",
    )
    sandbox_home.write_card(
        "work",
        "L1/old_rule.md",
        {
            "id": "m_work_hist",
            "title": "历史规范",
            "layer": "L1",
            "validity": "historical",
        },
        "旧版规范正文。",
    )
    sandbox_home.write_card(
        "family",
        "L0_Closed/family_closed.md",
        {
            "id": "m_family_closed",
            "title": "家庭旧事",
            "layer": "L0",
            "lifecycle": "closed",
        },
        "家庭归档正文。",
    )

    backend = ScanIndexBackend(sandbox_home.memory_home)

    closed_card = backend.resolve("work", "m_work_closed")
    assert closed_card is not None
    assert closed_card.id == "m_work_closed"
    assert closed_card.is_active is False

    hist_card = backend.resolve("work", "m_work_hist")
    assert hist_card is not None
    assert hist_card.id == "m_work_hist"
    assert hist_card.is_active is False

    assert backend.resolve("work", "m_family_closed") is None
    assert backend.resolve("work", "m_nonexistent") is None
    assert backend.resolve("work", "") is None
    assert backend.resolve("work", "   ") is None


def test_multitoken_scope_topic_empty_body_and_tiebreak(
    sandbox_home: SandboxEnv,
) -> None:
    sandbox_home.write_card(
        "work",
        "L1/topic_match.md",
        {
            "id": "m_topic_b",
            "title": "Beta Rule",
            "layer": "L1",
            "validity": "current",
            "scope_id": "proj_alpha",
            "topic": "Security",
            "updated": "2026-04-02",
        },
        "",
    )
    sandbox_home.write_card(
        "work",
        "L1/topic_match_a.md",
        {
            "id": "m_topic_a",
            "title": "Alpha Rule",
            "layer": "L1",
            "validity": "current",
            "scope_id": "proj_alpha",
            "topic": "Security",
            "updated": "2026-04-02",
        },
        "Detailed policy body for review.",
    )
    sandbox_home.write_card(
        "work",
        "L1/topic_match_a2.md",
        {
            "id": "m_topic_a0",
            "title": "Alpha Rule",
            "layer": "L1",
            "validity": "current",
            "scope_id": "proj_alpha",
            "topic": "Security",
            "updated": "2026-04-02",
        },
        "Another policy body.",
    )

    backend = ScanIndexBackend(sandbox_home.memory_home)
    # Multi-token query across scope_id & topic, mixed case & extra whitespace
    page = backend.search("work", query="  PROJ_ALPHA   security  ", layer="L1")
    assert [e.id for e in page.items] == ["m_topic_a", "m_topic_a0", "m_topic_b"]
    # Empty body falls back to title in snippet
    assert page.items[2].snippet == "Beta Rule"


def test_inprocess_cache_detects_add_modify_move_remove_and_invalidate(
    sandbox_home: SandboxEnv,
) -> None:
    """In-process (mtime_ns, size) cache handles add/modify/move/remove & explicit invalidate."""
    card_path = sandbox_home.write_card(
        "work",
        "L1/cache_card.md",
        {
            "id": "m_cache_1",
            "title": "缓存初始标题",
            "layer": "L1",
            "validity": "current",
            "updated": "2026-12-20",
        },
        "初始正文内容。",
    )
    backend = ScanIndexBackend(sandbox_home.memory_home)

    # First search populates cache
    p1 = backend.search("work", query="初始", layer="L1")
    assert [e.id for e in p1.items] == ["m_cache_1"]
    assert "work" in backend._cache

    # Second search MUST reuse cached card without calling load_card again
    import memdock.index as index_mod

    orig_load = index_mod.load_card
    load_calls = 0

    def _counting_load(*args, **kwargs):
        nonlocal load_calls
        load_calls += 1
        return orig_load(*args, **kwargs)

    index_mod.load_card = _counting_load  # type: ignore[assignment]
    try:
        p2 = backend.search("work", query="初始", layer="L1")
        assert [e.id for e in p2.items] == ["m_cache_1"]
        assert load_calls == 0
    finally:
        index_mod.load_card = orig_load  # type: ignore[assignment]

    # Add new file on disk -> detected immediately without manual invalidate
    added_path = sandbox_home.write_card(
        "work",
        "L1/cache_card_2.md",
        {
            "id": "m_cache_2",
            "title": "新增缓存测试",
            "layer": "L1",
            "validity": "current",
            "updated": "2026-12-20",
        },
        "新增正文。",
    )
    p3 = backend.search("work", query="新增", layer="L1")
    assert [e.id for e in p3.items] == ["m_cache_2"]

    # Modify file (different size/mtime) -> cache refreshes automatically
    card_path.write_text(
        card_path.read_text(encoding="utf-8").replace("初始正文内容。", "更新后的全新正文内容，长度已变化。"),
        encoding="utf-8",
    )
    p4 = backend.search("work", query="全新", layer="L1")
    assert [e.id for e in p4.items] == ["m_cache_1"]

    # Remove file -> evicted immediately
    added_path.unlink()
    p5 = backend.search("work", query="新增", layer="L1")
    assert p5.items == []

    # Explicit invalidate clears space cache cleanly
    backend.invalidate("work")
    assert "work" not in backend._cache
    assert [e.id for e in backend.search("work", query="全新", layer="L1").items] == ["m_cache_1"]


def test_prefix_filter_queries_and_cache_inode_sensitivity(
    sandbox_home: SandboxEnv,
) -> None:
    card_a = sandbox_home.write_card(
        "work",
        "L0/suiyuan_report.md",
        {
            "id": "m_sy_01",
            "title": "周报摘要",
            "layer": "L0",
            "lifecycle": "active",
            "project": "燧原项目",
            "scope_id": "proj_suiyuan",
            "tags": ["周报", "交付"],
            "updated": "2026-04-12",
        },
        "AAAA",
    )
    sandbox_home.write_card(
        "work",
        "L1/suiyuan_rule.md",
        {
            "id": "m_sy_02",
            "title": "验收规范",
            "layer": "L1",
            "validity": "current",
            "scope_id": "proj_suiyuan_core",
            "tags": ["规范"],
            "updated": "2026-04-15",
        },
        "验收标准。",
    )
    sandbox_home.write_card(
        "work",
        "L0/other_report.md",
        {
            "id": "m_ot_01",
            "title": "周报摘要",
            "layer": "L0",
            "lifecycle": "active",
            "project": "其他项目",
            "tags": ["周报"],
            "updated": "2026-04-20",
        },
        "其他项目周报。",
    )

    backend = ScanIndexBackend(sandbox_home.memory_home)

    # Combined prefix filter + free-text token
    combined = backend.search("work", query="PROJECT:燧原 周报", limit=10)
    assert [e.id for e in combined.items] == ["m_sy_01"]
    assert set(combined.items[0].to_dict().keys()) == {
        "id",
        "layer",
        "title",
        "status_summary",
        "business_fact_as_of",
        "updated",
        "version",
        "snippet",
    }

    # Standalone prefix filter returns matching active cards across layers, sorted by updated desc
    proj_only = backend.search("work", query="project:suiyuan", limit=10)
    assert [e.id for e in proj_only.items] == ["m_sy_02", "m_sy_01"]

    scope_only = backend.search("work", query="scope:suiyuan_core", limit=10)
    assert [e.id for e in scope_only.items] == ["m_sy_02"]

    tag_only = backend.search("work", query="tag:交付", limit=10)
    assert [e.id for e in tag_only.items] == ["m_sy_01"]

    # Cache inode sensitivity: replace card_a with same size and exact same mtime_ns
    orig_stat = card_a.stat()
    orig_text = card_a.read_text(encoding="utf-8")
    replaced_text = orig_text.replace("AAAA", "BBBB")
    assert len(replaced_text.encode("utf-8")) == len(orig_text.encode("utf-8"))

    assert [e.id for e in backend.search("work", query="AAAA").items] == ["m_sy_01"]

    temp_copy = card_a.parent / ".tmp_replace_ino.md"
    temp_copy.write_text(replaced_text, encoding="utf-8", newline="\n")
    os.utime(temp_copy, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
    new_ino = temp_copy.stat().st_ino
    os.replace(temp_copy, card_a)
    after_stat = card_a.stat()
    assert after_stat.st_size == orig_stat.st_size
    assert after_stat.st_mtime_ns == orig_stat.st_mtime_ns
    assert after_stat.st_ino == new_ino
    assert after_stat.st_ino != orig_stat.st_ino

    assert backend.search("work", query="AAAA").items == []
    assert [e.id for e in backend.search("work", query="BBBB").items] == ["m_sy_01"]


