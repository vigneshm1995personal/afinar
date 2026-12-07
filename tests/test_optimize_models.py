"""Tests for optimize.models."""

from __future__ import annotations

from pathlib import Path

import pytest
from optimize_build_util import build_cfg
from optimize_fakes import FakeOptimizerAgent, FakeRunner

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.models import normalize_model_id, validate_role_models
from skillgate_ai.optimize.run import run_optimize

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"


def test_normalize_model_id_strips_cli_prefix_provider_and_date() -> None:
    assert normalize_model_id("claude:anthropic/claude-sonnet-4-20250514") == "claude-sonnet-4"


def test_normalize_model_id_strips_effort_suffixes() -> None:
    assert normalize_model_id("grok-4.7-xhigh") == "grok-4.7"


def test_optimizer_equal_to_train_judge_refused_exit_2() -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "budget_usd": 50.0,
            "dry_run": True,
            "out": str(Path("/tmp/sg-opt-test-out")),
            "optimizer_model": "claude:jev-model",
            "judge": "jev",
        },
    )
    with pytest.raises(SkillGateError) as exc:
        validate_role_models(cfg, train_judge_model="jev-model")
    assert exc.value.exit_code == 2


def test_model_validation_runs_before_any_paid_call(tmp_path) -> None:
    from skillgate_ai.optimize.models import default_llm_config, resolve_train_judge_model

    train_j = resolve_train_judge_model(default_llm_config(), "jev")
    cfg = build_cfg(
        EXPANDED,
        {
            "budget_usd": 50.0,
            "dry_run": False,
            "out": str(tmp_path / "out"),
            "optimizer_model": f"claude:{train_j}",
            "judge": "jev",
        },
    )
    runner = FakeRunner()
    with pytest.raises(SkillGateError):
        run_optimize(cfg, runner=runner, agent=FakeOptimizerAgent())
    assert runner.calls == 0
