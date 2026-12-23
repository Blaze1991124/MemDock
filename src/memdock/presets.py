"""Built-in Space Presets decoupling optional domain schemas from the MemDock core."""

from __future__ import annotations

from dataclasses import dataclass

from memdock.errors import ErrorCode, MemDockError


@dataclass(frozen=True)
class SpacePreset:
    """Immutable preset definition expanded at init/bind time."""

    name: str
    description: str
    allowed_extra_fields: tuple[str, ...]
    default_l0_guard: bool
    guidance_en: str
    guidance_zh: str

    def guidance(self, lang: str = "en") -> str:
        """Return preset guidance text for the requested language ('en' or 'zh')."""
        if lang == "en":
            return self.guidance_en
        if lang == "zh":
            return self.guidance_zh
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Invalid lang '{lang}'. Expected one of: en, zh.",
        )


_PRESET_LIST: tuple[SpacePreset, ...] = (
    SpacePreset(
        name="general",
        description="Lightweight personal knowledge base for any project or topic (zero extra fields).",
        allowed_extra_fields=(),
        default_l0_guard=False,
        guidance_en=(
            "Organize notes naturally across L0 (current active state and priorities), "
            "L1 (durable facts, decisions, and references), and L2 (detailed background material). "
            "Keep personal judgments marked visibility='private' out of shared deliverables unless explicitly approved."
        ),
        guidance_zh=(
            "按自然分层维护记忆：L0 记录当前状态与待办优先级，L1 沉淀长期有效的重要事实与结论，"
            "L2 存放详细参考资料；个人偏好通过 profile_hint 供顶层画像策展。"
            "默认 visibility='private' 的个人判断未经用户明确批准严禁写入团队共享文档或对外交付物。"
        ),
    ),
    SpacePreset(
        name="work-projects",
        description="Structured work project memory with ownership, review dates, and lifecycle evidence fields.",
        allowed_extra_fields=(
            "project",
            "scope_type",
            "scope_id",
            "project_id",
            "owner",
            "review_due",
            "fact_status",
            "evidence_status",
            "authority",
            "closed_at",
            "closure_evidence",
            "support_trigger",
            "superseded_by",
        ),
        default_l0_guard=False,
        guidance_en=(
            "Track active workstreams in L0, verified project facts and decisions in L1, and supporting material in L2. "
            "Use owner, review_due, fact_status, and evidence_status to keep project claims auditable. "
            "Enable --with-l0-guard if you want strict L0 section and open-todo invariant enforcement."
        ),
        guidance_zh=(
            "在 L0 跟踪当前推进中的工作项，在 L1 沉淀已核实的业务事实与决策，在 L2 保存详尽资料。"
            "善用 owner、review_due、fact_status、evidence_status 等字段保持结论可追溯；"
            "如需启用严格 L0 结构与待办上限守卫，请在 init/bind 时显式传入 --with-l0-guard。"
        ),
    ),
    SpacePreset(
        name="personal-life",
        description="High-privacy personal life, contacts, and life-event memory preset.",
        allowed_extra_fields=("category", "person", "event_date"),
        default_l0_guard=False,
        guidance_en=(
            "Store personal plans, routines, relationships, and milestones with category, person, and event_date metadata. "
            "Maintain strict privacy boundaries: treat all private cards as strictly personal context."
        ),
        guidance_zh=(
            "使用 category、person、event_date 记录个人计划、重要联系人与生活节点。"
            "严格遵守高隐私边界：所有 visibility='private' 卡片仅服务于当前用户个人参考，严禁外泄。"
        ),
    ),
    SpacePreset(
        name="investing",
        description="Investment research and thesis tracking with strict fact dating and anti-leak boundaries.",
        allowed_extra_fields=("ticker", "thesis_status", "horizon", "risk_level"),
        default_l0_guard=False,
        guidance_en=(
            "Track active theses with ticker, thesis_status, horizon, and risk_level. "
            "Always record business_fact_as_of for market or financial figures and never leak private investment judgments into shared outputs."
        ),
        guidance_zh=(
            "使用 ticker、thesis_status、horizon、risk_level 跟踪研究标的与投资逻辑。"
            "涉及行情或财务数据时务必严格标注 business_fact_as_of，且严禁将个人投资判断外泄到共享文档或对外内容。"
        ),
    ),
)

PRESETS: dict[str, SpacePreset] = {preset.name: preset for preset in _PRESET_LIST}


def get_preset(name: str) -> SpacePreset:
    """Return the built-in SpacePreset by name or raise INVALID_ARGUMENT."""
    if not isinstance(name, str) or not name.strip():
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Unknown preset. Expected one of: {', '.join(PRESETS)}.",
        )
    key = name.strip()
    preset = PRESETS.get(key)
    if preset is None:
        raise MemDockError(
            ErrorCode.INVALID_ARGUMENT,
            f"Unknown preset '{key}'. Expected one of: {', '.join(PRESETS)}.",
        )
    return preset


def list_presets() -> tuple[SpacePreset, ...]:
    """Return all built-in SpacePresets in canonical display order."""
    return _PRESET_LIST
