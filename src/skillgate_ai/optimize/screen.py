"""Cheap train-only screening before full candidate evaluation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.gates import GateOutcome, ReasonCode, guard_lock, rate
from skillgate_ai.optimize.scoring import Scorer


@dataclass(frozen=True)
class ScreenResult:
    passed: bool
    outcome: GateOutcome | None
    case_ids: tuple[str, ...]
    trap_ids: tuple[str, ...]
    guard_ids: tuple[str, ...]
    delta: float
    base_rate: float
    cand_rate: float
    guard_regressions: tuple[str, ...]
    runs: int


def _authored_train(records: Sequence[CaseRecord]) -> list[CaseRecord]:
    return [r for r in records if r.split == "train" and r.origin == "authored"]


def screen_set(state: Any) -> tuple[list[CaseRecord], list[str], list[str]]:
    records = state.all_records
    authored = _authored_train(records)
    baseline = state.baseline
    failing: list[CaseRecord] = []
    for rec in authored:
        if rec.role != "trap":
            continue
        runs = [r for r in baseline if r.case_id == rec.id]
        if any(not (r.passed and not r.errored) for r in runs):
            failing.append(rec)
    failing_families = {r.family for r in failing}
    trap_recs: list[CaseRecord] = list(failing)
    for rec in records:
        if rec.split != "train" or rec.origin != "round":
            continue
        if rec.family in failing_families:
            trap_recs.append(rec)
    guard_recs = [r for r in authored if r.role == "guard"]
    trap_ids_set = {r.id for r in trap_recs}
    guard_ids_set = {r.id for r in guard_recs}
    trap_ids_set | guard_ids_set
    for kind in ("normal", "edge", "failure"):
        kinds_present = {r.kind for r in authored if r.kind == kind}
        if not kinds_present:
            continue
        if any(r.kind == kind for r in trap_recs + guard_recs):
            continue
        guards_k = sorted(
            (r for r in authored if r.role == "guard" and r.kind == kind),
            key=lambda x: x.id,
        )
        if guards_k:
            guard_recs.append(guards_k[0])
            guard_ids_set.add(guards_k[0].id)
            continue
        traps_k = sorted(
            (r for r in authored if r.role == "trap" and r.kind == kind),
            key=lambda x: x.id,
        )
        if traps_k:
            trap_recs.append(traps_k[0])
            trap_ids_set.add(traps_k[0].id)
    seen: dict[str, CaseRecord] = {}
    for rec in trap_recs + guard_recs:
        seen.setdefault(rec.id, rec)
    out = list(seen.values())
    if not all(r.split == "train" for r in out):
        raise AssertionError("screen_set produced non-train record")
    trap_ids = sorted(r.id for r in out if r.role == "trap" or r.origin == "round")
    guard_ids = sorted(r.id for r in out if r.role == "guard")
    return out, trap_ids, guard_ids


def _baseline_runs(state: Any, case_id: str) -> list:
    return [r for r in state.baseline if r.case_id == case_id]


def screen_candidate(state: Any, cand: Any, scorer: Scorer) -> ScreenResult:
    records, trap_ids, guard_ids = screen_set(state)
    authored_traps = [r for r in _authored_train(state.all_records) if r.role == "trap"]
    failing = [
        r
        for r in authored_traps
        if any(not (br.passed and not br.errored) for br in _baseline_runs(state, r.id))
    ]
    empty_detail: dict[str, object] = {"message": "baseline already perfect"}
    if not failing:
        return ScreenResult(
            passed=False,
            outcome=GateOutcome(False, ReasonCode.NO_WIN, "screen", empty_detail),
            case_ids=tuple(),
            trap_ids=tuple(trap_ids),
            guard_ids=tuple(guard_ids),
            delta=0.0,
            base_rate=0.0,
            cand_rate=0.0,
            guard_regressions=tuple(),
            runs=0,
        )
    if not records:
        return ScreenResult(
            passed=False,
            outcome=GateOutcome(
                False, ReasonCode.NO_WIN, "screen", {"message": "empty screen set"}
            ),
            case_ids=tuple(),
            trap_ids=tuple(trap_ids),
            guard_ids=tuple(guard_ids),
            delta=0.0,
            base_rate=0.0,
            cand_rate=0.0,
            guard_regressions=tuple(),
            runs=0,
        )
    runs = scorer.score(cand.files, records, model=cand.model, indices=[0])
    guard_regressions: list[str] = []
    for gid in guard_ids:
        base_g = _baseline_runs(state, gid)
        if not base_g or not all(r.passed and not r.errored for r in base_g):
            continue
        cand_g = [r for r in runs if r.case_id == gid]
        if not cand_g or (cand_g[0].passed and not cand_g[0].errored):
            continue
        if scorer.runs > 1:
            extra = scorer.score(
                cand.files,
                [r for r in records if r.id == gid],
                model=cand.model,
                indices=list(range(1, scorer.runs)),
            )
            runs = runs + extra
            cand_g = [r for r in runs if r.case_id == gid]
        if not guard_lock(state.baseline, cand_g, [gid], verdict="primary"):
            guard_regressions.append(gid)
    if guard_regressions:
        detail = {
            "screen": True,
            "guard_regressions": guard_regressions,
            "case_ids": [r.id for r in records],
        }
        return ScreenResult(
            passed=False,
            outcome=GateOutcome(False, ReasonCode.GUARD_REGRESSION, "screen_guard", detail),
            case_ids=tuple(r.id for r in records),
            trap_ids=tuple(trap_ids),
            guard_ids=tuple(guard_ids),
            delta=0.0,
            base_rate=0.0,
            cand_rate=0.0,
            guard_regressions=tuple(guard_regressions),
            runs=len(runs),
        )
    authored_trap_ids = [
        r.id
        for r in _authored_train(state.all_records)
        if r.role == "trap" and r.id in trap_ids
    ]
    base_rate = rate(state.baseline, authored_trap_ids)
    cand_rate = rate(runs, trap_ids)
    delta = cand_rate - base_rate
    detail = {
        "screen": True,
        "delta": delta,
        "base_rate": base_rate,
        "cand_rate": cand_rate,
        "case_ids": [r.id for r in records],
        "guard_regressions": guard_regressions,
    }
    if delta <= 0:
        return ScreenResult(
            passed=False,
            outcome=GateOutcome(False, ReasonCode.NO_WIN, "screen", detail),
            case_ids=tuple(r.id for r in records),
            trap_ids=tuple(trap_ids),
            guard_ids=tuple(guard_ids),
            delta=delta,
            base_rate=base_rate,
            cand_rate=cand_rate,
            guard_regressions=tuple(),
            runs=len(runs),
        )
    return ScreenResult(
        passed=True,
        outcome=None,
        case_ids=tuple(r.id for r in records),
        trap_ids=tuple(trap_ids),
        guard_ids=tuple(guard_ids),
        delta=delta,
        base_rate=base_rate,
        cand_rate=cand_rate,
        guard_regressions=tuple(),
        runs=len(runs),
    )
