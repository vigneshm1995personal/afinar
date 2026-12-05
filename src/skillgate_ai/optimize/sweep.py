from __future__ import annotations

from typing import cast

from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path

from skillgate_ai.ingest import discover_skills
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import OptimizeConfig, Role
from skillgate_ai.optimize.gates import GateOutcome, ReasonCode, Verdict, guard_lock, rate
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


def _runs_for(
    scorer: Scorer,
    files: Mapping[str, str],
    cases: Sequence[CaseRecord],
    *,
    label: str,
) -> list[CaseRun]:
    del label
    return scorer.score(files, cases)


def _second_judge_finals(
    judge2: SecondJudge,
    runs: Sequence[CaseRun],
    recs: Sequence[CaseRecord],
    *,
    ledger,
) -> None:
    from skillgate_ai.optimize.budget import LedgerEntry

    final_ids = {r.id for r in recs if r.origin == "final"}
    for run in runs:
        if run.case_id not in final_ids:
            continue
        if run.second is not None:
            continue
        rec = next(r for r in recs if r.id == run.case_id)
        ledger.check("second_judge")
        run.second = judge2.verdict(rec, run)
        ledger.charge(
            LedgerEntry(
                kind="second_judge",
                usd=float(getattr(run.second, "usd", 0.0) or 0.027),
                tokens=int(getattr(run.second, "tokens", 0) or 0),
                estimated=bool(getattr(run.second, "estimated", True)),
                label=run.case_id,
            )
        )


def final_sweep(
    scorer: Scorer,
    judge2: SecondJudge,
    *,
    original: Mapping[str, str],
    candidate: Mapping[str, str],
    records: Sequence[CaseRecord],
    siblings: Mapping[Path, Sequence[CaseRecord]],
    cfg: OptimizeConfig,
) -> GateOutcome:
    goal = cfg.goal
    traps = [r.id for r in records if r.role == "trap" and r.origin == "authored"]
    guards = [r.id for r in records if r.role == "guard" and r.origin == "authored"]
    authored = [r for r in records if r.split in {"train", "held_out"} and r.origin == "authored"]
    finals = [r for r in records if r.origin == "final"]
    authored_and_final = list(authored) + list(finals)

    base_runs = _runs_for(scorer, original, authored_and_final, label="base")
    cand_runs = _runs_for(scorer, candidate, authored_and_final, label="cand")
    _second_judge_finals(judge2, base_runs, authored_and_final, ledger=scorer.ledger)
    _second_judge_finals(judge2, cand_runs, authored_and_final, ledger=scorer.ledger)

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
        sib_base = scorer.score_sibling(original, sib_path, list(sib_cases))
        sib_cand = scorer.score_sibling(candidate, sib_path, list(sib_cases))
        for verdict_str in ("primary", "second"):
            sib_verdict = cast(Verdict, verdict_str)
            if not guard_lock(sib_base, sib_cand, sib_guards, verdict=sib_verdict):
                return GateOutcome(
                    False,
                    ReasonCode.FINAL_SWEEP,
                    "sibling",
                    {"path": str(sib_path)},
                )

    total_cases = len(authored_and_final) + sib_count
    return GateOutcome(
        True,
        ReasonCode.OK,
        "final_sweep",
        {
            "cases": total_cases,
            "sibling_guards": sib_count,
            "siblings": [str(p) for p in siblings],
        },
    )
