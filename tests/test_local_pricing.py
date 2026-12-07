from __future__ import annotations

import dataclasses
from pathlib import Path

from optimize_build_util import build_cfg

from skillgate_ai.config import get_llm_config
from skillgate_ai.optimize.prices import resolve_agent_pricing
from skillgate_ai.report.formatting import _cost_line
from skillgate_ai.usage import LOCAL_COST_LABEL, SUBSCRIPTION_COST_LABEL, combine_task_usage

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"


def test_combine_task_usage_local_zero() -> None:
    merged = combine_task_usage(
        {"tokens_in": 1000, "tokens_out": 50, "cost_usd": 0.42},
        {"usage": {"tokens_in": 10, "tokens_out": 5, "cost_usd": 0.01}},
        agent_local=True,
    )
    assert merged is not None
    assert merged["agent_cost_usd"] == 0.0
    assert merged["agent_cost_label"] == LOCAL_COST_LABEL
    assert "cost_unknown" not in merged
    assert merged["cost_usd"] == 0.01


def test_combine_task_usage_subscription_unchanged() -> None:
    merged = combine_task_usage(
        {"tokens_in": 100, "tokens_out": 10, "cost_usd": 0.5},
        None,
        agent_subscription=True,
    )
    assert merged is not None
    assert merged.get("agent_cost_label") == SUBSCRIPTION_COST_LABEL


def test_resolve_agent_pricing_ollama() -> None:
    llm = dataclasses.replace(get_llm_config(), local_model="qwen3.5:9b")
    for harness in ("ollama", "local"):
        cfg = build_cfg(
            EXPANDED,
            {
                "dry_run": True,
                "budget_usd": 50,
                "harness": harness,
                "agent_model": "qwen3.5:9b",
            },
        )
        p = resolve_agent_pricing(cfg, llm, history_usd=0.3)
        assert p.per_run_usd == 0.0
        assert p.source == "local"
        assert p.subscription is True
        assert p.model == "qwen3.5:9b"


def test_pricing_override_beats_local() -> None:
    llm = dataclasses.replace(get_llm_config())
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "harness": "ollama",
            "agent_model": "qwen3.5:9b",
            "agent_run_usd": 0.05,
        },
    )
    p = resolve_agent_pricing(cfg, llm, history_usd=None)
    assert p.per_run_usd == 0.05
    assert p.source == "override"


def test_check_report_cost_line_local() -> None:
    from skillgate_ai.engine.models import SuiteReport, TaskReport

    task = TaskReport(
        task_id="t1",
        prompt="go",
        expect_skill=None,
        passed=True,
        scores=[],
        selected_skill=None,
    )
    report = SuiteReport(
        suite="s",
        title="Dataset",
        skill="s",
        harness="ollama",
        sandbox="local",
        passed=True,
        tasks=[task],
    )
    report.tasks[0].usage = {"tokens_total": 1, "agent_cost_label": LOCAL_COST_LABEL}
    line = _cost_line(report)
    assert line == f"cost   {LOCAL_COST_LABEL}"
