"""Tests for optimize.models."""

from __future__ import annotations

from pathlib import Path

import pytest
from optimize_build_util import build_cfg

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.config import (
    OptimizeConfig,
    parse_held_out_judge,
    parse_role_spec,
)
from skillgate_ai.optimize.models import normalize_model_id, validate_role_models

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"


def test_normalize_model_id_strips_cli_prefix_provider_and_date() -> None:
    assert normalize_model_id("claude:anthropic/claude-sonnet-4-20250514") == "claude-sonnet-4"


def test_normalize_model_id_strips_effort_suffixes() -> None:
    assert normalize_model_id("grok-4.7-xhigh") == "grok-4.7"


def _cfg(**overrides) -> OptimizeConfig:
    base = build_cfg(
        EXPANDED,
        {
            "budget_usd": 50.0,
            "dry_run": True,
            "out": str(Path("/tmp/sg-opt-test-out")),
        },
    )
    d = {
        "pack": base.pack,
        "goal": base.goal,
        "runs": base.runs,
        "runs_explicit": base.runs_explicit,
        "budget_usd": base.budget_usd,
        "budget_tokens": base.budget_tokens,
        "holdout": base.holdout,
        "seed": base.seed,
        "min_cases": base.min_cases,
        "patience": base.patience,
        "max_rounds": base.max_rounds,
        "turns_per_round": base.turns_per_round,
        "max_diff_lines": base.max_diff_lines,
        "max_diff_ratio": base.max_diff_ratio,
        "min_effect": base.min_effect,
        "overfit_gap": base.overfit_gap,
        "min_saving": base.min_saving,
        "target_saving": base.target_saving,
        "harness": base.harness,
        "agent_model": base.agent_model,
        "timeout": base.timeout,
        "judge": base.judge,
        "held_out_judge": base.held_out_judge,
        "optimizer": base.optimizer,
        "variant_model": base.variant_model,
        "model_ladder": base.model_ladder,
        "place_equivalents": base.place_equivalents,
        "roles": base.roles,
        "roles_source": base.roles_source,
        "kinds": base.kinds,
        "unlabeled_case_ids": base.unlabeled_case_ids,
        "config_warnings": base.config_warnings,
        "candidate_path": base.candidate_path,
        "out": base.out,
        "out_is_default": base.out_is_default,
        "dry_run": base.dry_run,
        "keep_sandbox": base.keep_sandbox,
        "weakened_gates": base.weakened_gates,
        "cursor_agent_bin": base.cursor_agent_bin,
    }
    d.update(overrides)
    return OptimizeConfig(**d)


def test_optimizer_equal_to_train_judge_refused_exit_2() -> None:
    cfg = _cfg(optimizer=parse_role_spec("claude:jev-model"), judge="jev")
    with pytest.raises(SkillGateError) as exc:
        validate_role_models(cfg, train_judge_model="jev-model")
    assert exc.value.exit_code == 2


def test_optimizer_same_family_as_heldout_judge_refused() -> None:
    cfg = _cfg(
        optimizer=parse_role_spec("claude:claude-opus-5-5"),
        held_out_judge=parse_role_spec("cursor-agent:claude-opus-5-5"),
    )
    with pytest.raises(SkillGateError) as exc:
        validate_role_models(cfg, train_judge_model="typesafe/jev-1.14")
    assert exc.value.exit_code == 2


def test_grok_xhigh_optimizer_with_grok_high_judge_refused() -> None:
    cfg = _cfg(
        optimizer=parse_role_spec("claude:grok-4.7-xhigh"),
        held_out_judge=parse_role_spec("cursor-agent:grok-4.7-high"),
    )
    with pytest.raises(SkillGateError) as exc:
        validate_role_models(cfg, train_judge_model="jev")
    assert exc.value.exit_code == 2


def test_reasoning_held_out_judge_warns() -> None:
    cfg = _cfg(held_out_judge=parse_role_spec("cursor-agent:my-judge"))
    warnings = validate_role_models(cfg, train_judge_model="jev")
    joined = " ".join(warnings)
    assert "reasoning" in joined.lower()
    assert "clef" in joined.lower()


def test_bank_held_out_judge_no_reasoning_warning() -> None:
    cfg = _cfg(held_out_judge=parse_held_out_judge("clef"))
    warnings = validate_role_models(cfg, train_judge_model="jev")
    assert not any("reasoning" in w.lower() for w in warnings)


def test_bank_held_out_equal_to_train_judge_rejected() -> None:
    cfg = _cfg(held_out_judge=parse_held_out_judge("clef"), judge="clef")
    with pytest.raises(SkillGateError):
        validate_role_models(cfg, train_judge_model="clef")


def test_heldout_judge_equal_train_judge_refused() -> None:
    cfg = _cfg(held_out_judge=parse_role_spec("cursor-agent:my-judge"))
    with pytest.raises(SkillGateError) as exc:
        validate_role_models(cfg, train_judge_model="my-judge")
    assert exc.value.exit_code == 2


def test_agent_same_family_as_heldout_judge_warns_not_refuses() -> None:
    cfg = _cfg(
        agent_model="grok-4.7-high",
        held_out_judge=parse_role_spec("cursor-agent:grok-4.7-medium"),
    )
    warnings = validate_role_models(cfg, train_judge_model="jev")
    assert warnings


def test_model_validation_runs_before_any_paid_call() -> None:
    from optimize_fakes import FakeOptimizerAgent, FakeRunner, FakeSecondJudge

    runner = FakeRunner()
    judge = FakeSecondJudge()
    agent = FakeOptimizerAgent()
    cfg = _cfg(
        optimizer=parse_role_spec("claude:jev"),
        judge="jev",
    )
    with pytest.raises(SkillGateError):
        validate_role_models(cfg, train_judge_model="jev")
    assert runner.calls == 0
    assert judge.calls == 0
    assert agent.calls == 0
