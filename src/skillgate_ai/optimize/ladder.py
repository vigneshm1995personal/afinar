"""Ladder optimizer orchestration (phase 1 gates, phase 2 walk, estimates)."""

from __future__ import annotations

from dataclasses import replace

from skillgate_ai.optimize.config import OptimizeConfig
from skillgate_ai.optimize.ladder_config import LadderRung
from skillgate_ai.optimize.models import LLMConfig
from skillgate_ai.optimize.prices import AgentPricing, resolve_agent_pricing


def rung_pricing(
    cfg: OptimizeConfig,
    rung: LadderRung,
    llm: LLMConfig,
    *,
    history_usd: float | None,
) -> AgentPricing:
    run_cfg = replace(
        cfg,
        harness=rung.harness or cfg.harness,
        agent_model=rung.model,
        agent_run_usd=None,
    )
    return resolve_agent_pricing(run_cfg, llm, history_usd=history_usd)
