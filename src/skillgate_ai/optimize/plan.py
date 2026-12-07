"""Dry-run plan printing."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from skillgate_ai.optimize.bar import picked_label
from skillgate_ai.optimize.layout import eval_train_judge_display
from skillgate_ai.optimize.models import default_llm_config
from skillgate_ai.optimize.parallel import effective_parallel, parallel_note
from skillgate_ai.optimize.prices import resolve_agent_pricing, resolve_harness_name


def build_plan(state: Any) -> dict[str, object]:
    cfg = state.cfg
    split = state.split
    llm = default_llm_config()
    pricing = state.pricing if hasattr(state, "pricing") else resolve_agent_pricing(cfg, llm)
    per_run = pricing.per_run_usd
    per_source = pricing.source
    n_cases = len(state.cases)
    harness = resolve_harness_name(cfg.harness, llm)
    par = effective_parallel(cfg.parallel, harness=harness, isolate_mcp=cfg.isolate_mcp)
    old_design_runs = 3
    m = len(state.models)
    agent_baseline = n_cases
    agent_runs_final = n_cases * cfg.final_runs
    agent_max = (1 + m) * (n_cases + cfg.max_rounds * n_cases + n_cases * cfg.final_runs)
    agent_old = old_design_runs * n_cases * (1 + cfg.max_rounds + m)
    opt_label = (
        f"{cfg.optimizer.cli}:{cfg.optimizer.model}" if cfg.optimizer.cli else cfg.optimizer.model
    )
    kind_cov: dict[str, list[int]] = {}
    for kind, block in split.per_kind.items():
        kind_cov[kind] = [block[0], block[1]]
    return {
        "skill": cfg.pack.name,
        "final_runs": cfg.final_runs,
        "parallel": par,
        "parallel_note": parallel_note(cfg.parallel, harness=harness, isolate_mcp=cfg.isolate_mcp),
        "reasoning_questions": cfg.reasoning_questions,
        "picked_model": picked_label(cfg),
        "harness": cfg.harness or "",
        "judge": eval_train_judge_display(state.layout),
        "second_judge": cfg.second_judge.label,
        "optimizer": opt_label,
        "train": [r.id for r in split.train],
        "held_out": [r.id for r in split.held_out],
        "kind_coverage": kind_cov,
        "models_to_try": [m.label for m in state.models],
        "models_source": state.models_source,
        "max_rounds": cfg.max_rounds,
        "budget_usd": cfg.budget_usd,
        "per_run_usd": per_run,
        "per_run_source": per_source,
        "agent_runs_baseline": agent_baseline,
        "agent_runs_per_round_max": n_cases,
        "agent_runs_final": agent_runs_final,
        "agent_runs_max": agent_max,
        "agent_runs_old_design_max": agent_old,
        "warnings": list(state.warnings),
        "isolate_mcp": cfg.isolate_mcp,
    }


def print_plan(state: Any, *, echo: Callable[[str], object] = print) -> Mapping[str, object]:
    plan = build_plan(state)
    for key, value in plan.items():
        echo(f"{key}: {value}")
    return plan
