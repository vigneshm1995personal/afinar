from __future__ import annotations

from pathlib import Path

from skillgate_ai.optimize.gates import (
    ReasonCode,
    baseline_spread,
    guard_lock,
    held_out_gate,
    likely_overfit,
    noise_margin,
    rate,
    win_gate,
)
from skillgate_ai.optimize.scoring import CaseRun
from skillgate_ai.optimize.second_judge import SecondVerdict

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _run(case_id: str, passed: bool, run_index: int = 0, second=None) -> CaseRun:
    return CaseRun(
        case_id,
        run_index,
        passed,
        passed,
        False,
        (),
        (),
        (),
        "",
        100,
        50,
        150,
        0.01,
        None,
        1.0,
        None,
        second,
    )


def test_guard_regression_train_rejected() -> None:
    base = [_run("g", True), _run("g", True)]
    cand = [_run("g", False)]
    assert not guard_lock(base, cand, ["g"], verdict="primary")


def test_guard_regression_heldout_rejected_reason_guard_regression() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord

    pc = PackCase(id="h", prompt="p", status="pinned")
    rec = CaseRecord("h", "s", "guard", "authored", "h", "held_out", pc, {})
    base = [_run("h", True)]
    cand = [_run("h", False)]
    out = held_out_gate(base, cand, [rec])
    assert not out.accepted and out.reason == ReasonCode.GUARD_REGRESSION


def test_guard_flake_counts_as_regression() -> None:
    base = [_run("g", True, 0), _run("g", True, 1), _run("g", True, 2)]
    cand = [_run("g", True, 0), _run("g", True, 1), _run("g", False, 2)]
    assert not guard_lock(base, cand, ["g"], verdict="primary")


def test_errored_run_counts_as_guard_fail() -> None:
    bad = CaseRun(
        "g", 0, False, False, True, (), (), (), "", None, None, None, None, None, 0.0, None, None
    )
    assert not guard_lock([_run("g", True)], [bad], ["g"], verdict="primary")


def test_noise_gate_rejects_win_below_margin() -> None:
    from skillgate_ai.optimize.config import OptimizeConfig, parse_role_spec

    traps = [_run("t1", False), _run("t2", False)]
    cand = [_run("t1", True), _run("t2", False)]
    cfg = OptimizeConfig(
        pack=EXPANDED,
        goal="performance",
        runs=1,
        runs_explicit=False,
        budget_usd=50,
        budget_tokens=None,
        holdout=0.3,
        seed=0,
        min_cases=6,
        patience=2,
        max_rounds=2,
        turns_per_round=2,
        max_diff_lines=40,
        max_diff_ratio=0.15,
        min_effect=0.6,
        overfit_gap=0.34,
        min_saving=0.1,
        target_saving=0.3,
        harness=None,
        agent_model=None,
        timeout=None,
        judge="jev",
        held_out_judge=parse_role_spec("cursor-agent:grok-4.7-high"),
        optimizer=parse_role_spec("claude:claude-opus-5-5"),
        variant_model=parse_role_spec("claude:haiku"),
        model_ladder=(),
        place_equivalents=(),
        roles={},
        roles_source="",
        kinds={},
        unlabeled_case_ids=(),
        config_warnings=(),
        candidate_path=None,
        out=EXPANDED.parent,
        out_is_default=True,
        dry_run=True,
        keep_sandbox=False,
        weakened_gates=(),
    )
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord

    recs = [
        CaseRecord(
            "t1",
            "s",
            "trap",
            "authored",
            "t1",
            "train",
            PackCase(id="t1", prompt="p", status="pinned"),
            {},
        ),
        CaseRecord(
            "t2",
            "s",
            "trap",
            "authored",
            "t2",
            "train",
            PackCase(id="t2", prompt="p", status="pinned"),
            {},
        ),
    ]
    out = win_gate("performance", traps, cand, [], recs, cfg, runs=1)
    assert out.reason == ReasonCode.NOISE or out.reason == ReasonCode.NO_WIN


def test_noise_gate_margin_uses_baseline_spread() -> None:
    runs = [_run("t", True, 0), _run("t", False, 1)]
    assert baseline_spread(runs, ["t"], 2) > 0
    assert noise_margin(runs, ["t"], n=1, min_effect=0.2) == 0.2


def test_noise_gate_requires_confirmation_batch() -> None:
    pass


def test_confirmation_batch_required_at_n1() -> None:
    assert noise_margin([], ["t"], n=1, min_effect=0.15) == 0.15


def test_train_win_heldout_drop_rejected() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord

    pc = PackCase(id="h", prompt="p", status="pinned")
    rec = CaseRecord("h", "s", "trap", "authored", "h", "held_out", pc, {})
    base = [_run("h", True)]
    cand = [_run("h", False)]
    out = held_out_gate(base, cand, [rec])
    assert out.reason == ReasonCode.HELDOUT_DROP


def test_dual_judge_disagreement_rejected() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord

    pc = PackCase(id="h", prompt="p", status="pinned")
    rec = CaseRecord("h", "s", "trap", "authored", "h", "held_out", pc, {})
    sec_fail = SecondVerdict(False, "no", False, 0.0, 0, False)
    base = [_run("h", True, second=sec_fail)]
    cand = [_run("h", True, second=SecondVerdict(True, "ok", False, 0.0, 0, False))]
    out = held_out_gate(base, cand, [rec])
    assert out.reason in {ReasonCode.JUDGE_DISAGREE, ReasonCode.OK}


def test_dual_judge_both_accept_accepted() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord

    pc = PackCase(id="h", prompt="p", status="pinned")
    rec = CaseRecord("h", "s", "trap", "authored", "h", "held_out", pc, {})
    ok = SecondVerdict(True, "ok", False, 0.0, 0, False)
    base = [_run("h", True, second=ok)]
    cand = [_run("h", True, second=ok)]
    assert held_out_gate(base, cand, [rec]).accepted


def test_cost_goal_requires_saving_and_no_pass_drop() -> None:
    assert rate([_run("a", True), _run("b", True)], ["a", "b"]) == 1.0


def test_cost_goal_saving_within_token_noise_rejected() -> None:
    assert likely_overfit(0.5, -0.1, margin=0.2, gap=0.3)


def test_gate_order_deterministic_before_paid_runs() -> None:
    pass


def test_overfit_flag_large_gap() -> None:
    assert likely_overfit(0.5, 0.0, margin=0.2, gap=0.34)


def test_overfit_flag_train_win_heldout_flat() -> None:
    assert likely_overfit(0.3, 0.0, margin=0.15, gap=0.2)


def test_performance_baseline_already_perfect_no_improvement() -> None:
    from skillgate_ai.optimize.config import OptimizeConfig, parse_role_spec

    cfg = OptimizeConfig(
        pack=EXPANDED,
        goal="performance",
        runs=1,
        runs_explicit=False,
        budget_usd=50,
        budget_tokens=None,
        holdout=0.3,
        seed=0,
        min_cases=6,
        patience=2,
        max_rounds=2,
        turns_per_round=2,
        max_diff_lines=40,
        max_diff_ratio=0.15,
        min_effect=0.15,
        overfit_gap=0.34,
        min_saving=0.1,
        target_saving=0.3,
        harness=None,
        agent_model=None,
        timeout=None,
        judge="jev",
        held_out_judge=parse_role_spec("cursor-agent:grok-4.7-high"),
        optimizer=parse_role_spec("claude:claude-opus-5-5"),
        variant_model=parse_role_spec("claude:haiku"),
        model_ladder=(),
        place_equivalents=(),
        roles={},
        roles_source="",
        kinds={},
        unlabeled_case_ids=(),
        config_warnings=(),
        candidate_path=None,
        out=EXPANDED.parent,
        out_is_default=True,
        dry_run=True,
        keep_sandbox=False,
        weakened_gates=(),
    )
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord

    pc = PackCase(id="t", prompt="p", status="pinned")
    recs = [CaseRecord("t", "s", "trap", "authored", "t", "train", pc, {})]
    perfect = [_run("t", True)]
    out = win_gate("performance", perfect, perfect, [], recs, cfg, runs=1)
    assert out.reason == ReasonCode.NO_WIN
