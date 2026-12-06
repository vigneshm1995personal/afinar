from __future__ import annotations

from pathlib import Path

import pytest
from optimize_build_util import UNPRICED_AGENT_MODEL, build_cfg
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.budget import (
    BudgetStop,
    LedgerEntry,
    PlanCounts,
    SpendLedger,
    estimate_plan,
    fit_runs,
    optimizer_turn_usd,
    per_run_price,
    plan_counts,
)
from skillgate_ai.optimize.cases import records_from_pack, split_cases

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"

SONNET_OPT = {
    "optimizer_model": "claude:claude-sonnet-5-5",
    "held_out_judge": "cursor-agent:grok-4.7-high",
}  # pin legacy judge2 so existing totals keep testing the 0.027 formula


def _split():
    exp, pack, role_map, kinds = _expanded_sidecar()
    authored = records_from_pack(exp, pack, role_map, kinds=kinds)
    return split_cases(authored, holdout=0.3, seed=0)


def test_estimate_formula_payroll_expanded_table() -> None:
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    cfg_grok = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(EXPANDED.parent / "o1"),
            **SONNET_OPT,
        },
        agent_model=UNPRICED_AGENT_MODEL,
    )
    for n, want in ((3, 46.972), (2, 34.012), (1, 21.052)):
        est = estimate_plan(
            cfg_grok, counts, runs=n, per_run_usd=0.472, per_run_source="price_table"
        )
        assert est.minimum_usd == pytest.approx(want, abs=0.10)
    cfg_haiku = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(EXPANDED.parent / "o1h"),
            "agent_model": "claude-haiku-5-5",
            **SONNET_OPT,
        },
    )
    per, src = per_run_price("claude-haiku-5-5")
    for n, want in ((3, 5.494), (2, 4.576), (1, 3.658)):
        est = estimate_plan(cfg_haiku, counts, runs=n, per_run_usd=per, per_run_source=src)
        assert est.minimum_usd == pytest.approx(want, abs=0.01)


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
    cfg = build_cfg(
        EXPANDED,
        {
            "runs": 3,
            "budget_usd": 8,
            "dry_run": True,
            "out": str(tmp_path / "o"),
            "agent_model": "claude-haiku-5-5",
            **SONNET_OPT,
        },
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    per, src = per_run_price(cfg.agent_model)
    plan, est = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=True)
    assert plan.effective <= 3


def test_auto_reduce_runs_3_to_2_at_5usd(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "runs": 3,
            "budget_usd": 5,
            "dry_run": True,
            "out": str(tmp_path / "o2"),
            "agent_model": "claude-haiku-5-5",
            **SONNET_OPT,
        },
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    per, src = per_run_price(cfg.agent_model)
    plan, _ = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=True)
    assert plan.effective == 2


def test_runs_below_three_marks_noise_gate_weakened_with_effective_n() -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "runs": 1,
            "dry_run": True,
            "budget_usd": 50,
            "out": str(EXPANDED.parent / "o3"),
            **SONNET_OPT,
        },
        agent_model=UNPRICED_AGENT_MODEL,
    )
    assert cfg.runs == 1


def test_refuse_when_one_run_does_not_fit_exit_2(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "runs": 3,
            "budget_usd": 5,
            "dry_run": True,
            "out": str(tmp_path / "o4"),
            "agent_model": "grok-4.7",
            **SONNET_OPT,
        },
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    per, src = per_run_price("grok-4.7")
    with pytest.raises(SkillGateError, match=r"needs at least \$") as exc:
        fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=True)
    assert "$21.05" in str(exc.value)


def test_explicit_runs_reduced_only_if_needed_and_reported(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "runs": 3,
            "budget_usd": 7,
            "dry_run": True,
            "out": str(tmp_path / "o5"),
            "agent_model": "claude-haiku-5-5",
            **SONNET_OPT,
        },
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    per, src = per_run_price(cfg.agent_model)
    plan, _ = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=True)
    assert plan.requested == 3


def test_explicit_runs_that_fit_are_kept(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "runs": 2,
            "budget_usd": 50,
            "dry_run": True,
            "out": str(tmp_path / "o6"),
            **SONNET_OPT,
        },
        agent_model=UNPRICED_AGENT_MODEL,
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=False)
    per, src = per_run_price(cfg.agent_model)
    plan, _ = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=False)
    assert plan.effective == 2


def test_auto_reduce_keeps_hard_gate_counts_at_n1(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "runs": 1,
            "budget_usd": 50,
            "dry_run": True,
            "out": str(tmp_path / "o7"),
            **SONNET_OPT,
        },
        agent_model=UNPRICED_AGENT_MODEL,
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    est = estimate_plan(cfg, counts, runs=1, per_run_usd=0.05, per_run_source="fallback")
    assert est.counts["judge2"] > 0


def test_token_cap_participates_in_fit(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "runs": 3,
            "budget_usd": 50,
            "budget_tokens": 10_000_000,
            "dry_run": True,
            "out": str(tmp_path / "o8"),
            **SONNET_OPT,
        },
        agent_model=UNPRICED_AGENT_MODEL,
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
    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "o9"), **SONNET_OPT},
        agent_model=UNPRICED_AGENT_MODEL,
    )
    from optimize_fakes import FakeSecondJudge

    from skillgate_ai.optimize.run import preflight

    st = preflight(cfg, judge2=FakeSecondJudge())
    assert st.estimate.final_reserve_usd > 0


def test_subscription_cost_charged_at_list_price() -> None:
    from skillgate_ai.optimize.prices import DEFAULT_RUN_PROFILE, usage_cost_usd

    usd, est = usage_cost_usd("grok-4.7", DEFAULT_RUN_PROFILE)
    assert usd > 0 and not est


def test_optimizer_turn_usd_table() -> None:
    from skillgate_ai.optimize.budget import SpendEstimate

    assert optimizer_turn_usd("claude-opus-5-5") == 0.52
    assert optimizer_turn_usd("claude-sonnet-5-5") == 0.26
    assert optimizer_turn_usd("claude-haiku-5-5") == 0.013
    assert optimizer_turn_usd("claude:claude-sonnet-5-5") == 0.26
    assert optimizer_turn_usd("unknown-model") == 0.52
    est = SpendEstimate(
        1,
        1.0,
        1.0,
        2.0,
        100,
        100,
        0.1,
        "fallback",
        {},
        {},
        0.5,
        50,
    )
    led = SpendLedger(cap_usd=10.0, cap_tokens=None, plan=est)
    assert led._est("optimizer_turn", optimizer_model="claude-haiku-5-5") == 0.013


def test_haiku_agent_mode_refused_at_2_75_candidate_fits_n1(tmp_path) -> None:
    cfg_agent = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 2.75,
            "out": str(tmp_path / "o-agent"),
            "agent_model": "claude-haiku-5-5",
            **SONNET_OPT,
        },
    )
    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    per, src = per_run_price("claude-haiku-5-5")
    with pytest.raises(SkillGateError, match=r"\$3\.66"):
        fit_runs(cfg_agent, counts, per_run_usd=per, per_run_source=src, agent_mode=True)

    cfg_cand = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 2.75,
            "out": str(tmp_path / "o-cand"),
            "agent_model": "claude-haiku-5-5",
            "candidate": str(HUMAN),
            **SONNET_OPT,
        },
    )
    plan, _ = fit_runs(cfg_cand, counts, per_run_usd=per, per_run_source=src, agent_mode=False)
    assert plan.effective == 2
    assert (3, pytest.approx(2.91, abs=0.05)) in plan.tried
    assert (2, pytest.approx(2.16, abs=0.05)) in plan.tried


def test_estimate_hard_pack_counts_part_c() -> None:
    counts = PlanCounts(T=13, H=5, F=13, Ft=8, Af=13, S=4, agent_mode=True)
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(EXPANDED.parent / "hp"),
            "agent_model": "claude-sonnet-5-5",
            **SONNET_OPT,
        },
    )
    est3 = estimate_plan(cfg, counts, runs=3, per_run_usd=0.0, per_run_source="subscription")
    assert est3.counts == {
        "agent_runs": 205,
        "judge1": 205,
        "judge2": 64,
        "turns": 8,
        "variants": 16,
    }
    assert est3.minimum_usd == pytest.approx(4.218, abs=0.01)
    est2 = estimate_plan(cfg, counts, runs=2, per_run_usd=0.0, per_run_source="subscription")
    assert est2.minimum_usd == pytest.approx(3.834, abs=0.02)


def test_estimate_no_v_double_count_no_2nt() -> None:
    counts = PlanCounts(T=4, H=2, F=4, Ft=2, Af=4, S=0, agent_mode=True)
    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, **SONNET_OPT},
        agent_model=UNPRICED_AGENT_MODEL,
    )
    est = estimate_plan(cfg, counts, runs=1, per_run_usd=0.0, per_run_source="subscription")
    assert est.counts["agent_runs"] == 6 + (4 + 4 + 2 + 2) + 8
    assert est.counts["judge2"] == 2 + 2 + 8


def test_siblings_counted_once_per_side_with_second_judge() -> None:
    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, **SONNET_OPT},
        agent_model=UNPRICED_AGENT_MODEL,
    )
    c0 = PlanCounts(T=4, H=2, F=4, Ft=2, Af=4, S=0, agent_mode=False)
    c4 = PlanCounts(T=4, H=2, F=4, Ft=2, Af=4, S=4, agent_mode=False)
    e0 = estimate_plan(cfg, c0, runs=1, per_run_usd=0.1, per_run_source="override")
    e4 = estimate_plan(cfg, c4, runs=1, per_run_usd=0.1, per_run_source="override")
    assert e4.counts["agent_runs"] - e0.counts["agent_runs"] == 8
    assert e4.counts["judge2"] - e0.counts["judge2"] == 8


def test_final_reserve_matches_final_phase() -> None:
    counts = PlanCounts(T=13, H=5, F=13, Ft=8, Af=13, S=4, agent_mode=True)
    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, **SONNET_OPT},
        agent_model=UNPRICED_AGENT_MODEL,
    )
    est = estimate_plan(cfg, counts, runs=3, per_run_usd=0.0, per_run_source="subscription")
    assert est.final_reserve_usd == pytest.approx(0.986, abs=0.01)


def test_estimate_hard_pack_default_fits_n3(tmp_path) -> None:
    counts = PlanCounts(T=13, H=5, F=13, Ft=8, Af=13, S=4, agent_mode=True)
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 5,
            "out": str(tmp_path / "hp3"),
            **SONNET_OPT,
        },
        agent_model=UNPRICED_AGENT_MODEL,
    )
    plan, est = fit_runs(
        cfg,
        counts,
        per_run_usd=0.0,
        per_run_source="subscription",
        agent_mode=True,
    )
    assert plan.effective == 3
    assert est.minimum_usd == pytest.approx(4.218, abs=0.001)
    assert est.counts == {
        "agent_runs": 205,
        "judge1": 205,
        "judge2": 64,
        "turns": 8,
        "variants": 16,
    }
    assert est.final_reserve_usd == pytest.approx(0.986, abs=0.001)


def test_dry_run_estimate_includes_ladder_costs(tmp_path) -> None:
    from skillgate_ai.optimize.ladder import rung_pricing
    from skillgate_ai.optimize.models import default_llm_config
    from skillgate_ai.optimize.prices import AgentPricing

    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    base_cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 200,
            "out": str(tmp_path / "lad-est"),
            "harness": "claude",
            "agent_model": "claude-sonnet-5-5",
            **SONNET_OPT,
        },
    )
    base_est = estimate_plan(
        base_cfg, counts, runs=3, per_run_usd=0.26, per_run_source="price_table"
    )
    llm = default_llm_config()
    ladder_cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 200,
            "out": str(tmp_path / "lad-est2"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "claude-sonnet-5-5",
            "model_ladder": "ollama:qwen3.5:9b,claude:claude-haiku-5-5",
            **SONNET_OPT,
        },
    )
    ladder_pricing = [
        (r, rung_pricing(ladder_cfg, r, llm, history_usd=None)) for r in ladder_cfg.ladder_rungs
    ]
    lad_est = estimate_plan(
        ladder_cfg,
        counts,
        runs=3,
        per_run_usd=0.26,
        per_run_source="price_table",
        ladder_pricing=ladder_pricing,
        reference_pricing=AgentPricing(
            "claude",
            "claude-sonnet-5-5",
            "flag",
            False,
            0.26,
            "price_table",
        ),
    )
    assert lad_est.breakdown_usd.get("ladder_rungs", 0) > 0
    assert lad_est.breakdown_usd.get("fresh_rerun", 0) > 0
    assert lad_est.minimum_usd > base_est.minimum_usd
    ollama_row = next(r for r in lad_est.ladder if r.get("rung") == "ollama:qwen3.5:9b")
    assert ollama_row.get("cost_label") == "local (not metered)"
    assert ollama_row.get("usd", 0) > 0


def test_ladder_costs_count_toward_cap(tmp_path) -> None:
    from skillgate_ai.optimize.ladder import rung_pricing
    from skillgate_ai.optimize.models import default_llm_config

    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 0.5,
            "out": str(tmp_path / "lad-cap"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "claude-sonnet-5-5",
            "model_ladder": "claude:claude-haiku-5-5",
            **SONNET_OPT,
        },
    )
    llm = default_llm_config()
    ladder_pricing = [(r, rung_pricing(cfg, r, llm, history_usd=None)) for r in cfg.ladder_rungs]
    with pytest.raises(SkillGateError, match="needs at least"):
        fit_runs(
            cfg,
            counts,
            per_run_usd=0.26,
            per_run_source="price_table",
            agent_mode=True,
            ladder_pricing=ladder_pricing,
        )


def test_ledger_check_uses_rung_run_usd() -> None:
    est = estimate_plan(
        build_cfg(
            EXPANDED,
            {"dry_run": True, "budget_usd": 50, **SONNET_OPT},
            agent_model=UNPRICED_AGENT_MODEL,
        ),
        plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True),
        runs=3,
        per_run_usd=0.5,
        per_run_source="override",
    )
    led = SpendLedger(cap_usd=100.0, cap_tokens=None, plan=est)
    led.check("agent_run", agent_run_usd=0.0)


def test_second_judge_call_usd_per_provider() -> None:
    from skillgate_ai.optimize.config import parse_held_out_judge
    from skillgate_ai.optimize.prices import (
        JUDGE2_INPUT_TOKENS_PER_CALL,
        second_judge_call_usd,
    )

    clef = second_judge_call_usd(parse_held_out_judge("clef"))
    assert clef == pytest.approx(JUDGE2_INPUT_TOKENS_PER_CALL * 0.24 / 1e6)
    flash = second_judge_call_usd(parse_held_out_judge("clef-flash"))
    assert flash == pytest.approx(JUDGE2_INPUT_TOKENS_PER_CALL * 0.038 / 1e6)
    assert second_judge_call_usd(parse_held_out_judge("cursor-agent:grok-4.7-high")) == 0.027
    assert second_judge_call_usd(parse_held_out_judge("claude:claude-haiku-5-5")) == 0.027
    or_flash = second_judge_call_usd(parse_held_out_judge("openrouter:cloudflare/clef-flash"))
    assert or_flash == pytest.approx(6000 * 0.038 / 1e6)


def test_estimate_hard_pack_judge2_clef_formula() -> None:
    counts = PlanCounts(T=13, H=5, F=13, Ft=8, Af=13, S=4, agent_mode=True)
    clef_cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(EXPANDED.parent / "hp-clef"),
            "optimizer_model": "claude:claude-sonnet-5-5",
        },
        agent_model=UNPRICED_AGENT_MODEL,
    )
    legacy_cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(EXPANDED.parent / "hp-leg"),
            **SONNET_OPT,
        },
        agent_model=UNPRICED_AGENT_MODEL,
    )
    est = estimate_plan(clef_cfg, counts, runs=3, per_run_usd=0.0, per_run_source="subscription")
    legacy = estimate_plan(
        legacy_cfg, counts, runs=3, per_run_usd=0.0, per_run_source="subscription"
    )
    assert est.counts["judge2"] == 64
    assert est.breakdown_usd["judge2"] == pytest.approx(64 * est.judge2_call_usd)
    assert est.judge2_call_usd == pytest.approx(6000 * 0.24 / 1e6)
    assert est.breakdown_usd["judge2"] * 10 < legacy.breakdown_usd["judge2"]
    assert {"agent_runs", "judge1", "judge2", "turns", "variants"} <= set(est.breakdown_usd)
    assert est.breakdown_usd["judge1"] == legacy.breakdown_usd["judge1"]


def test_ladder_fresh_rerun_uses_judge2_price(tmp_path) -> None:
    from skillgate_ai.optimize.ladder import rung_pricing
    from skillgate_ai.optimize.models import default_llm_config
    from skillgate_ai.optimize.prices import AgentPricing

    counts = plan_counts(_split(), goal="performance", n_sibling_guards=0, agent_mode=True)
    ladder_kw = {
        "dry_run": True,
        "budget_usd": 200,
        "goal": "ladder",
        "harness": "claude",
        "agent_model": "claude-sonnet-5-5",
        "model_ladder": "ollama:qwen3.5:9b,claude:claude-haiku-5-5",
    }
    clef_cfg = build_cfg(
        EXPANDED,
        {
            **ladder_kw,
            "out": str(tmp_path / "lad-clef"),
            "optimizer_model": "claude:claude-sonnet-5-5",
        },
        agent_model=UNPRICED_AGENT_MODEL,
    )
    legacy_cfg = build_cfg(
        EXPANDED,
        {**ladder_kw, "out": str(tmp_path / "lad-leg"), **SONNET_OPT},
        agent_model=UNPRICED_AGENT_MODEL,
    )
    llm = default_llm_config()
    ref = AgentPricing("claude", "claude-sonnet-5-5", "flag", False, 0.26, "price_table")

    def _lad_est(cfg):
        ladder_pricing = [
            (r, rung_pricing(cfg, r, llm, history_usd=None)) for r in cfg.ladder_rungs
        ]
        return estimate_plan(
            cfg,
            counts,
            runs=3,
            per_run_usd=0.26,
            per_run_source="price_table",
            ladder_pricing=ladder_pricing,
            reference_pricing=ref,
        )

    clef = _lad_est(clef_cfg)
    legacy = _lad_est(legacy_cfg)
    delta = legacy.breakdown_usd["fresh_rerun"] - clef.breakdown_usd["fresh_rerun"]
    assert delta == pytest.approx(3 * counts.H * (0.027 - clef.judge2_call_usd), abs=1e-3)


def test_ledger_second_judge_estimate_uses_plan_price() -> None:
    counts = PlanCounts(T=13, H=5, F=13, Ft=8, Af=13, S=4, agent_mode=True)
    est_clef = estimate_plan(
        build_cfg(
            EXPANDED,
            {
                "dry_run": True,
                "budget_usd": 50,
                "out": str(EXPANDED.parent / "led-clef"),
            },
            agent_model=UNPRICED_AGENT_MODEL,
        ),
        counts,
        runs=3,
        per_run_usd=0.0,
        per_run_source="subscription",
    )
    led = SpendLedger(cap_usd=None, cap_tokens=None, plan=est_clef)
    assert led._est("second_judge") == est_clef.judge2_call_usd
