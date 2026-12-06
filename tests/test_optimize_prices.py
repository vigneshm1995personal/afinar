from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from optimize_build_util import build_cfg
from optimize_fakes import FakeSecondJudge

from skillgate_ai.config import get_llm_config
from skillgate_ai.errors import SkillGateError
from skillgate_ai.harness.agents import ClaudeCodeHarness, CodexCliHarness, CursorAgentHarness
from skillgate_ai.harness.local import OllamaHarness
from skillgate_ai.optimize.prices import (
    AGENT_HARNESS_NAMES,
    resolve_agent_pricing,
    supported_models_for_harness,
)
from skillgate_ai.optimize.run import preflight

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"


def test_resolve_pricing_claude_subscription_zero() -> None:
    llm = dataclasses.replace(get_llm_config(), anthropic_api_key=None)
    cfg = build_cfg(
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
    cfg = build_cfg(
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

    llm = dataclasses.replace(
        get_llm_config(),
        anthropic_api_key="sk-x",
        anthropic_model="claude-opus-5-5",
    )
    cfg_flag = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "harness": "claude"},
    )
    p = resolve_agent_pricing(cfg_flag, llm, history_usd=None)
    assert p.model == "claude-haiku-5-5"
    assert p.model_source == "flag"
    assert p.source == "price_table"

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
    assert p.model != "claude-opus-5-5"
    assert p_yaml.model != "claude-opus-5-5"


def test_pricing_model_matches_run_model(tmp_path: Path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "harness": "claude",
            "out": str(tmp_path / "o"),
        },
        agent_model="claude-opus-5-5",
    )
    llm = dataclasses.replace(
        get_llm_config(),
        anthropic_api_key="sk-x",
        anthropic_model="claude-sonnet-5-5",
    )
    assert resolve_agent_pricing(cfg, llm, history_usd=None).model == cfg.agent_model
    st = preflight(cfg, judge2=FakeSecondJudge())
    assert st.estimate.agent_pricing is not None
    assert st.estimate.agent_pricing.model == cfg.agent_model
    assert not any(w.startswith("Agent model") and "not set" in w for w in st.warnings)


def test_supported_models_for_harness() -> None:
    assert supported_models_for_harness("claude") == ClaudeCodeHarness.supported_models
    assert supported_models_for_harness("claude-code") == ClaudeCodeHarness.supported_models
    assert supported_models_for_harness("cursor") == CursorAgentHarness.supported_models
    assert supported_models_for_harness("cursor-agent") == CursorAgentHarness.supported_models
    assert supported_models_for_harness("codex") == CodexCliHarness.supported_models
    assert supported_models_for_harness("ollama") == OllamaHarness.supported_models
    assert supported_models_for_harness("local") == OllamaHarness.supported_models
    assert supported_models_for_harness("unknown") == ()
    assert supported_models_for_harness(None) == ()
    assert supported_models_for_harness("") == ()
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
    cfg = build_cfg(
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
