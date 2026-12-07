from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from optimize_build_util import build_cfg

from skillgate_ai.config import get_llm_config
from skillgate_ai.harness.agents import ClaudeCodeHarness
from skillgate_ai.optimize.prices import (
    AGENT_HARNESS_NAMES,
    AgentPricing,
    resolve_agent_pricing,
    run_cost_usd,
    supported_models_for_harness,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"


def test_resolve_pricing_claude_subscription_zero() -> None:
    llm = dataclasses.replace(get_llm_config(), anthropic_api_key=None)
    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "harness": "claude", "agent_model": "claude-haiku-5-5"},
    )
    p = resolve_agent_pricing(cfg, llm, history_usd=0.3)
    assert p.subscription
    assert p.per_run_usd == 0.0
    assert p.source == "subscription"


def test_resolve_pricing_claude_metered_haiku() -> None:
    llm = dataclasses.replace(get_llm_config(), anthropic_api_key="sk-x")
    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "harness": "claude", "agent_model": "claude-haiku-5-5"},
    )
    p = resolve_agent_pricing(cfg, llm, history_usd=None)
    assert not p.subscription
    assert p.per_run_usd == pytest.approx(0.026, abs=0.001)
    assert p.source == "price_table"


def test_resolve_pricing_override_wins() -> None:
    llm = dataclasses.replace(get_llm_config(), anthropic_api_key=None)
    cfg = build_cfg(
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


def test_resolve_pricing_model_source_flag_and_config(tmp_path: Path) -> None:
    import shutil

    llm = dataclasses.replace(get_llm_config(), anthropic_api_key="sk-x")
    cfg_flag = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "harness": "claude"},
    )
    p = resolve_agent_pricing(cfg_flag, llm, history_usd=None)
    assert p.model == "claude-haiku-5-5"
    assert p.model_source == "flag"

    src = EXPANDED / "evals" / "optimize.yaml"
    dest = tmp_path / "optimize.yaml"
    shutil.copy(src, dest)
    dest.write_text(
        dest.read_text(encoding="utf-8") + "\nmodels:\n  agent: claude-sonnet-5-5\n",
        encoding="utf-8",
    )
    cfg_yaml = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "harness": "claude",
            "config_file": str(dest),
            "out": str(tmp_path / "o"),
        },
        agent_model=None,
    )
    p_yaml = resolve_agent_pricing(cfg_yaml, llm, history_usd=None)
    assert p_yaml.model == "claude-sonnet-5-5"
    assert p_yaml.model_source == "config"


def test_pricing_model_matches_run_model(tmp_path: Path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "harness": "claude", "out": str(tmp_path / "o")},
        agent_model="claude-opus-5-5",
    )
    llm = dataclasses.replace(get_llm_config(), anthropic_api_key="sk-x")
    assert resolve_agent_pricing(cfg, llm, history_usd=None).model == cfg.agent_model


def test_supported_models_for_harness() -> None:
    assert supported_models_for_harness("claude") == ClaudeCodeHarness.supported_models
    assert AGENT_HARNESS_NAMES == ("claude", "cursor-agent", "codex", "ollama")


def test_resolve_pricing_auto_harness_and_unknown(monkeypatch) -> None:
    from skillgate_ai.config import LLMConfig

    llm = get_llm_config()

    def auto_cursor(self):
        return "cursor-agent"

    monkeypatch.setattr(LLMConfig, "default_harness", property(auto_cursor))
    cfg = build_cfg(EXPANDED, {"dry_run": True, "budget_usd": 50, "harness": "auto"})
    p = resolve_agent_pricing(cfg, llm, history_usd=None)
    assert p.harness == "cursor-agent"


def test_run_cost_usd_order() -> None:
    pr = AgentPricing("claude", "m", "flag", False, 0.1, "override")
    assert run_cost_usd(observed_usd=0.5, tokens_in=1, tokens_out=1, model="m", pricing=pr) == (
        0.1,
        "override",
    )
    pr2 = AgentPricing("claude", "m", "flag", False, 0.1, "price_table")
    assert run_cost_usd(observed_usd=0.5, tokens_in=1, tokens_out=1, model="m", pricing=pr2) == (
        0.5,
        "metered",
    )
    pr3 = AgentPricing("claude", "m", "flag", True, 0.0, "subscription")
    assert run_cost_usd(observed_usd=None, tokens_in=0, tokens_out=0, model="m", pricing=pr3) == (
        0.0,
        "subscription",
    )


def test_candidate_pricing_ignores_agent_run_usd_override() -> None:
    llm = dataclasses.replace(get_llm_config(), anthropic_api_key="sk-x")
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "harness": "claude",
            "agent_run_usd": 0.99,
        },
    )
    picked = resolve_agent_pricing(cfg, llm)
    assert picked.source == "override"
    cand = resolve_agent_pricing(cfg, llm, model="claude-haiku-5-5")
    assert cand.source != "override"
