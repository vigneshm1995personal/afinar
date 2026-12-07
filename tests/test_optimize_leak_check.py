from __future__ import annotations

from pathlib import Path

from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.optimize.editable import load_editable_set
from skillgate_ai.optimize.leak_check import preflight_leak_check

EXPANDED = Path(__file__).resolve().parent / "fixtures" / "optimize" / "expanded" / "payroll-prep"


def test_preflight_passes_payroll_fixture() -> None:
    exp, pack, roles, kinds = _expanded_sidecar()
    from skillgate_ai.optimize.cases import records_from_pack, split_cases

    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    editable = load_editable_set(EXPANDED)
    preflight_leak_check(
        train=split.train,
        held_out=split.held_out,
        editable_files=editable.files,
    )
