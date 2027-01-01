"""Default no-skill baseline comparison (cached) and per-arm metrics."""

from __future__ import annotations

import logging
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from afinar.engine import SuiteReport
from afinar.engine.models import infra_lost_sec
from afinar.errors import AGENT_TIMEOUT_MESSAGE, AfinarError
from afinar.gate import CheckResult, run_check
from afinar.history import append_no_skill_baseline
from afinar.no_skill_cache import (
    NoSkillCacheEntry,
    build_key_parts,
    cache_key,
    read_entry,
    write_entry,
)
from afinar.no_skill_format import format_metrics_line, format_no_skill_block
from afinar.no_skill_types import (
    SKILL_BELOW_NO_SKILL_WARNING,
    ArmMetricsDict,
    DeltasDict,
    NoSkillArmDict,
    NoSkillBaselineDict,
    NoSkillCacheInfoDict,
)
from afinar.path_traversal import PathTraversalError

logger = logging.getLogger(__name__)


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


def arm_metrics(
    usage: Mapping[str, object] | None,
    *,
    wall_sec: float | None,
) -> ArmMetricsDict:
    if not usage:
        return ArmMetricsDict(
            wall_sec=wall_sec,
            tokens_in=None,
            tokens_out=None,
            tokens_total=None,
            cost_usd=None,
            cost_note="unknown",
        )
    tin = _as_int(usage.get("tokens_in"))
    tout = _as_int(usage.get("tokens_out"))
    ttot = _as_int(usage.get("tokens_total"))
    if (tin is None or tin == 0) and (tout is None or tout == 0) and (ttot is None or ttot == 0):
        tin = tout = ttot = None
    label = usage.get("agent_cost_label")
    if isinstance(label, str) and label.strip():
        return ArmMetricsDict(
            wall_sec=wall_sec,
            tokens_in=tin,
            tokens_out=tout,
            tokens_total=ttot,
            cost_usd=None,
            cost_note=label,
        )
    cost_raw = usage.get("cost_usd")
    cost_usd: float | None
    cost_note: str | None
    zero_cost_no_tokens = cost_raw == 0.0 and tin is None and tout is None and ttot is None
    if usage.get("cost_unknown") is True or cost_raw is None or zero_cost_no_tokens:
        cost_usd = None
        cost_note = "unknown price"
    else:
        try:
            cost_usd = round(float(cast(float, cost_raw)), 6)
        except (TypeError, ValueError):
            cost_usd = None
            cost_note = "unknown price"
        else:
            cost_note = None
    return ArmMetricsDict(
        wall_sec=wall_sec,
        tokens_in=tin,
        tokens_out=tout,
        tokens_total=ttot,
        cost_usd=cost_usd,
        cost_note=cost_note,
    )


def metric_delta(
    skill: object | None,
    control: object | None,
    *,
    decimals: int,
) -> float | int | None:
    if skill is None or control is None:
        return None
    try:
        delta = float(cast(float, skill)) - float(cast(float, control))
    except (TypeError, ValueError):
        return None
    if decimals == 0:
        return int(round(delta))
    return round(delta, decimals)


def compute_deltas(
    skill: ArmMetricsDict,
    control: ArmMetricsDict,
    quality_pts: float | None,
) -> DeltasDict:
    return DeltasDict(
        quality_pts=quality_pts,
        wall_sec=metric_delta(skill.get("wall_sec"), control.get("wall_sec"), decimals=3),
        tokens_in=cast(
            int | None,
            metric_delta(skill.get("tokens_in"), control.get("tokens_in"), decimals=0),
        ),
        tokens_out=cast(
            int | None,
            metric_delta(skill.get("tokens_out"), control.get("tokens_out"), decimals=0),
        ),
        tokens_total=cast(
            int | None,
            metric_delta(skill.get("tokens_total"), control.get("tokens_total"), decimals=0),
        ),
        cost_usd=metric_delta(skill.get("cost_usd"), control.get("cost_usd"), decimals=6),
    )


def pass_map(report: SuiteReport | None) -> dict[str, bool | None]:
    if report is None:
        return {}
    return {task.task_id: task.passed for task in report.tasks}


def compare_pass_maps(
    skill: dict[str, bool | None],
    control: dict[str, bool | None],
) -> tuple[list[str], float | None, float | None, list[str]]:
    matched = sorted(
        cid
        for cid in skill
        if cid in control and skill[cid] is not None and control[cid] is not None
    )
    if not matched:
        return [], None, None, []
    skill_passed = sum(1 for cid in matched if skill[cid] is True)
    none_passed = sum(1 for cid in matched if control[cid] is True)
    skill_pct = round(100.0 * skill_passed / len(matched), 1)
    none_pct = round(100.0 * none_passed / len(matched), 1)
    regressed = [cid for cid in matched if skill[cid] is False and control[cid] is True]
    return matched, skill_pct, none_pct, regressed


def _arm_from_report(
    report: SuiteReport | None,
    passed_override: dict[str, bool | None] | None,
    *,
    wall_sec: float | None,
    matched: list[str],
) -> NoSkillArmDict:
    pmap = passed_override if passed_override is not None else pass_map(report)
    usage = report.usage_totals if report else None
    metrics = arm_metrics(usage, wall_sec=wall_sec)
    if not matched:
        rate = None
    else:
        ok = sum(1 for cid in matched if pmap.get(cid) is True)
        rate = round(100.0 * ok / len(matched), 1)
    return NoSkillArmDict(pass_rate_pct=rate, passed=dict(pmap), metrics=metrics)


def skipped_block(reason: str) -> NoSkillBaselineDict:
    return NoSkillBaselineDict(
        schema=1,
        status="skipped",
        reason=reason,
        message=None,
        comparison_only=True,
        cache=NoSkillCacheInfoDict(
            cached=False,
            key=None,
            created_at=None,
            source_run_id=None,
            refreshed=False,
            uncacheable_reason=None,
            note=None,
        ),
        skill=None,
        no_skill=None,
        deltas=None,
        matched_case_ids=[],
        regressed_case_ids=[],
        warning=None,
        extra_cost_usd_this_run=None,
    )


def unavailable_block(
    skill_result: CheckResult,
    *,
    reason: str,
    message: str | None,
    skill_wall_sec: float,
    refresh: bool,
    uncacheable_reason: str | None,
    cache_key_val: str | None,
) -> NoSkillBaselineDict:
    skill_map = pass_map(skill_result.report)
    matched, _, _, _ = compare_pass_maps(skill_map, {})
    skill_arm = _arm_from_report(
        skill_result.report, None, wall_sec=skill_wall_sec, matched=matched
    )
    return NoSkillBaselineDict(
        schema=1,
        status="unavailable",
        reason=reason,
        message=message,
        comparison_only=True,
        cache=NoSkillCacheInfoDict(
            cached=False,
            key=cache_key_val,
            created_at=None,
            source_run_id=None,
            refreshed=refresh,
            uncacheable_reason=uncacheable_reason,
            note=None,
        ),
        skill=skill_arm,
        no_skill=None,
        deltas=None,
        matched_case_ids=[],
        regressed_case_ids=[],
        warning=None,
        extra_cost_usd_this_run=None,
    )


def _ok_block(
    *,
    skill_result: CheckResult,
    skill_wall_sec: float,
    control_passed: dict[str, bool | None],
    control_metrics: ArmMetricsDict,
    cached: bool,
    cache_info: NoSkillCacheInfoDict,
    extra_cost: float | None,
) -> NoSkillBaselineDict:
    skill_map = pass_map(skill_result.report)
    matched, skill_pct, none_pct, regressed = compare_pass_maps(skill_map, control_passed)
    skill_arm = _arm_from_report(
        skill_result.report, skill_map, wall_sec=skill_wall_sec, matched=matched
    )
    skill_arm["pass_rate_pct"] = skill_pct
    none_arm = NoSkillArmDict(
        pass_rate_pct=none_pct,
        passed=dict(control_passed),
        metrics=control_metrics,
    )
    quality_delta = None
    if skill_pct is not None and none_pct is not None:
        quality_delta = round(skill_pct - none_pct, 1)
    deltas = compute_deltas(skill_arm["metrics"], none_arm["metrics"], quality_delta)
    warning = None
    if skill_pct is not None and none_pct is not None and skill_pct < none_pct:
        warning = SKILL_BELOW_NO_SKILL_WARNING.format(
            pts=none_pct - skill_pct,
            skill_pct=skill_pct,
            none_pct=none_pct,
        )
    return NoSkillBaselineDict(
        schema=1,
        status="ok",
        reason=None,
        message=None,
        comparison_only=True,
        cache=cache_info,
        skill=skill_arm,
        no_skill=none_arm,
        deltas=deltas,
        matched_case_ids=matched,
        regressed_case_ids=regressed,
        warning=warning,
        extra_cost_usd_this_run=extra_cost if not cached else 0.0,
    )


def run_default_baseline(
    pack: Path,
    skill_result: CheckResult,
    *,
    skill_wall_sec: float,
    harness: str | None,
    sandbox: str,
    model: str | None,
    timeout: int | None,
    temperature: float | None,
    reasoning_effort: str | None,
    no_judge: bool,
    refresh: bool,
    source: str = "cli",
) -> NoSkillBaselineDict:
    if skill_result.error or skill_result.report is None:
        return skipped_block("skill_arm_error")

    pack = pack.expanduser().resolve()
    parts, uncacheable = build_key_parts(pack, skill_result.report, sandbox=sandbox)
    key = cache_key(parts) if parts else None

    if key and not refresh:
        entry = read_entry(pack, key)
        if entry is not None:
            wall_raw = entry["metrics"].get("wall_sec")
            wall_cached = round(float(cast(float, wall_raw)), 3) if wall_raw is not None else None
            metrics = ArmMetricsDict(
                wall_sec=wall_cached,
                tokens_in=_as_int(entry["metrics"].get("tokens_in")),
                tokens_out=_as_int(entry["metrics"].get("tokens_out")),
                tokens_total=_as_int(entry["metrics"].get("tokens_total")),
                cost_usd=(
                    round(float(cast(float, entry["metrics"]["cost_usd"])), 6)
                    if entry["metrics"].get("cost_usd") is not None
                    else None
                ),
                cost_note=(
                    str(entry["metrics"]["cost_note"])
                    if entry["metrics"].get("cost_note") is not None
                    else None
                ),
            )
            created = entry.get("created_at")
            note = (
                f"Cached no-skill result from {created} (key {key}); cost $0 this run."
                if created
                else f"Cached no-skill result (key {key}); cost $0 this run."
            )
            cache_info = NoSkillCacheInfoDict(
                cached=True,
                key=key,
                created_at=created,
                source_run_id=entry.get("source_run_id"),
                refreshed=refresh,
                uncacheable_reason=uncacheable,
                note=note,
            )
            block = _ok_block(
                skill_result=skill_result,
                skill_wall_sec=skill_wall_sec,
                control_passed=dict(entry["passed"]),
                control_metrics=metrics,
                cached=True,
                cache_info=cache_info,
                extra_cost=0.0,
            )
            _maybe_append_history(pack, skill_result.run_id, block)
            return block

    control_wall: float | None = None
    control_result: CheckResult | None = None
    try:
        started = time.monotonic()
        control_result = run_check(
            pack,
            skill=None,
            harness=harness,
            sandbox=sandbox,
            model=model,
            timeout=timeout,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            source=source,
            no_judge=no_judge,
            eval_config_extra={"skill_arm": "none", "baseline_arm": "none"},
            comparison_only=True,
        )
        lost_sec = infra_lost_sec(control_result.report.tasks) if control_result.report else 0.0
        control_wall = round(time.monotonic() - started - lost_sec, 3)
    except (AfinarError, PathTraversalError, subprocess.TimeoutExpired, OSError) as exc:
        logger.exception("No-skill baseline failed: %s", exc)
        reason = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "error"
        block = unavailable_block(
            skill_result,
            reason=reason,
            message=str(exc)[:300],
            skill_wall_sec=skill_wall_sec,
            refresh=refresh,
            uncacheable_reason=uncacheable,
            cache_key_val=key,
        )
        _maybe_append_history(pack, skill_result.run_id, block)
        return block

    if control_result is None:
        return skipped_block("skill_arm_error")
    if control_result.error:
        msg = control_result.error.get("message")
        reason = "timeout" if msg == AGENT_TIMEOUT_MESSAGE else "error"
        block = unavailable_block(
            skill_result,
            reason=reason,
            message=msg,
            skill_wall_sec=skill_wall_sec,
            refresh=refresh,
            uncacheable_reason=uncacheable,
            cache_key_val=key,
        )
        _maybe_append_history(pack, skill_result.run_id, block)
        return block
    if control_result.exit_code == 2:
        block = unavailable_block(
            skill_result,
            reason="not_scored",
            message=None,
            skill_wall_sec=skill_wall_sec,
            refresh=refresh,
            uncacheable_reason=uncacheable,
            cache_key_val=key,
        )
        _maybe_append_history(pack, skill_result.run_id, block)
        return block

    report = control_result.report
    if report is None:
        return skipped_block("skill_arm_error")
    control_passed = pass_map(report)
    control_metrics = arm_metrics(report.usage_totals, wall_sec=control_wall)

    from afinar.history import _local_now

    created_at = _local_now().isoformat()
    cache_info = NoSkillCacheInfoDict(
        cached=False,
        key=key,
        created_at=created_at,
        source_run_id=control_result.run_id or None,
        refreshed=refresh,
        uncacheable_reason=uncacheable,
        note=None,
    )
    extra_cost = control_metrics.get("cost_usd")

    can_cache = (
        key is not None
        and parts is not None
        and control_result.error is None
        and control_result.exit_code in (0, 1)
        and not report.incomplete
    )
    if can_cache:
        cfg = report.config if isinstance(report.config, dict) else {}
        write_entry(
            pack,
            cast(
                NoSkillCacheEntry,
                {
                    "cache_key": key,
                    "key_parts": parts,
                    "created_at": created_at,
                    "source_run_id": control_result.run_id or "",
                    "control_model": str(cfg.get("model")) if cfg.get("model") else None,
                    "passed": dict(control_passed),
                    "metrics": dict(control_metrics),
                },
            ),
        )

    block = _ok_block(
        skill_result=skill_result,
        skill_wall_sec=skill_wall_sec,
        control_passed=control_passed,
        control_metrics=control_metrics,
        cached=False,
        cache_info=cache_info,
        extra_cost=extra_cost,
    )
    _maybe_append_history(pack, skill_result.run_id, block)
    return block


def _maybe_append_history(pack: Path, run_id: str, block: NoSkillBaselineDict) -> None:
    if block["status"] not in ("ok", "unavailable"):
        return
    rid = (run_id or "").strip()
    if not rid:
        return
    try:
        append_no_skill_baseline(pack, run_id=rid, block=block)
    except (OSError, PathTraversalError, ValueError):
        return


__all__ = [
    "ArmMetricsDict",
    "DeltasDict",
    "NoSkillBaselineDict",
    "SKILL_BELOW_NO_SKILL_WARNING",
    "arm_metrics",
    "compute_deltas",
    "format_metrics_line",
    "format_no_skill_block",
    "metric_delta",
    "pass_map",
    "run_default_baseline",
    "skipped_block",
]
