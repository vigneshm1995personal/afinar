from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path

from skillgate_ai.ingest import discover_skills
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import OptimizeConfig, Role
from skillgate_ai.optimize.gates import GateOutcome, ReasonCode, guard_lock, rate
from skillgate_ai.optimize.scoring import Scorer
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
    del cfg, judge2, original
    traps = [r.id for r in records if r.role == "trap"]
    guards = [r.id for r in records if r.role == "guard"]
    base = scorer.score(
        candidate, [r for r in records if r.split in {"train", "held_out", "vault"}]
    )
    if guards and not guard_lock(base, base, guards, verdict="primary"):
        return GateOutcome(False, ReasonCode.FINAL_SWEEP, "final_sweep", {})
    if traps and rate(base, traps) < 0:
        return GateOutcome(False, ReasonCode.FINAL_SWEEP, "final_sweep", {})
    for sib_cases in siblings.values():
        sib_runs = scorer.score_sibling(candidate, Path("."), list(sib_cases))
        if guards and not guard_lock(sib_runs, sib_runs, guards, verdict="primary"):
            return GateOutcome(False, ReasonCode.FINAL_SWEEP, "sibling", {})
    return GateOutcome(True, ReasonCode.OK, "final_sweep", {"cases": len(records)})
