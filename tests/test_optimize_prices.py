from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from optimize_fakes import FakeSecondJudge

from skillgate_ai.config import get_llm_config
from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.config import build_config
from skillgate_ai.optimize.prices import resolve_agent_pricing
from skillgate_ai.optimize.run import preflight

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"


def test_resolve_pricing_claude_subscription_zero() -> None:
    llm = dataclasses.replace(get_llm_config(), anthropic_api_key=None)
    cfg = build_config(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "harness": "claude",
            "agent_model": "claude-haiku-5-5",
        },
    )
    p = resolve_agent_pricing(cfg, llm, history_usd=0.3)
    assert p.subscription
    assert p.per_run_usd == 0.0
    assert p.source == "subscription"
    assert p.model_source == "flag"


def test_resolve_pricing_claude_metered_haiku() -> None:
    llm = dataclasses.replace(get_llm_config(), anthropic_api_key="sk-x")
    cfg = build_config(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "harness": "claude",
            "agent_model": "claude-haiku-5-5",
        },
    )
    p = resolve_agent_pricing(cfg, llm, history_usd=None)
    assert not p.subscription
    assert p.per_run_usd == pytest.approx(0.026, abs=0.001)
    assert p.source == "price_table"


def test_resolve_pricing_override_wins() -> None:
    llm = dataclasses.replace(get_llm_config(), anthropic_api_key=None)
    cfg = build_config(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "harness": "claude",
            "agent_model": "claude-haiku-5-5",
            "agent_run_usd": 0.1,
        },
    )
    p = resolve_agent_pricing(cfg, llm, history_usd=None)
    assert p.per_run_usd == 0.1
    assert p.source == "override"


def test_resolve_pricing_unset_model_uses_env_then_default() -> None:
    llm = dataclasses.replace(
        get_llm_config(),
        anthropic_api_key="sk-x",
        anthropic_model="claude-opus-5-5",
    )
    cfg = build_config(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "harness": "claude"},
    )
    p = resolve_agent_pricing(cfg, llm, history_usd=None)
    assert p.model_source == "env"
    assert p.model == "claude-opus-5-5"
    assert p.source == "price_table"

    llm2 = dataclasses.replace(llm, anthropic_model="")
    p2 = resolve_agent_pricing(cfg, llm2, history_usd=None)
    assert p2.model_source == "harness_default"
    assert p2.model == "claude-sonnet-5-5"


def test_resolve_pricing_auto_harness_and_unknown(monkeypatch) -> None:
    from skillgate_ai.config import LLMConfig

    llm = get_llm_config()

    def auto_cursor(self):
        return "cursor-agent"

    monkeypatch.setattr(LLMConfig, "default_harness", property(auto_cursor))
    cfg = build_config(EXPANDED, {"dry_run": True, "budget_usd": 50, "harness": "auto"})
    p = resolve_agent_pricing(cfg, llm, history_usd=None)
    assert p.harness == "cursor-agent"

    def auto_raise(self):
        raise SkillGateError("nope", exit_code=2)

    monkeypatch.setattr(LLMConfig, "default_harness", property(auto_raise))
    p2 = resolve_agent_pricing(cfg, llm, history_usd=None)
    assert p2.harness == "unknown"
    assert not p2.subscription


def test_subscription_ignores_history(monkeypatch, tmp_path) -> None:
    from skillgate_ai.optimize import budget as bmod
    from skillgate_ai.optimize import run as run_mod

    monkeypatch.setattr(bmod, "per_run_from_history", lambda *a, **k: 0.3)
    llm = dataclasses.replace(get_llm_config(), anthropic_api_key=None)
    monkeypatch.setattr(run_mod, "default_llm_config", lambda: llm)
    cfg = build_config(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "sub"),
            "harness": "claude",
            "agent_model": "claude-haiku-5-5",
            "optimizer_model": "claude:claude-sonnet-5-5",
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    assert st.estimate.per_run_usd == 0.0
