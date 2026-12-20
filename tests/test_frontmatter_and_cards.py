"""Tests for round-trip frontmatter parsing/updating and card model loading."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from memdock.cards import (
    L0_CLOSED_LIFECYCLES,
    L1_VALID_VALIDITY,
    L2_INACTIVE_VALIDITY,
    MANAGED_DIR_TO_LAYER,
    build_outline,
    extract_same_space_refs,
    extract_section,
    load_card,
    scan_space_cards,
)
from memdock.errors import ErrorCode, MemDockError
from memdock.frontmatter import (
    compute_version,
    parse_document,
    render_new_card,
    update_frontmatter_lines,
)
from conftest import SandboxEnv


def test_roundtrip_preserves_blazebrain_unknown_fields_and_chinese_colons() -> None:
    raw_lines = [
        "---",
        "id: m_1a2b3c4d5e6f",
        "title: 商投黄金项目：Q4阶段性复盘",
        "layer: L0",
        "tags: [L0, 商投黄金, 阶段复盘]",
        "lifecycle: active",
        "validity: current",
        "updated: 2026-04-01",
        "project: 商投黄金",
        "scope_type: project",
        "scope_id: proj_gold_01",
        "project_id: GOLD-2026",
        "owner: 张三",
        "review_due: 2026-05-01",
        "fact_status: confirmed",
        "evidence_status: verified",
        "authority: 业务例会纪要: 2026-04-01",
        "closed_at: null",
        'closure_evidence: "[[2026-04-01_评审纪要|评审纪要]]"',
        "support_trigger: 重大里程碑变更：需重新确认",
        "metadata_reviewed_at: 2026-04-02",
        "review_status: ok # keep inline comment",
        "---",
        "# 摘要",
        "参考 [[L1/商投规则]] 以及 01 Project/外部材料.md。",
        "",
    ]
    raw_text = "\r\n".join(raw_lines)
    parsed = parse_document(raw_text)

    assert parsed.has_frontmatter is True
    assert parsed.line_ending == "\r\n"
    assert parsed.frontmatter["title"] == "商投黄金项目：Q4阶段性复盘"
    assert parsed.frontmatter["tags"] == ["L0", "商投黄金", "阶段复盘"]
    assert parsed.frontmatter["authority"] == "业务例会纪要: 2026-04-01"
    assert parsed.frontmatter["closed_at"] is None
    assert parsed.frontmatter["closure_evidence"] == "[[2026-04-01_评审纪要|评审纪要]]"
    assert parsed.frontmatter["review_status"] == "ok"
    assert parsed.frontmatter["support_trigger"] == "重大里程碑变更：需重新确认"

    updated = update_frontmatter_lines(
        raw_text,
        {"updated": "2026-04-15", "profile_hint": "关注阶段风控"},
    )
    assert not updated.startswith("\ufeff")
    assert "\r\n" in updated

    updated_lines = updated.split("\r\n")
    original_lines = raw_text.split("\r\n")
    # Every untouched line remains byte-identical in exact original order.
    for orig_line in original_lines:
        if orig_line.startswith("updated:") or orig_line == "---" or orig_line == "":
            continue
        assert orig_line in updated_lines
    assert "updated: 2026-04-15" in updated_lines
    assert "profile_hint: 关注阶段风控" in updated_lines
    # Exact untouched lines for key BlazeBrain extension fields and comments.
    assert "tags: [L0, 商投黄金, 阶段复盘]" in updated_lines
    assert "review_status: ok # keep inline comment" in updated_lines
    assert 'closure_evidence: "[[2026-04-01_评审纪要|评审纪要]]"' in updated_lines
    assert "title: 商投黄金项目：Q4阶段性复盘" in updated_lines

    reparsed = parse_document(updated)
    assert reparsed.frontmatter["updated"] == "2026-04-15"
    assert reparsed.frontmatter["profile_hint"] == "关注阶段风控"
    assert reparsed.frontmatter["tags"] == ["L0", "商投黄金", "阶段复盘"]
    assert reparsed.frontmatter["project_id"] == "GOLD-2026"
    assert reparsed.body == parsed.body


def test_update_frontmatter_remove_key_and_render_new_card() -> None:
    raw = (
        "\ufeff---\n"
        "id: m_abc123\n"
        "title: 初始标题\n"
        "tags:\n"
        "  - L1\n"
        "  - 规范\n"
        "stale_key: remove_me\n"
        "other_key: ~ \n"
        "enabled: true\n"
        "deprecated: false\n"
        "---\n"
        "正文内容\n"
    )
    parsed = parse_document(raw)
    assert parsed.frontmatter["tags"] == ["L1", "规范"]
    assert parsed.frontmatter["other_key"] is None
    assert parsed.frontmatter["enabled"] is True
    assert parsed.frontmatter["deprecated"] is False

    updated = update_frontmatter_lines(
        raw,
        {"stale_key": None, "tags": ["L1", "更新"]},
        new_body="# 新正文\n已替换内容\n",
        remove_keys={"other_key"},
    )
    assert not updated.startswith("\ufeff")
    reparsed = parse_document(updated)
    assert "stale_key" not in reparsed.frontmatter
    assert "other_key" not in reparsed.frontmatter
    assert reparsed.frontmatter["tags"] == ["L1", "更新"]
    assert reparsed.frontmatter["enabled"] is True
    assert reparsed.frontmatter["deprecated"] is False
    assert reparsed.body == "# 新正文\n已替换内容\n"

    # Prepending frontmatter to a document that had none.
    plain = "无前置元数据正文\n"
    prepended = update_frontmatter_lines(plain, {"id": "m_001", "skip": None})
    prep_parsed = parse_document(prepended)
    assert prep_parsed.has_frontmatter is True
    assert prep_parsed.frontmatter == {"id": "m_001"}
    assert prep_parsed.body == plain

    # render_new_card always emits clean UTF-8 ending with newline.
    rendered = render_new_card(
        {
            "id": "m_deadbeef0102",
            "title": "新卡片：含中文冒号",
            "tags": ["L1", "规则"],
            "active": True,
            "business_fact_as_of": None,
            "empty_text": "",
        },
        "# 标题\n内容",
    )
    assert not rendered.startswith("\ufeff")
    assert rendered.startswith("---\n")
    assert rendered.endswith("\n")
    assert "\r\n" not in rendered
    rendered_parsed = parse_document(rendered)
    assert rendered_parsed.frontmatter["id"] == "m_deadbeef0102"
    assert rendered_parsed.frontmatter["title"] == "新卡片：含中文冒号"
    assert rendered_parsed.frontmatter["tags"] == ["L1", "规则"]
    assert rendered_parsed.frontmatter["active"] is True
    assert rendered_parsed.frontmatter["business_fact_as_of"] is None
    assert rendered_parsed.frontmatter["empty_text"] == ""
    assert rendered_parsed.body == "# 标题\n内容\n"


def test_business_fact_as_of_strict_null_when_missing(sandbox_home: SandboxEnv) -> None:
    card_path = sandbox_home.write_card(
        "work",
        "L1/no_as_of.md",
        frontmatter={
            "id": "m_111111111111",
            "title": "缺少业务事实时间",
            "validity": "current",
            "updated": "2026-04-10",
            "date": "2026-04-09",
        },
        body="# 内容\n仅有 updated 和 date。\n",
    )
    card = load_card("work", sandbox_home.spaces["work"], card_path)
    expected_version = f"v_{hashlib.sha256(card_path.read_bytes()).hexdigest()[:12]}"
    assert card.business_fact_as_of is None
    assert card.updated == "2026-04-10"
    assert card.version == expected_version
    assert compute_version(card_path.read_bytes()) == expected_version

    # Empty string / whitespace / null also strictly resolve to None.
    empty_path = sandbox_home.write_card(
        "work",
        "L1/empty_as_of.md",
        frontmatter={
            "id": "m_111111111112",
            "title": "空值时间",
            "validity": "current",
            "updated": "2026-04-10",
            "business_fact_as_of": '""',
        },
        body="# 内容\n",
    )
    empty_card = load_card("work", sandbox_home.spaces["work"], empty_path)
    assert empty_card.business_fact_as_of is None

    # Explicit non-empty value is preserved.
    present_path = sandbox_home.write_card(
        "work",
        "L1/with_as_of.md",
        frontmatter={
            "id": "m_111111111113",
            "title": "有业务事实时间",
            "validity": "current",
            "updated": "2026-04-10",
            "business_fact_as_of": "2026-03-31",
        },
        body="# 内容\n",
    )
    present_card = load_card("work", sandbox_home.spaces["work"], present_path)
    assert present_card.business_fact_as_of == "2026-03-31"


def test_layer_mapping_and_conflict_quarantine(sandbox_home: SandboxEnv) -> None:
    assert MANAGED_DIR_TO_LAYER == {
        "L0": "L0",
        "L0_Active": "L0",
        "L0_Closed": "L0",
        "L1": "L1",
        "L2": "L2",
    }
    assert L0_CLOSED_LIFECYCLES == frozenset({"closed", "archived"})
    assert L1_VALID_VALIDITY == frozenset(
        {"current", "superseded", "historical", "deprecated"}
    )
    assert L2_INACTIVE_VALIDITY == frozenset(
        {"historical", "superseded", "deprecated"}
    )

    expected_layers = {
        "L0_Active/a.md": ("L0_Active", "L0"),
        "L0_Closed/b.md": ("L0_Closed", "L0"),
        "L0/c.md": ("L0", "L0"),
        "L1/d.md": ("L1", "L1"),
        "L2/e.md": ("L2", "L2"),
    }
    for rel, (expected_dir, expected_layer) in expected_layers.items():
        path = sandbox_home.write_card(
            "work",
            rel,
            frontmatter={
                "id": f"m_{expected_dir.lower()}",
                "layer": expected_layer,
                "validity": "current",
            },
            body="# ok\n",
        )
        card = load_card("work", sandbox_home.spaces["work"], path)
        assert card.managed_dir == expected_dir
        assert card.layer == expected_layer
        assert card.layer_conflict is False

    # L1 directory card declaring layer: L0 is quarantined.
    conflict_path = sandbox_home.write_card(
        "work",
        "L1/conflict.md",
        frontmatter={
            "id": "m_conflict",
            "layer": "L0",
            "validity": "current",
        },
        body="# conflict\n",
    )
    conflict_card = load_card("work", sandbox_home.spaces["work"], conflict_path)
    assert conflict_card.layer == "L1"
    assert conflict_card.managed_dir == "L1"
    assert conflict_card.layer_conflict is True
    assert conflict_card.is_active is False

    # Card outside managed dirs raises NOT_FOUND.
    outside_path = sandbox_home.write_card(
        "work",
        "Other/unmanaged.md",
        frontmatter={"id": "m_other"},
        body="# nope\n",
    )
    with pytest.raises(MemDockError) as exc_info:
        load_card("work", sandbox_home.spaces["work"], outside_path)
    assert exc_info.value.code == ErrorCode.NOT_FOUND.value


def test_active_eligibility_rules(sandbox_home: SandboxEnv) -> None:
    cases: list[tuple[str, dict[str, object], bool]] = [
        # L0 rules
        ("L0/active.md", {"id": "m_01", "lifecycle": "active"}, True),
        ("L0/no_lifecycle.md", {"id": "m_02"}, True),
        ("L0_Active/active.md", {"id": "m_03", "lifecycle": "active"}, True),
        ("L0_Active/closed.md", {"id": "m_04", "lifecycle": "closed"}, False),
        ("L0_Active/archived.md", {"id": "m_05", "lifecycle": "archived"}, False),
        ("L0_Closed/looks_active.md", {"id": "m_06", "lifecycle": "active"}, False),
        # L1 rules: ONLY validity == current is active
        (
            "L1/confirmed_only.md",
            {"id": "m_11", "fact_status": "confirmed"},
            False,
        ),
        (
            "L1/historical.md",
            {"id": "m_12", "fact_status": "confirmed", "validity": "historical"},
            False,
        ),
        (
            "L1/superseded.md",
            {"id": "m_13", "fact_status": "confirmed", "validity": "superseded"},
            False,
        ),
        (
            "L1/deprecated.md",
            {"id": "m_14", "fact_status": "confirmed", "validity": "deprecated"},
            False,
        ),
        (
            "L1/current.md",
            {"id": "m_15", "validity": "current"},
            True,
        ),
        # L2 rules: active unless historical/superseded/deprecated
        ("L2/no_validity.md", {"id": "m_21"}, True),
        ("L2/current.md", {"id": "m_22", "validity": "current"}, True),
        ("L2/historical.md", {"id": "m_23", "validity": "historical"}, False),
        ("L2/superseded.md", {"id": "m_24", "validity": "superseded"}, False),
        ("L2/deprecated.md", {"id": "m_25", "validity": "deprecated"}, False),
    ]
    for rel, fm, expected_active in cases:
        path = sandbox_home.write_card("work", rel, frontmatter=fm, body="# body\n")
        card = load_card("work", sandbox_home.spaces["work"], path)
        assert card.is_active is expected_active, f"Failed for {rel}: {fm}"
        assert card.layer_conflict is False


def test_outline_and_section_slicing_ignores_fenced_headings() -> None:
    body = (
        "前置说明文本。\n"
        "\n"
        "# 一级标题\n"
        "第一段内容。\n"
        "```markdown\n"
        "# 代码块内的假标题\n"
        "## 另一个假标题\n"
        "```\n"
        "代码块后继续。\n"
        "## 二级标题\n"
        "细节内容。\n"
    )
    outline = build_outline(body)
    assert [(s.section_id, s.heading, s.level) for s in outline] == [
        ("sec_0", "Preamble", 0),
        ("sec_1", "一级标题", 1),
        ("sec_2", "二级标题", 2),
    ]
    for info in outline:
        sec = extract_section(body, info.section_id)
        assert sec.section_id == info.section_id
        assert sec.heading == info.heading
        assert sec.level == info.level
        assert info.char_count == len(sec.content)

    sec_1 = extract_section(body, "sec_1")
    assert "# 代码块内的假标题" in sec_1.content
    assert "代码块后继续。" in sec_1.content
    assert "## 二级标题" not in sec_1.content

    # Body with no headings emits single Document section.
    no_heading_body = "只有纯文本。\n```md\n# 不是标题\n```\n"
    nh_outline = build_outline(no_heading_body)
    assert len(nh_outline) == 1
    assert nh_outline[0].section_id == "sec_0"
    assert nh_outline[0].heading == "Document"
    assert nh_outline[0].level == 0

    # Body starting immediately with heading has sec_0 as that heading.
    heading_first = "\n## 开头\n正文\n"
    hf_outline = build_outline(heading_first)
    assert [(s.section_id, s.heading, s.level) for s in hf_outline] == [
        ("sec_0", "开头", 2),
    ]

    with pytest.raises(MemDockError) as exc_info:
        extract_section(body, "sec_99")
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT.value


def test_same_space_wikilink_and_id_refs(sandbox_home: SandboxEnv) -> None:
    p1 = sandbox_home.write_card(
        "work", "L1/alpha.md", frontmatter={"id": "m_aaa111", "validity": "current"}
    )
    p2 = sandbox_home.write_card(
        "work", "L1/beta_rule.md", frontmatter={"id": "m_bbb222", "validity": "current"}
    )
    p3 = sandbox_home.write_card(
        "work", "L2/gamma.md", frontmatter={"id": "m_ccc333"}
    )
    p4 = sandbox_home.write_card(
        "work", "L0/parent_card.md", frontmatter={"id": "m_ddd444"}
    )
    cards = [load_card("work", sandbox_home.spaces["work"], p) for p in (p1, p2, p3, p4)]
    by_id = {c.id: c for c in cards if c.id}
    by_stem = {c.file_path.stem: c.id for c in cards if c.id}

    body = (
        "关联 [[alpha]] 以及 [[L1/beta_rule|贝塔规则]] 和 [[alpha#段落]]。\n"
        "参考内部卡片 m_ccc333 与中文紧邻参见m_ddd444卡片。\n"
        "重复 [[alpha]] 不应重复出现，未知 m_deadbeef 应忽略。\n"
        "外部路径 [[01 Project/机密项目/文档]] 与 [[02 Areas/人脉关系/某人]] 忽略。\n"
        "```markdown\n"
        "[[gamma]]\n"
        "m_ccc333\n"
        "```\n"
    )
    # Remove m_ccc333 outside fence? Keep it outside to test dedup, add another fenced-only test.
    refs = extract_same_space_refs(body, by_id, by_stem)
    assert refs == ["m_aaa111", "m_bbb222", "m_ccc333", "m_ddd444"]

    fenced_only = "```md\n[[alpha]]\n[[beta_rule]]\nm_ccc333\n```\n外部 [[01 Project/x]]"
    assert extract_same_space_refs(fenced_only, by_id, by_stem) == []


def test_scan_space_cards_ignores_indexes_and_hidden_files(
    sandbox_home: SandboxEnv,
) -> None:
    sandbox_home.write_card(
        "work", "L0/c_card.md", frontmatter={"id": "m_l0", "lifecycle": "active"}
    )
    sandbox_home.write_card(
        "work", "L0_Active/a_card.md", frontmatter={"id": "m_l0a", "lifecycle": "active"}
    )
    sandbox_home.write_card(
        "work", "L0_Closed/b_card.md", frontmatter={"id": "m_l0c", "lifecycle": "closed"}
    )
    sandbox_home.write_card(
        "work", "L1/d_card.md", frontmatter={"id": "m_l1", "validity": "current"}
    )
    sandbox_home.write_card(
        "work", "L2/e_card.md", frontmatter={"id": "m_l2"}
    )
    # Ignored files and dirs
    sandbox_home.write_card("work", "MEMORY_INDEX.md", raw_content="# index\n")
    sandbox_home.write_card("work", "L1_CATALOG.md", raw_content="# catalog\n")
    sandbox_home.write_card("work", "L1/L1_CATALOG.md", raw_content="# catalog\n")
    sandbox_home.write_card("work", "L1/MEMORY_INDEX.md", raw_content="# index\n")
    sandbox_home.write_card("work", "L1/.hidden.md", frontmatter={"id": "m_hid"})
    sandbox_home.write_card("work", "L1/.hidden_dir/secret.md", frontmatter={"id": "m_hdir"})
    sandbox_home.write_card("work", "L1/notes.txt", raw_content="plain text\n")
    sandbox_home.write_card("work", "Misc/outside.md", frontmatter={"id": "m_misc"})

    cards = scan_space_cards(sandbox_home.memory_home, "work")
    assert [c.rel_path for c in cards] == [
        "L0/c_card.md",
        "L0_Active/a_card.md",
        "L0_Closed/b_card.md",
        "L1/d_card.md",
        "L2/e_card.md",
    ]

    # Missing space returns empty list without crashing.
    assert scan_space_cards(sandbox_home.memory_home, "nonexistent_space") == []


def test_frontmatter_block_scalars_multi_wikilinks_and_midword_apostrophes() -> None:
    raw = (
        "---\n"
        "id: m_fm_edge\n"
        "title: don't fail # trailing comment\n"
        "tags: [user's note, urgent, \"keep, comma\"]\n"
        "links_space: [[a]] [[b]]\n"
        "links_comma: [[a]], [[b]]\n"
        "links_flow: [ [[a]], [[b]] ]\n"
        "literal_clip: |\n"
        "  line 1\n"
        "  # keep hash\n"
        "literal_strip: |-\n"
        "  alpha\n"
        "    indented\n"
        "literal_keep: |+\n"
        "  kept\n"
        "\n"
        "folded_strip: >-\n"
        "  first line\n"
        "  second line\n"
        "\n"
        "  next para\n"
        "folded_indent: >2-\n"
        "    indented head\n"
        "  normal line\n"
        "keep_me: unchanged\n"
        "---\n"
        "Body\n"
    )
    parsed = parse_document(raw)
    fm = parsed.frontmatter

    assert fm["title"] == "don't fail"
    assert fm["tags"] == ["user's note", "urgent", "keep, comma"]
    assert fm["links_space"] == "[[a]] [[b]]"
    assert fm["links_comma"] == "[[a]], [[b]]"
    assert fm["links_flow"] == ["[[a]]", "[[b]]"]
    assert fm["literal_clip"] == "line 1\n# keep hash\n"
    assert fm["literal_strip"] == "alpha\n  indented"
    assert fm["literal_keep"] == "kept\n\n"
    assert fm["folded_strip"] == "first line second line\nnext para"
    assert fm["folded_indent"] == "  indented head\nnormal line"
    assert fm["keep_me"] == "unchanged"

    # Replacing and removing block scalar keys must leave zero orphaned indented lines.
    updated = update_frontmatter_lines(
        raw,
        {"literal_clip": "single line", "folded_strip": None},
        remove_keys={"literal_strip", "literal_keep", "folded_indent"},
    )
    for orphan in ("# keep hash", "indented", "kept", "first line", "second line", "next para", "normal line"):
        assert orphan not in updated

    reparsed = parse_document(updated)
    assert reparsed.frontmatter["literal_clip"] == "single line"
    assert "literal_strip" not in reparsed.frontmatter
    assert "literal_keep" not in reparsed.frontmatter
    assert "folded_strip" not in reparsed.frontmatter
    assert "folded_indent" not in reparsed.frontmatter
    assert reparsed.frontmatter["keep_me"] == "unchanged"
    assert reparsed.body == "Body\n"
