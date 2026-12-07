"""Pass bar, model results, and cheaper-model recommendation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import median
from typing import TYPE_CHECKING, Any, Literal

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.agent_model import ModelChoice
from skillgate_ai.optimize.loop import run_model_loop
from skillgate_ai.optimize.models import default_llm_config
from skillgate_ai.optimize.pass_util import all_pass
from skillgate_ai.optimize.prices import resolve_agent_pricing, run_cost_usd
from skillgate_ai.optimize.scoring import CaseRun
from skillgate_ai.optimize.spend import BudgetStop

if TYPE_CHECKING:
    from skillgate_ai.optimize.config import OptimizeConfig
    from skillgate_ai.optimize.scoring import Scorer


@dataclass(frozen=True)
class ModelResult:
    label: str
    harness: str | None
    model: str
    role: Literal["picked", "candidate"]
    runs: tuple[CaseRun, ...]
    all_pass: bool
    cost_usd: float | None
    cost_label: str
    tokens_total: int
    latency_sec_total: float
    latency_sec_median: float
    skipped_reason: str = ""
    edited: bool = False
    files: Mapping[str, str] | None = None
    stopped_reason: str = ""
    final_check_ran: bool = False
    iteration_runs: tuple[CaseRun, ...] = ()


def picked_label(cfg: OptimizeConfig) -> str:
    if cfg.harness:
        return f"{cfg.harness}:{cfg.agent_model}"
    return cfg.agent_model


def _costs_for_runs(
    runs: Sequence[CaseRun],
    *,
    harness: str | None,
    model: str,
    cfg: OptimizeConfig,
) -> tuple[float | None, str]:
    llm = default_llm_config()
    pricing = resolve_agent_pricing(cfg, llm, harness=harness, model=model)
    labels: list[str] = []
    total: float = 0.0
    for run in runs:
        usd, label = run_cost_usd(
            observed_usd=run.agent_cost_usd,
            tokens_in=run.tokens_in,
            tokens_out=run.tokens_out,
            model=model,
            pricing=pricing,
        )
        labels.append(label)
        if usd is None:
            return None, "unknown"
        total += usd + float(run.clef_cost_usd or 0.0)
    if not labels:
        return 0.0, "unknown"
    unique = set(labels)
    cost_label = labels[0] if len(unique) == 1 else "mixed"
    return total, cost_label


def summarize_model(
    label: str,
    harness: str | None,
    model: str,
    role: Literal["picked", "candidate"],
    runs: Sequence[CaseRun],
    state: Any,
    *,
    n_runs: int | None = None,
    passed: bool | None = None,
) -> ModelResult:
    cfg = state.cfg
    case_ids = [r.id for r in state.cases]
    final_phase = [r for r in runs if getattr(r, "phase", "") == "final"]
    want = n_runs if n_runs is not None else (cfg.final_runs if final_phase else 1)
    pass_runs = (
        final_phase
        if final_phase
        else [r for r in runs if getattr(r, "phase", "iter") in {"iter", "iterate"}]
    )
    ok = passed if passed is not None else all_pass(pass_runs, case_ids, want)
    cost_usd, cost_label = _costs_for_runs(runs, harness=harness, model=model, cfg=cfg)
    tokens = sum(int(r.tokens_total or 0) + int(r.clef_tokens) for r in runs)
    latencies = [float(r.latency_sec) for r in runs]
    lat_total = sum(latencies)
    lat_med = float(median(latencies)) if latencies else 0.0
    return ModelResult(
        label=label,
        harness=harness,
        model=model,
        role=role,
        runs=tuple(runs),
        all_pass=ok,
        cost_usd=cost_usd,
        cost_label=cost_label,
        tokens_total=tokens,
        latency_sec_total=lat_total,
        latency_sec_median=lat_med,
    )


def skipped(choice: ModelChoice, reason: str) -> ModelResult:
    return ModelResult(
        label=choice.label,
        harness=choice.harness,
        model=choice.model,
        role="candidate",
        runs=(),
        all_pass=False,
        cost_usd=None,
        cost_label="unknown",
        tokens_total=0,
        latency_sec_total=0.0,
        latency_sec_median=0.0,
        skipped_reason=reason,
    )


def _loop_result(
    loop: Any,
    *,
    role: Literal["picked", "candidate"],
    state: Any,
) -> ModelResult:
    final_only = list(loop.final_runs) if loop.final_check_ran else list(loop.final_runs)
    cost_runs = final_only if loop.final_check_ran else list(loop.iteration_runs)
    if not cost_runs:
        cost_runs = list(loop.baseline)
    base = summarize_model(
        loop.label,
        loop.harness,
        loop.model,
        role,
        cost_runs,
        state,
        n_runs=state.cfg.final_runs if loop.final_check_ran else 1,
        passed=loop.result == "pass",
    )
    return ModelResult(
        label=base.label,
        harness=base.harness,
        model=base.model,
        role=base.role,
        runs=base.runs,
        all_pass=loop.result == "pass",
        cost_usd=base.cost_usd,
        cost_label=base.cost_label,
        tokens_total=base.tokens_total,
        latency_sec_total=base.latency_sec_total,
        latency_sec_median=base.latency_sec_median,
        edited=loop.edited,
        files=dict(loop.files) if loop.edited else None,
        stopped_reason=loop.stopped_reason,
        final_check_ran=loop.final_check_ran,
        iteration_runs=tuple(loop.iteration_runs),
    )


def evaluate_models(
    state: Any,
    scorer: Scorer,
    files: dict[str, str],
    *,
    agent: Any,
    echo: Any = print,
) -> list[ModelResult]:
    cfg = state.cfg
    picked_loop = state.picked_loop
    if picked_loop is None:
        picked_loop = run_model_loop(
            state,
            scorer=scorer,
            agent=agent,
            echo=echo,
            label=picked_label(cfg),
            harness=None,
            model=None,
            start_files=state.editable.files,
            update_state=True,
        )
    picked = _loop_result(picked_loop, role="picked", state=state)
    out: list[ModelResult] = [picked]
    remaining: list[ModelChoice] = []
    for i, choice in enumerate(state.models):
        if not picked.all_pass:
            out.append(skipped(choice, "picked_model_did_not_pass"))
            continue
        remaining = list(state.models[i:])
        try:
            harness = choice.harness if choice.harness is not None else cfg.harness
            loop = run_model_loop(
                state,
                scorer=scorer,
                agent=agent,
                echo=echo,
                label=choice.label,
                harness=harness,
                model=choice.model,
                start_files=files,
                update_state=False,
            )
        except BudgetStop:
            for c in remaining:
                out.append(skipped(c, "budget"))
            state.warnings.append("Budget reached while trying cheaper models.")
            break
        except SkillGateError as exc:
            out.append(skipped(choice, f"error: {exc}"))
            continue
        out.append(_loop_result(loop, role="candidate", state=state))
    return out


def recommend(results: list[ModelResult]) -> tuple[ModelResult | None, dict[str, object]]:
    if not results:
        return None, {"vs": "", "usd": None, "pct": None}
    picked = results[0]
    base = {"vs": picked.label, "usd": None, "pct": None}
    if not picked.all_pass:
        return None, dict(base)
    eligible = [r for r in results if r.all_pass and not r.skipped_reason]
    cheaper: list[ModelResult] = []
    if picked.cost_usd is not None:
        for r in eligible:
            if r.role == "candidate" and r.cost_usd is not None and r.cost_usd < picked.cost_usd:
                cheaper.append(r)
    if not cheaper:
        if picked.cost_usd is not None:
            return picked, {"vs": picked.label, "usd": 0.0, "pct": 0.0}
        return picked, dict(base)
    rec = min(cheaper, key=lambda r: float(r.cost_usd or 0))
    usd = float(picked.cost_usd or 0) - float(rec.cost_usd or 0)
    pct = usd / float(picked.cost_usd) if picked.cost_usd and picked.cost_usd > 0 else None
    return rec, {"vs": picked.label, "usd": usd, "pct": pct}
