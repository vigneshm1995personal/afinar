"""Price overlay for optimize estimates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from skillgate_ai.config import LLMConfig
from skillgate_ai.errors import HarnessError, SkillGateError
from skillgate_ai.harness.agents import codex_auth_key
from skillgate_ai.harness.base import CODEX_CHATGPT_DEFAULT
from skillgate_ai.optimize.config import OptimizeConfig
from skillgate_ai.optimize.models import normalize_model_id
from skillgate_ai.usage.cost import _normalize_model_id as usage_norm
from skillgate_ai.usage.model import _MODEL_USD_PER_MILLION, Usage

PricingSource = Literal["override", "subscription", "local", "history", "price_table", "fallback"]
ModelSource = Literal["flag", "env", "harness_default"]

OPTIMIZE_USD_PER_MILLION: dict[str, tuple[float, float]] = {"grok-4.7": (2.00, 6.00)}
DEFAULT_RUN_PROFILE = Usage(tokens_in=200_000, tokens_out=12_000)
UNKNOWN_RUN_USD = 0.50

HARNESS_DEFAULT_PRICING_MODEL: dict[str, str] = {
    "claude": "claude-sonnet-5-5",
    "cursor-agent": "composer-2.5",
    "codex": CODEX_CHATGPT_DEFAULT,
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
    history_usd: float | None,
) -> AgentPricing:
    harness = resolve_harness_name(cfg.harness, llm)
    model = ""
    model_source: ModelSource = "harness_default"
    if cfg.agent_model:
        model = cfg.agent_model.strip()
        model_source = "flag"
    else:
        env_model = ""
        if harness == "claude":
            env_model = (llm.anthropic_model or "").strip()
        elif harness == "cursor-agent":
            env_model = (llm.cursor_model or "").strip()
        elif harness == "ollama":
            env_model = (llm.local_model or "").strip()
        elif harness == "codex":
            env_model = (llm.codex_model or "").strip()
        if env_model:
            model = env_model
            model_source = "env"
        else:
            model = HARNESS_DEFAULT_PRICING_MODEL.get(harness, "")
            model_source = "harness_default"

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
    if cfg.agent_run_usd is not None:
        per_run, source = float(cfg.agent_run_usd), "override"
    elif local:
        per_run, source = 0.0, "local"
    elif subscription:
        per_run, source = 0.0, "subscription"
    elif history_usd is not None:
        per_run, source = history_usd, "history"
    else:
        usd, est = usage_cost_usd(model or None, DEFAULT_RUN_PROFILE)
        per_run = usd
        source = "fallback" if est else "price_table"

    return AgentPricing(
        harness=harness,
        model=model,
        model_source=model_source,
        subscription=subscription,
        per_run_usd=per_run,
        source=source,
    )
