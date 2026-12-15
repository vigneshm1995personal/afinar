"""TypedDict shapes for default no-skill baseline payloads."""

from __future__ import annotations

from typing import TypedDict

SKILL_BELOW_NO_SKILL_WARNING = (
    "WARNING: skill scored below no-skill baseline by {pts:.1f} pts "
    "(skill {skill_pct:.0f}% vs no skill {none_pct:.0f}%)."
)


class ArmMetricsDict(TypedDict):
    wall_sec: float | None
    tokens_in: int | None
    tokens_out: int | None
    tokens_total: int | None
    cost_usd: float | None
    cost_note: str | None


class NoSkillCacheInfoDict(TypedDict):
    cached: bool
    key: str | None
    created_at: str | None
    source_run_id: str | None
    refreshed: bool
    uncacheable_reason: str | None
    note: str | None


class NoSkillArmDict(TypedDict):
    pass_rate_pct: float | None
    passed: dict[str, bool | None]
    metrics: ArmMetricsDict


class DeltasDict(TypedDict):
    quality_pts: float | None
    wall_sec: float | None
    tokens_in: int | None
    tokens_out: int | None
    tokens_total: int | None
    cost_usd: float | None


class NoSkillBaselineDict(TypedDict):
    schema: int
    status: str
    reason: str | None
    message: str | None
    comparison_only: bool
    cache: NoSkillCacheInfoDict
    skill: NoSkillArmDict | None
    no_skill: NoSkillArmDict | None
    deltas: DeltasDict | None
    matched_case_ids: list[str]
    regressed_case_ids: list[str]
    warning: str | None
    extra_cost_usd_this_run: float | None
