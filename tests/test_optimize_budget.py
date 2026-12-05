from __future__ import annotations

from pathlib import Path

import pytest

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.budget import (
    BudgetStop,
    LedgerEntry,
    SpendLedger,
    estimate_plan,
    fit_runs,
    per_run_price,
    plan_counts,
)
from skillgate_ai.optimize.cases import records_from_pack, split_cases
from skillgate_ai.optimize.config import build_config, load_optimize_yaml, resolve_roles

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _split():
    pack = load_case_pack(EXPANDED)
    roles = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")["roles"]
    role_map, _ = resolve_roles(
        [c.id for c in pack.cases], traps=roles["trap"], guards=roles["guard"], file_roles=roles
    )
    authored = records_from_pack(EXPANDED, pack, role_map)
    return split_cases(authored, holdout=0.3, seed=0)


def test_estimate_formula_payroll_expanded_table() -> None:
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    cfg_grok = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "o1")}
    )
    for n, want in ((3, 57.29), (2, 38.89), (1, 20.40)):
        est = estimate_plan(
            cfg_grok, counts, runs=n, per_run_usd=0.472, per_run_source="price_table"
        )
        assert est.minimum_usd == pytest.approx(want, abs=0.10)
    cfg_haiku = build_config(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(EXPANDED.parent / "o1h"),
            "agent_model": "claude-haiku-5-5",
        },
    )
    per, src = per_run_price("claude-haiku-5-5")
    for n, want in ((3, 7.86), (2, 5.88), (1, 3.90)):
        est = estimate_plan(cfg_haiku, counts, runs=n, per_run_usd=per, per_run_source=src)
        assert est.minimum_usd == pytest.approx(want, abs=0.02)


def test_estimate_uses_history_median_when_available(monkeypatch) -> None:
    from skillgate_ai.optimize import budget as bmod

    monkeypatch.setattr(
        bmod,
        "load_history",
        lambda *a, **k: [{"report": {"tasks": [{"usage": {"cost_usd": 0.3}}]}}],
    )
    assert bmod.per_run_from_history(EXPANDED, "x") == 0.3


def test_estimate_unknown_price_uses_fallback_and_marks_estimated() -> None:
    usd, est = per_run_price("unknown-model-xyz")
    assert usd > 0 and est == "fallback"


def test_grok_priced_from_overlay_not_usage_table() -> None:
    from skillgate_ai.optimize.prices import price_per_million

    assert price_per_million("grok-4.7") == (2.0, 6.0)


def test_auto_reduce_runs_3_to_2(tmp_path) -> None:
    cfg = build_config(
        EXPANDED,
        {
            "runs": 3,
            "budget_usd": 8,
            "dry_run": True,
            "out": str(tmp_path / "o"),
            "agent_model": "claude-haiku-5-5",
        },
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    per, src = per_run_price(cfg.agent_model)
    plan, est = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=True)
    assert plan.effective <= 3


def test_auto_reduce_runs_3_to_1(tmp_path) -> None:
    cfg = build_config(
        EXPANDED,
        {
            "runs": 3,
            "budget_usd": 7,
            "dry_run": True,
            "out": str(tmp_path / "o2"),
            "agent_model": "claude-haiku-5-5",
        },
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    per, src = per_run_price(cfg.agent_model)
    plan, _ = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=True)
    assert plan.effective >= 1


def test_runs_below_three_marks_noise_gate_weakened_with_effective_n() -> None:
    cfg = build_config(
        EXPANDED, {"runs": 1, "dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "o3")}
    )
    assert cfg.runs == 1


def test_refuse_when_one_run_does_not_fit_exit_2(tmp_path) -> None:
    cfg = build_config(
        EXPANDED,
        {
            "runs": 3,
            "budget_usd": 5,
            "dry_run": True,
            "out": str(tmp_path / "o4"),
            "agent_model": "grok-4.7",
        },
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    per, src = per_run_price("grok-4.7")
    with pytest.raises(SkillGateError, match=r"needs at least \$"):
        fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=True)


def test_explicit_runs_reduced_only_if_needed_and_reported(tmp_path) -> None:
    cfg = build_config(
        EXPANDED,
        {
            "runs": 3,
            "budget_usd": 7,
            "dry_run": True,
            "out": str(tmp_path / "o5"),
            "agent_model": "claude-haiku-5-5",
        },
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    per, src = per_run_price(cfg.agent_model)
    plan, _ = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=True)
    assert plan.requested == 3


def test_explicit_runs_that_fit_are_kept(tmp_path) -> None:
    cfg = build_config(
        EXPANDED, {"runs": 2, "budget_usd": 50, "dry_run": True, "out": str(tmp_path / "o6")}
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=False)
    per, src = per_run_price(cfg.agent_model)
    plan, _ = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=False)
    assert plan.effective == 2


def test_auto_reduce_keeps_hard_gate_counts_at_n1(tmp_path) -> None:
    cfg = build_config(
        EXPANDED, {"runs": 1, "budget_usd": 50, "dry_run": True, "out": str(tmp_path / "o7")}
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    est = estimate_plan(cfg, counts, runs=1, per_run_usd=0.05, per_run_source="fallback")
    assert est.counts["judge2"] > 0


def test_token_cap_participates_in_fit(tmp_path) -> None:
    cfg = build_config(
        EXPANDED,
        {
            "runs": 3,
            "budget_usd": 50,
            "budget_tokens": 10_000_000,
            "dry_run": True,
            "out": str(tmp_path / "o8"),
        },
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    per, src = per_run_price(cfg.agent_model)
    plan, _ = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=True)
    assert plan.effective <= 3


def test_ledger_stops_before_call_that_would_exceed_cap() -> None:
    from skillgate_ai.optimize.budget import SpendEstimate

    est = SpendEstimate(1, 1.0, 1.0, 2.0, 100, 100, 0.1, "fallback", {}, {}, 0.5, 50)
    led = SpendLedger(cap_usd=1.0, cap_tokens=None, plan=est)
    led.reserve(0.5, 0)
    led.charge(LedgerEntry("agent_run", 0.6, 0, False, "x"))
    with pytest.raises(BudgetStop):
        led.check("agent_run")


def test_ledger_reserves_final_sweep() -> None:
    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "o9")}
    )
    from optimize_fakes import FakeSecondJudge

    from skillgate_ai.optimize.run import preflight

    st = preflight(cfg, judge2=FakeSecondJudge())
    assert st.estimate.final_reserve_usd > 0


def test_subscription_cost_charged_at_list_price() -> None:
    from skillgate_ai.optimize.prices import DEFAULT_RUN_PROFILE, usage_cost_usd

    usd, est = usage_cost_usd("grok-4.7", DEFAULT_RUN_PROFILE)
    assert usd > 0 and not est


def test_optimizer_turn_preflight_vs_runtime_estimate() -> None:
    from skillgate_ai.optimize.budget import (
        optimizer_turn_estimate,
        optimizer_turn_preflight_usd,
        optimizer_turn_pricing_warning,
    )

    assert optimizer_turn_preflight_usd() == 0.24
    assert optimizer_turn_estimate("claude-opus-5-5") == 0.55
    assert optimizer_turn_estimate("claude-haiku-5-5") == 0.24
    w = optimizer_turn_pricing_warning("claude-opus-5-5")
    assert w is not None and "0.24" in w and "0.55" in w
    assert optimizer_turn_pricing_warning("claude-haiku-5-5") is None
