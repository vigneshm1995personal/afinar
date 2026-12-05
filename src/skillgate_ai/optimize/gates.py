"""Anti-overfitting gates for optimize candidates."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from statistics import median
from typing import Any, Literal

from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import Goal, OptimizeConfig
from skillgate_ai.optimize.scoring import CaseRun

Verdict = Literal["primary", "second", "both"]


class ReasonCode(StrEnum):
    OK = "OK"
    PATH_NOT_EDITABLE = "PATH_NOT_EDITABLE"
    INVALID_SKILL = "INVALID_SKILL"
    FIXTURE_TEXT = "FIXTURE_TEXT"
    DIFF_TOO_LARGE = "DIFF_TOO_LARGE"
    DUPLICATE = "DUPLICATE"
    GUARD_REGRESSION = "GUARD_REGRESSION"
    NO_WIN = "NO_WIN"
    NOISE = "NOISE"
    NOT_CHEAPER = "NOT_CHEAPER"
    HELDOUT_DROP = "HELDOUT_DROP"
    JUDGE_DISAGREE = "JUDGE_DISAGREE"
    FINAL_SWEEP = "FINAL_SWEEP"
    BUDGET = "BUDGET"


@dataclass(frozen=True)
class GateOutcome:
    accepted: bool
    reason: ReasonCode
    gate: str
    detail: Mapping[str, Any]


def _run_passed(run: CaseRun, *, verdict: Verdict) -> bool:
    if verdict == "primary":
        return run.passed and not run.errored
    if verdict == "second":
        if run.second is None:
            return False
        return run.second.passed and not run.second.errored
    if run.second is None:
        return run.passed and not run.errored
    prim = run.passed and not run.errored
    sec = run.second.passed and not run.second.errored
    return prim and sec


def rate(runs: Sequence[CaseRun], ids: Collection[str], *, verdict: Verdict = "primary") -> float:
    id_set = set(ids)
    relevant = [r for r in runs if r.case_id in id_set]
    if not relevant:
        return 0.0
    passed = sum(1 for r in relevant if _run_passed(r, verdict=verdict))
    return passed / len(relevant)


def baseline_spread(runs: Sequence[CaseRun], ids: Collection[str], n: int) -> float:
    if n <= 1:
        return 0.0
    id_set = set(ids)
    per_run: dict[int, list[bool]] = {}
    for run in runs:
        if run.case_id not in id_set:
            continue
        per_run.setdefault(run.run_index, []).append(run.passed and not run.errored)
    if not per_run:
        return 0.0
    fractions = []
    for vals in per_run.values():
        fractions.append(sum(vals) / len(vals))
    if len(fractions) < 2:
        return 0.0
    return max(fractions) - min(fractions)


def noise_margin(
    base: Sequence[CaseRun], trap_ids: Collection[str], *, n: int, min_effect: float
) -> float:
    spread = baseline_spread(base, trap_ids, n)
    return max(min_effect, spread)


def guard_lock(
    base: Sequence[CaseRun],
    cand: Sequence[CaseRun],
    guard_ids: Collection[str],
    *,
    verdict: Verdict,
) -> bool:
    gid = set(guard_ids)
    for gid_one in gid:
        base_pass = sum(1 for r in base if r.case_id == gid_one and _run_passed(r, verdict=verdict))
        cand_pass = sum(1 for r in cand if r.case_id == gid_one and _run_passed(r, verdict=verdict))
        if cand_pass < base_pass:
            return False
    return True


def _trap_ids(recs: Sequence[CaseRecord]) -> list[str]:
    return [r.id for r in recs if r.role == "trap"]


def _guard_ids(recs: Sequence[CaseRecord]) -> list[str]:
    return [r.id for r in recs if r.role == "guard"]


def _median_tokens(runs: Sequence[CaseRun]) -> float:
    vals = [float(r.tokens_total or 0) for r in runs if r.tokens_total is not None]
    if not vals:
        return 0.0
    return float(median(vals))


def _token_spread(runs: Sequence[CaseRun]) -> float:
    vals = [float(r.tokens_total or 0) for r in runs if r.tokens_total is not None]
    if len(vals) < 2:
        return 0.0
    return max(vals) - min(vals)


def win_gate(
    goal: Goal,
    base: Sequence[CaseRun],
    cand: Sequence[CaseRun],
    confirm: Sequence[CaseRun],
    recs: Sequence[CaseRecord],
    cfg: OptimizeConfig,
    *,
    runs: int,
) -> GateOutcome:
    traps = _trap_ids([r for r in recs if r.split == "train"])
    train_guards = _guard_ids([r for r in recs if r.split == "train"])
    train_trap_base = rate(base, traps)
    if goal == "performance" and train_trap_base >= 1.0:
        return GateOutcome(
            accepted=False,
            reason=ReasonCode.NO_WIN,
            gate="win",
            detail={"message": "baseline already perfect"},
        )
    if train_guards and not guard_lock(base, cand, train_guards, verdict="primary"):
        return GateOutcome(
            accepted=False,
            reason=ReasonCode.GUARD_REGRESSION,
            gate="guard_lock_train",
            detail={},
        )
    margin = noise_margin(base, traps, n=runs, min_effect=cfg.min_effect)
    trap_base = rate(base, traps)
    trap_cand = rate(cand, traps)
    delta = trap_cand - trap_base
    if goal == "performance":
        if delta <= 0:
            return GateOutcome(
                accepted=False,
                reason=ReasonCode.NO_WIN,
                gate="win",
                detail={"delta": delta, "margin": margin},
            )
        if delta < margin:
            return GateOutcome(
                accepted=False,
                reason=ReasonCode.NOISE,
                gate="noise",
                detail={"delta": delta, "margin": margin},
            )
        confirm_traps = _trap_ids([r for r in recs if r.origin == "confirm"])
        if confirm_traps:
            confirm_rate = rate(confirm, confirm_traps)
            if confirm_rate < trap_base + margin:
                return GateOutcome(
                    accepted=False,
                    reason=ReasonCode.NOISE,
                    gate="confirmation",
                    detail={"confirm_rate": confirm_rate, "need": trap_base + margin},
                )
        return GateOutcome(accepted=True, reason=ReasonCode.OK, gate="win", detail={})
    if goal == "cost":
        all_train = [r.id for r in recs if r.split == "train"]
        if rate(cand, all_train) < rate(base, all_train):
            return GateOutcome(
                accepted=False,
                reason=ReasonCode.NO_WIN,
                gate="win",
                detail={},
            )
        base_med = _median_tokens([r for r in base if r.case_id in all_train])
        cand_med = _median_tokens([r for r in cand if r.case_id in all_train])
        if base_med <= 0:
            return GateOutcome(accepted=True, reason=ReasonCode.OK, gate="win", detail={})
        saving = 1.0 - (cand_med / base_med)
        if saving < cfg.min_saving:
            return GateOutcome(
                accepted=False,
                reason=ReasonCode.NOT_CHEAPER,
                gate="cost",
                detail={"saving": saving},
            )
        noise = _token_spread([r for r in base if r.case_id in all_train])
        if noise and saving * base_med <= noise:
            return GateOutcome(
                accepted=False,
                reason=ReasonCode.NOT_CHEAPER,
                gate="token_noise",
                detail={},
            )
        return GateOutcome(accepted=True, reason=ReasonCode.OK, gate="win", detail={})
    if goal == "model":
        if rate(cand, [r.id for r in recs if r.split == "train"]) < rate(
            base, [r.id for r in recs if r.split == "train"]
        ):
            return GateOutcome(
                accepted=False,
                reason=ReasonCode.NO_WIN,
                gate="win",
                detail={},
            )
        return GateOutcome(accepted=True, reason=ReasonCode.OK, gate="win", detail={})
    return GateOutcome(accepted=True, reason=ReasonCode.OK, gate="win", detail={})


def held_out_gate(
    base: Sequence[CaseRun],
    cand: Sequence[CaseRun],
    recs: Sequence[CaseRecord],
) -> GateOutcome:
    held = [r for r in recs if r.split == "held_out"]
    if not held:
        return GateOutcome(accepted=True, reason=ReasonCode.OK, gate="held_out", detail={})
    held_ids = [r.id for r in held]
    guards = _guard_ids(held)
    for verdict in ("primary", "second"):
        if guards and not guard_lock(base, cand, guards, verdict=verdict):
            return GateOutcome(
                accepted=False,
                reason=ReasonCode.GUARD_REGRESSION,
                gate="held_out_guard",
                detail={"verdict": verdict},
            )
        if rate(cand, held_ids, verdict=verdict) < rate(base, held_ids, verdict=verdict):
            return GateOutcome(
                accepted=False,
                reason=ReasonCode.HELDOUT_DROP,
                gate="held_out",
                detail={"verdict": verdict},
            )
    prim_ok = rate(cand, held_ids, verdict="primary") >= rate(base, held_ids, verdict="primary")
    sec_ok = rate(cand, held_ids, verdict="second") >= rate(base, held_ids, verdict="second")
    if prim_ok != sec_ok:
        return GateOutcome(
            accepted=False,
            reason=ReasonCode.JUDGE_DISAGREE,
            gate="held_out_judges",
            detail={},
        )
    return GateOutcome(accepted=True, reason=ReasonCode.OK, gate="held_out", detail={})


def likely_overfit(
    train_delta: float,
    held_out_delta: float,
    *,
    margin: float,
    gap: float,
) -> bool:
    if train_delta >= margin and held_out_delta <= 0:
        return True
    return (train_delta - held_out_delta) > gap
