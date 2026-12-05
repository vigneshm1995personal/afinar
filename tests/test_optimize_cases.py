"""Case split and coverage tests (spec §11)."""

from __future__ import annotations

from pathlib import Path

import pytest

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.cases import check_coverage, records_from_pack, split_cases
from skillgate_ai.optimize.config import load_optimize_yaml, resolve_roles

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"


def _authored_expanded():
    pack = load_case_pack(EXPANDED)
    assert pack is not None
    roles = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")["roles"]
    role_map, _ = resolve_roles(
        [c.id for c in pack.cases],
        traps=roles["trap"],
        guards=roles["guard"],
        file_roles=roles,
    )
    return records_from_pack(EXPANDED, pack, role_map)


def test_split_is_seeded_deterministic() -> None:
    authored = _authored_expanded()
    a = split_cases(authored, holdout=0.3, seed=42)
    b = split_cases(authored, holdout=0.3, seed=42)
    assert [r.id for r in a.held_out] == [r.id for r in b.held_out]


def test_split_differs_with_seed() -> None:
    authored = _authored_expanded()
    a = split_cases(authored, holdout=0.3, seed=1)
    b = split_cases(authored, holdout=0.3, seed=99)
    assert {r.id for r in a.held_out} != {r.id for r in b.held_out}


def test_split_stratified_by_role_family_level() -> None:
    authored = _authored_expanded()
    split = split_cases(authored, holdout=0.3, seed=0)
    assert split.per_role["trap"][1] >= 1
    assert split.per_role["guard"][1] >= 1


def test_holdout_uses_authored_cases_only() -> None:
    split = split_cases(_authored_expanded(), holdout=0.3, seed=0)
    for rec in split.held_out:
        assert rec.origin == "authored"


def test_payroll_expanded_split_one_trap_one_guard_held_out() -> None:
    split = split_cases(_authored_expanded(), holdout=0.3, seed=0)
    assert len(split.train) == 5
    assert len(split.held_out) == 2


def test_holdout_rounds_half_up() -> None:
    from skillgate_ai.optimize.cases import CaseRecord

    base = _authored_expanded()[0]
    traps = [
        CaseRecord(
            id=f"t{i}",
            skill=base.skill,
            role="trap",
            origin="authored",
            family=f"t{i}",
            split="train",
            case=base.case,
            files=base.files,
        )
        for i in range(3)
    ]
    split = split_cases(traps, holdout=0.5, seed=0)
    assert len(split.held_out) == 2


def test_min_coverage_refuses_below_min_cases_exit_2() -> None:
    authored = _authored_expanded()[:3]
    with pytest.raises(SkillGateError) as exc:
        check_coverage(authored, min_cases=6)
    assert exc.value.exit_code == 2


def test_each_role_needs_two_authored_cases() -> None:
    authored = _authored_expanded()
    traps = [r for r in authored if r.role == "trap"][:1]
    guards = [r for r in authored if r.role == "guard"]
    with pytest.raises(SkillGateError):
        check_coverage(traps + guards, min_cases=4)


def test_upstream_two_case_pack_refused_exit_2() -> None:
    recs = _authored_expanded()[:2]
    with pytest.raises(SkillGateError):
        check_coverage(recs, min_cases=6)


def test_min_cases_override_recorded_as_weakened_gate() -> None:
    from skillgate_ai.optimize.config import build_config

    cfg = build_config(EXPANDED, {"min_cases": 4, "dry_run": True})
    assert "min_cases=4" in cfg.weakened_gates
