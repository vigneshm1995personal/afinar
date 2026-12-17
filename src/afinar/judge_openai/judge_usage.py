"""Sum judge usage across majority-vote rounds."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypedDict


class JudgeUsageSum(TypedDict):
    tokens_in: int | None
    tokens_out: int | None
    tokens_total: int | None
    cost_usd: float | None


def _sum_judge_usage(rounds: list[Mapping[str, Any]]) -> JudgeUsageSum | None:
    from afinar.usage import usage_from_mapping

    tokens_in = tokens_out = tokens_total = cost = None
    known = False
    cost_incomplete = False
    for row in rounds:
        parsed = usage_from_mapping(row.get("usage") if isinstance(row, Mapping) else None)
        if parsed is None:
            continue
        known = True
        has_tokens = (
            parsed.tokens_in is not None
            or parsed.tokens_out is not None
            or parsed.tokens_total is not None
        )
        if has_tokens and parsed.cost_usd is None:
            cost_incomplete = True
        if parsed.tokens_in is not None:
            tokens_in = (tokens_in or 0) + parsed.tokens_in
        if parsed.tokens_out is not None:
            tokens_out = (tokens_out or 0) + parsed.tokens_out
        if parsed.tokens_total is not None:
            tokens_total = (tokens_total or 0) + parsed.tokens_total
        if parsed.cost_usd is not None:
            cost = (cost or 0.0) + parsed.cost_usd
    if not known:
        return None
    if cost_incomplete:
        cost = None
    return {
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_total": tokens_total,
        "cost_usd": cost,
    }
