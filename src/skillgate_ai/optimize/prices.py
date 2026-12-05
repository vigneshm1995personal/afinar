"""Price overlay for optimize estimates."""

from __future__ import annotations

from skillgate_ai.optimize.models import normalize_model_id
from skillgate_ai.usage.cost import _normalize_model_id as usage_norm
from skillgate_ai.usage.model import _MODEL_USD_PER_MILLION, Usage

OPTIMIZE_USD_PER_MILLION: dict[str, tuple[float, float]] = {"grok-4.7": (2.00, 6.00)}
DEFAULT_RUN_PROFILE = Usage(tokens_in=200_000, tokens_out=12_000)
UNKNOWN_RUN_USD = 0.50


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
