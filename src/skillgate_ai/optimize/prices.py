"""Price overlay for optimize estimates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, cast

from skillgate_ai.config import LLMConfig, get_llm_config
from skillgate_ai.errors import HarnessError, SkillGateError
from skillgate_ai.harness.agents import codex_auth_key
from skillgate_ai.optimize.agent_model import (  # noqa: F401 — re-exported for callers/tests
    AGENT_HARNESS_NAMES,
    AgentModelSource,
    ModelChoice,
    supported_models_for_harness,
)
from skillgate_ai.optimize.config import OptimizeConfig
from skillgate_ai.optimize.models import normalize_model_id
from skillgate_ai.usage.cost import _normalize_model_id as usage_norm
from skillgate_ai.usage.model import _MODEL_USD_PER_MILLION, Usage

PricingSource = Literal["override", "subscription", "local", "history", "price_table", "fallback"]
ModelSource = AgentModelSource

OPTIMIZE_USD_PER_MILLION: dict[str, tuple[float, float]] = {"grok-4.7": (2.00, 6.00)}

DEFAULT_RUN_PROFILE = Usage(tokens_in=200_000, tokens_out=12_000)
UNKNOWN_RUN_USD = 0.50

SUGGESTED_MODELS: dict[str, tuple[str, ...]] = {
    "claude": ("claude-haiku-5-5", "claude-sonnet-5-5"),
    "cursor-agent": ("composer-2.5-fast",),
    "codex": ("gpt-5.6-luna",),
    "ollama": (),
}


@dataclass(frozen=True)
class AgentPricing:
    harness: str
    model: str
    model_source: ModelSource
    subscription: bool
    per_run_usd: float
    source: PricingSource


def price_per_million(model: str | None) -> tuple[float, float] | None:
    key = normalize_model_id(model or "")
    if key in OPTIMIZE_USD_PER_MILLION:
        return OPTIMIZE_USD_PER_MILLION[key]
    uk = usage_norm(model)
    return _MODEL_USD_PER_MILLION.get(uk)


def usage_cost_usd(model: str | None, usage: Usage) -> tuple[float, bool]:
    if usage.cost_usd is not None:
        return float(usage.cost_usd), False
    prices = price_per_million(model)
    if prices is None:
        return UNKNOWN_RUN_USD, True
    tin = int(usage.tokens_in or 0)
    tout = int(usage.tokens_out or 0)
    usd = (tin * prices[0] + tout * prices[1]) / 1_000_000
    return usd, False


def per_run_price(model: str | None) -> tuple[float, str]:
    usd, est = usage_cost_usd(model, DEFAULT_RUN_PROFILE)
    return usd, "fallback" if est else "price_table"


def resolve_harness_name(harness: str | None, llm: LLMConfig) -> str:
    raw = (harness or "").strip().lower()
    if raw == "claude-code":
        raw = "claude"
    if raw == "local":
        raw = "ollama"
    if not raw or raw == "auto":
        try:
            return llm.default_harness
        except (SkillGateError, HarnessError):
            return "unknown"
    return raw


def resolve_agent_pricing(
    cfg: OptimizeConfig,
    llm: LLMConfig,
    *,
    history_usd: float | None = None,
    harness: str | None = None,
    model: str | None = None,
) -> AgentPricing:
    harness = resolve_harness_name(harness or cfg.harness, llm)
    effective_model = (model if model is not None else (cfg.agent_model or "")).strip()
    model_source: ModelSource = cfg.agent_model_source

    local = harness == "ollama"
    subscription = local
    if not local and harness == "claude":
        subscription = not (llm.anthropic_api_key or "").strip()
    elif harness == "cursor-agent":
        subscription = not (llm.cursor_api_key or "").strip()
    elif harness == "codex":
        subscription = not codex_auth_key(llm)

    per_run = 0.0
    source: PricingSource = "fallback"
    if cfg.agent_run_usd is not None and model is None:
        per_run, source = float(cfg.agent_run_usd), "override"
    elif local:
        per_run, source = 0.0, "local"
    elif subscription:
        per_run, source = 0.0, "subscription"
    elif history_usd is not None:
        per_run, source = history_usd, "history"
    else:
        usd, est = usage_cost_usd(effective_model or None, DEFAULT_RUN_PROFILE)
        per_run = usd
        source = "fallback" if est else "price_table"

    return AgentPricing(
        harness=harness,
        model=effective_model,
        model_source=model_source,
        subscription=subscription,
        per_run_usd=per_run,
        source=source,
    )


CostLabel = Literal["metered", "override", "subscription", "local", "estimated", "unknown"]


def run_cost_usd(
    *,
    observed_usd: float | None,
    tokens_in: int | None,
    tokens_out: int | None,
    model: str,
    pricing: AgentPricing,
) -> tuple[float | None, CostLabel]:
    if pricing.source == "override":
        return pricing.per_run_usd, "override"
    if observed_usd is not None:
        return float(observed_usd), "metered"
    if pricing.source in {"local", "subscription"}:
        return 0.0, cast(CostLabel, pricing.source)
    tin = int(tokens_in or 0)
    tout = int(tokens_out or 0)
    if tin + tout > 0:
        prices = price_per_million(model)
        if prices is not None:
            usd = (tin * prices[0] + tout * prices[1]) / 1_000_000
            return usd, "estimated"
    return None, "unknown"


OPTIMIZER_TURN_USD: dict[str, float] = {
    "fable": 1.30,
    "opus": 0.52,
    "sonnet": 0.26,
    "haiku": 0.013,
}
UNKNOWN_TURN_USD = 0.52


def optimizer_turn_usd(model: str | None) -> float:
    name = normalize_model_id(model or "")
    for family, usd in OPTIMIZER_TURN_USD.items():
        if family in name:
            return usd
    return UNKNOWN_TURN_USD


def suggest_cheaper_models(harness: str, picked: str) -> tuple[ModelChoice, ...]:
    key = resolve_harness_name(harness, get_llm_config())
    names = SUGGESTED_MODELS.get(key, ())
    picked_norm = normalize_model_id(picked)
    out: list[ModelChoice] = []
    for name in names:
        if normalize_model_id(name) == picked_norm:
            continue
        out.append(ModelChoice(harness=None, model=name, raw=name))
    return tuple(out)
