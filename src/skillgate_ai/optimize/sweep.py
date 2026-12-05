from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import cast

from skillgate_ai.ingest import discover_skills
from skillgate_ai.optimize.budget import BudgetStop
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import OptimizeConfig, Role
from skillgate_ai.optimize.gates import (
    GateOutcome,
    ReasonCode,
    Verdict,
    _run_passed,
    guard_lock,
    rate,
)
from skillgate_ai.optimize.scoring import CaseRun, Scorer
from skillgate_ai.optimize.second_judge import SecondJudge


def sibling_guard_cases(
    source_pack: Path,
    roles_for: Callable[[Path], Mapping[str, Role]],
    *,
    skip: Collection[Path],
) -> dict[Path, list[CaseRecord]]:
    out: dict[Path, list[CaseRecord]] = {}
    parent = source_pack.parent
    if not parent.is_dir():
        return out
    skip_res = {p.resolve() for p in skip}
    for skill in discover_skills(parent):
        path = Path(skill.path)
        if path.resolve() == source_pack.resolve():
            continue
        if path.name.startswith("."):
            continue
        if any(
            str(path.resolve()).startswith(str(s) + "/") or path.resolve() == s for s in skip_res
        ):
            continue
        roles = roles_for(path)
        guards = [cid for cid, role in roles.items() if role == "guard"]
        if guards:
            from skillgate_ai.case_pack.store import load_case_pack
            from skillgate_ai.optimize.cases import records_from_pack

            pack = load_case_pack(path)
            if pack:
                recs = [r for r in records_from_pack(path, pack, roles) if r.id in guards]
                if recs:
                    out[path] = recs
    return out


def _second_judge_runs(
    judge2: SecondJudge,
    runs: Sequence[CaseRun],
    recs: Sequence[CaseRecord],
    *,
    ledger,
) -> None:
    from skillgate_ai.optimize.second_judge import judge_and_charge

    for run in runs:
        if run.second is not None:
            continue
        rec = next(r for r in recs if r.id == run.case_id)
        judge_and_charge(judge2, rec, run, ledger)


def _adaptive_pair(
    scorer: Scorer,
    judge2: SecondJudge,
    base_files: Mapping[str, str],
    cand_files: Mapping[str, str],
    cases: Sequence[CaseRecord],
    *,
    score: Callable[..., list[CaseRun]],
    ledger,
    adaptive: bool,
) -> tuple[list[CaseRun], list[CaseRun], bool]:
    n = scorer.runs
    if not adaptive or n == 1:
        base = score(base_files, cases)
        cand = score(cand_files, cases)
        _second_judge_runs(judge2, base, cases, ledger=ledger)
        _second_judge_runs(judge2, cand, cases, ledger=ledger)
        return base, cand, False

    base = score(base_files, cases, indices=[0])
    cand = score(cand_files, cases, indices=[0])
    _second_judge_runs(judge2, base, cases, ledger=ledger)
    _second_judge_runs(judge2, cand, cases, ledger=ledger)

    base0 = {(r.case_id, r.run_index): r for r in base}
    cand0 = {(r.case_id, r.run_index): r for r in cand}
    differ: list[str] = []
    for rec in cases:
        cid = rec.id
        br = base0.get((cid, 0))
        cr = cand0.get((cid, 0))
        if br is None or cr is None:
            differ.append(cid)
            continue
        if _run_passed(br, verdict="primary") != _run_passed(cr, verdict="primary") or _run_passed(
            br, verdict="second"
        ) != _run_passed(cr, verdict="second"):
            differ.append(cid)

    if not differ:
        return base, cand, False

    diff_recs = [r for r in cases if r.id in differ]
    truncated = False
    try:
        base_ext = score(base_files, diff_recs, indices=range(1, n))
        cand_ext = score(cand_files, diff_recs, indices=range(1, n))
        _second_judge_runs(judge2, base_ext, diff_recs, ledger=ledger)
        _second_judge_runs(judge2, cand_ext, diff_recs, ledger=ledger)
        base = [*base, *base_ext]
        cand = [*cand, *cand_ext]
    except BudgetStop:
        truncated = True
    return base, cand, truncated


def final_sweep(
    scorer: Scorer,
    judge2: SecondJudge,
    *,
    original: Mapping[str, str],
    candidate: Mapping[str, str],
    records: Sequence[CaseRecord],
    siblings: Mapping[Path, Sequence[CaseRecord]],
    cfg: OptimizeConfig,
    adaptive: bool = True,
) -> GateOutcome:
    goal = cfg.goal
    traps = [r.id for r in records if r.role == "trap" and r.origin == "authored"]
    guards = [r.id for r in records if r.role == "guard" and r.origin == "authored"]
    authored = [r for r in records if r.split in {"train", "held_out"} and r.origin == "authored"]
    finals = [r for r in records if r.origin == "final"]

    base_auth = scorer.score(original, authored)
    cand_auth = scorer.score(candidate, authored)

    base_fin: list[CaseRun] = []
    cand_fin: list[CaseRun] = []
    adaptive_truncated = False
    if finals:
        base_fin, cand_fin, truncated = _adaptive_pair(
            scorer,
            judge2,
            original,
            candidate,
            finals,
            score=scorer.score,
            ledger=scorer.ledger,
            adaptive=adaptive,
        )
        adaptive_truncated = adaptive_truncated or truncated

    base_runs = base_auth + base_fin
    cand_runs = cand_auth + cand_fin

    for verdict_str in ("primary", "second"):
        verdict = cast(Verdict, verdict_str)
        if guards and not guard_lock(base_runs, cand_runs, guards, verdict=verdict):
            return GateOutcome(False, ReasonCode.FINAL_SWEEP, "final_sweep", {"verdict": verdict})
        if (
            traps
            and goal != "cost"
            and rate(cand_runs, traps, verdict=verdict) < rate(base_runs, traps, verdict=verdict)
        ):
            return GateOutcome(
                False,
                ReasonCode.FINAL_SWEEP,
                "final_sweep",
                {"verdict": verdict, "trap_rate": rate(cand_runs, traps, verdict=verdict)},
            )
        prim_trap_ok = not traps or rate(cand_runs, traps, verdict="primary") >= rate(
            base_runs, traps, verdict="primary"
        )
        sec_trap_ok = not traps or rate(cand_runs, traps, verdict="second") >= rate(
            base_runs, traps, verdict="second"
        )
        if prim_trap_ok != sec_trap_ok and traps:
            return GateOutcome(False, ReasonCode.JUDGE_DISAGREE, "final_sweep", {})

    sib_count = 0
    for sib_path, sib_cases in siblings.items():
        sib_count += len(sib_cases)
        sib_guards = [r.id for r in sib_cases if r.role == "guard"]
        if not sib_guards:
            continue

        def _score_sib(
            base_files: Mapping[str, str],
            cases: Sequence[CaseRecord],
            *,
            indices: Sequence[int] | None = None,
            sibling: Path = sib_path,
        ) -> list[CaseRun]:
            return scorer.score_sibling(base_files, sibling, list(cases), indices=indices)

        sib_base, sib_cand, truncated = _adaptive_pair(
            scorer,
            judge2,
            original,
            candidate,
            list(sib_cases),
            score=_score_sib,
            ledger=scorer.ledger,
            adaptive=adaptive,
        )
        adaptive_truncated = adaptive_truncated or truncated
        for verdict_str in ("primary", "second"):
            sib_verdict = cast(Verdict, verdict_str)
            if not guard_lock(sib_base, sib_cand, sib_guards, verdict=sib_verdict):
                return GateOutcome(
                    False,
                    ReasonCode.FINAL_SWEEP,
                    "sibling",
                    {"path": str(sib_path)},
                )

    total_cases = len(authored) + len(finals) + sib_count
    return GateOutcome(
        True,
        ReasonCode.OK,
        "final_sweep",
        {
            "cases": total_cases,
            "sibling_guards": sib_count,
            "siblings": [str(p) for p in siblings],
            "adaptive_truncated": adaptive_truncated,
        },
    )
