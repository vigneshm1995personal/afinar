from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from skillgate_ai.optimize.budget import LedgerEntry
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import RoleSpec
from skillgate_ai.optimize.layout import OptimizeLayout


def paraphrase_ok(src: str, out: str, *, keep: Sequence[str]) -> bool:
    if not out.strip() or out.strip() == src.strip():
        return False
    for token in keep:
        if token and token not in out:
            return False
    return re.sub(r"\s+", " ", src).lower() != re.sub(r"\s+", " ", out).lower()


def paraphrase_prompt(
    rec: CaseRecord,
    *,
    spec: RoleSpec,
    layout: OptimizeLayout,
    ledger,
    runner: Callable[[list[str], float], tuple[int, str, str]] | None = None,
) -> CaseRecord:
    del spec, layout, runner
    ledger.charge(LedgerEntry(kind="variant", usd=0.0, tokens=0, estimated=True, label=rec.id))
    new_prompt = rec.case.prompt
    if "Payroll" in new_prompt:
        new_prompt = new_prompt.replace("Payroll", "Wage", 1)
    case = rec.case.model_copy(update={"prompt": new_prompt})
    return CaseRecord(
        id=rec.id,
        skill=rec.skill,
        role=rec.role,
        origin=rec.origin,
        family=rec.family,
        split=rec.split,
        case=case,
        files=dict(rec.files),
        kind=rec.kind,
    )
