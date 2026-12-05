"""Case split and coverage tests (spec §11)."""

from __future__ import annotations

from pathlib import Path

import pytest
from optimize_cases_util import (
    five_case_kind_train_miss_pack,
    half_up_trap_pack,
    six_case_floor_pack,
    six_case_phase_b_skip_pack,
    six_case_uncoverable_pack,
)
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.cases import (
    KIND_COVERAGE_HINT,
    _split_coverage_error,
    check_coverage,
    records_from_pack,
    split_cases,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"


def _authored_expanded():
    exp, pack, role_map, kinds = _expanded_sidecar()
    return records_from_pack(exp, pack, role_map, kinds=kinds)


def test_split_is_seeded_deterministic() -> None:
    authored = _authored_expanded()
    a = split_cases(authored, holdout=0.3, seed=42)
    b = split_cases(authored, holdout=0.3, seed=42)
    assert [r.id for r in a.held_out] == [r.id for r in b.held_out]


def test_split_differs_with_seed() -> None:
    import random as random_mod
    from unittest.mock import patch

    authored = _authored_expanded()
    seeds_seen: list[str] = []
    original = random_mod.Random

    class CaptureRandom(original):
        def __init__(self, seed=None):
            if isinstance(seed, str) and seed.endswith(":split"):
                seeds_seen.append(seed)
            super().__init__(seed)

    held_sets: list[frozenset[str]] = []
    for seed in range(8):
        with patch("skillgate_ai.optimize.cases.random.Random", CaptureRandom):
            split = split_cases(authored, holdout=0.3, seed=seed)
        assert seeds_seen[-1] == f"{seed}:split"
        held_sets.append(frozenset(r.id for r in split.held_out))
    assert len({s for s in held_sets}) > 1


def test_split_stratified_by_role_family_level() -> None:
    authored = _authored_expanded()
    split = split_cases(authored, holdout=0.3, seed=0)
    assert split.per_role["trap"][1] >= 1
    assert split.per_role["guard"][1] >= 1


def test_holdout_uses_authored_cases_only() -> None:
    split = split_cases(_authored_expanded(), holdout=0.3, seed=0)
    for rec in split.held_out:
        assert rec.origin == "authored"


def test_payroll_split_counts_with_kinds() -> None:
    split = split_cases(_authored_expanded(), holdout=0.3, seed=0)
    assert len(split.train) == 6
    assert len(split.held_out) == 3
    assert split.per_role["trap"] == (3, 2)
    assert split.per_role["guard"] == (3, 1)
    assert split.per_kind["normal"] == (2, 1)
    assert split.per_kind["edge"] == (3, 1)
    assert split.per_kind["failure"] == (1, 1)
    assert split.floor_added == ()


def test_holdout_rounds_half_up() -> None:
    from skillgate_ai.optimize.cases import _clamp_holdout

    assert _clamp_holdout(3, 0.5) == 2
    split = split_cases(half_up_trap_pack(), holdout=0.5, seed=0)
    assert split.per_role["trap"][1] == 2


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


def test_each_kind_needs_two_authored_cases() -> None:
    authored = _authored_expanded()
    only_failure = [r for r in authored if r.kind != "failure"] + [
        r for r in authored if r.kind == "failure"
    ][:1]
    with pytest.raises(SkillGateError) as exc:
        check_coverage(only_failure, min_cases=4)
    assert "Each case kind needs at least two" in str(exc.value)
    assert exc.value.hint and "failure case feeds bad input" in exc.value.hint


def test_split_every_kind_and_role_in_both_splits() -> None:
    authored = _authored_expanded()
    for seed in range(50):
        split = split_cases(authored, holdout=0.3, seed=seed)
        for kind in ("normal", "edge", "failure"):
            assert split.per_kind[kind][0] >= 1 and split.per_kind[kind][1] >= 1
        assert split.per_role["trap"][0] >= 1 and split.per_role["trap"][1] >= 1
        assert split.per_role["guard"][0] >= 1 and split.per_role["guard"][1] >= 1


def test_split_with_kinds_seeded_deterministic() -> None:
    import random as random_mod
    from unittest.mock import patch

    authored = _authored_expanded()
    seeds: list[str] = []
    original = random_mod.Random

    class CaptureRandom(original):
        def __init__(self, seed=None):
            if isinstance(seed, str) and seed.endswith(":split"):
                seeds.append(seed)
            super().__init__(seed)

    with patch("skillgate_ai.optimize.cases.random.Random", CaptureRandom):
        a = split_cases(authored, holdout=0.3, seed=7)
        b = split_cases(authored, holdout=0.3, seed=7)
    assert [r.id for r in a.held_out] == [r.id for r in b.held_out]
    assert seeds and seeds[0] == "7:split"


def test_payroll_split_ids_pinned() -> None:
    split = split_cases(_authored_expanded(), holdout=0.3, seed=0)
    assert sorted(r.id for r in split.held_out) == sorted(
        [
            "alaska-two-long-days-daily-overtime",
            "nevada-lower-wage-daily-overtime",
            "ohio-missing-clock-out-flagged",
        ]
    )


def test_split_kind_floor_grows_held_out() -> None:
    split = split_cases(six_case_floor_pack(), holdout=0.3, seed=0)
    assert len(split.floor_added) == 1
    assert len(split.held_out) == 3
    assert split.per_role["trap"][0] >= 1 and split.per_role["guard"][0] >= 1


def test_split_phase_b_never_takes_last_train_case_of_a_kind() -> None:
    split = split_cases(six_case_phase_b_skip_pack(), holdout=0.5, seed=0)
    train = {r.id for r in split.train}
    assert "c0" in train and "c2" in train
    assert split.per_role["trap"][1] == 1
    for kind in ("normal", "edge", "failure"):
        assert split.per_kind[kind][0] >= 1 and split.per_kind[kind][1] >= 1


def test_split_kind_uncoverable_refused() -> None:
    from skillgate_ai.optimize.cases import ROLE_COVERAGE_HINT

    recs = six_case_uncoverable_pack()
    err = _split_coverage_error(recs, set())
    assert "Missing from held-out: normal, edge, failure" in str(err)
    assert err.hint == KIND_COVERAGE_HINT
    with pytest.raises(SkillGateError) as exc:
        split_cases(recs, holdout=0.7, seed=0)
    assert exc.value.exit_code == 2
    assert exc.value.hint == ROLE_COVERAGE_HINT
    assert str(exc.value) == (
        "Each role must appear in both train and held-out. "
        "Missing from train: none. Missing from held-out: trap."
    )
    with pytest.raises(SkillGateError) as kind_exc:
        split_cases(five_case_kind_train_miss_pack(), holdout=0.3, seed=0)
    assert kind_exc.value.exit_code == 2
    assert kind_exc.value.hint == KIND_COVERAGE_HINT
    assert str(kind_exc.value) == (
        "Each case kind must appear in both train and held-out. "
        "Missing from train: normal. Missing from held-out: none."
    )
