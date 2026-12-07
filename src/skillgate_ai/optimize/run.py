from __future__ import annotations

import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.errors import WORKSPACE_ESCAPE_MESSAGE, SkillGateError
from skillgate_ai.gate import run_check
from skillgate_ai.optimize.agent_model import ModelChoice
from skillgate_ai.optimize.bar import ModelResult, evaluate_models, picked_label, recommend
from skillgate_ai.optimize.cases import check_coverage, records_from_pack, split_cases
from skillgate_ai.optimize.clef_grade import make_clef_grader
from skillgate_ai.optimize.config import OptimizeConfig, default_project_for_pack
from skillgate_ai.optimize.diff_gate import combined_diff
from skillgate_ai.optimize.editable import candidate_sha, changed_paths, load_editable_set
from skillgate_ai.optimize.layout import create_layout, write_eval_judge
from skillgate_ai.optimize.leak_check import HeldOutLeakError, preflight_leak_check
from skillgate_ai.optimize.loop import run_model_loop
from skillgate_ai.optimize.models import (
    default_llm_config,
    resolve_train_judge_model,
    validate_role_models,
)
from skillgate_ai.optimize.pack_prep import load_source_cases, snapshot_source
from skillgate_ai.optimize.plan import build_plan, print_plan
from skillgate_ai.optimize.prices import resolve_agent_pricing, suggest_cheaper_models
from skillgate_ai.optimize.reasoning import apply_reasoning_questions
from skillgate_ai.optimize.report import build_report, model_path_slug, output_files, write_outputs
from skillgate_ai.optimize.scoring import Scorer
from skillgate_ai.optimize.spend import BudgetStop, Spend
from skillgate_ai.workspace_guard import WorkspaceEscapeError

Label = Literal["PASS", "FAIL", "ABORTED"]


@dataclass
class OptimizeState:
    cfg: OptimizeConfig
    layout: Any
    editable: Any
    split: Any
    cases: tuple[Any, ...]
    pricing: Any
    models: tuple[ModelChoice, ...]
    models_source: str
    spend: Spend
    warnings: list[str]
    baseline: list = field(default_factory=list)
    final_runs: list = field(default_factory=list)
    rounds: list[dict[str, object]] = field(default_factory=list)
    model_results: list[ModelResult] = field(default_factory=list)
    result: Literal["pass", "fail"] = "fail"
    edited: bool = False
    status: Literal["done", "aborted", "dry_run"] = "done"
    stopped_reason: str | None = None
    aborted_detail: dict[str, object] | None = None
    run_store: Any | None = None
    case_history: dict[str, dict[str, list]] = field(default_factory=dict)
    final_check_ran: bool = False
    picked_loop: Any | None = None
    scorer: Any | None = None


@dataclass(frozen=True)
class OptimizeOutcome:
    label: str | None
    exit_code: int
    report: Mapping[str, Any] | None
    plan: Mapping[str, Any] | None
    out_dir: Path | None


def preflight(cfg: OptimizeConfig) -> OptimizeState:
    snap_before = snapshot_source(cfg.pack)
    _, _norm = load_source_cases(cfg.pack)
    editable = load_editable_set(cfg.pack)
    pack = load_case_pack(cfg.pack)
    if pack is None:
        raise SkillGateError("This pack has no evals/cases.yaml.", exit_code=2)
    authored = records_from_pack(cfg.pack, pack, cfg.roles, kinds=cfg.kinds, origin="authored")
    check_coverage(authored, min_cases=cfg.min_cases)
    authored, rw = apply_reasoning_questions(authored, enabled=cfg.reasoning_questions)
    split = split_cases(authored, holdout=cfg.holdout, seed=cfg.seed)
    preflight_leak_check(
        train=split.train,
        held_out=split.held_out,
        editable_files=editable.files,
    )
    llm = default_llm_config()
    train_model = resolve_train_judge_model(llm, cfg.judge)
    warnings = (
        list(cfg.config_warnings)
        + list(rw)
        + list(validate_role_models(cfg, train_judge_model=train_model))
    )
    if split.floor_added:
        ids = ", ".join(split.floor_added)
        warnings.append(
            f"held-out grew by {len(split.floor_added)} to cover every case kind: {ids}"
        )
    from skillgate_ai.optimize.isolation import (
        check_mcp_isolation_ready,
        write_empty_mcp_slot,
    )

    pricing = resolve_agent_pricing(cfg, llm)
    if cfg.model_list:
        models = tuple(cfg.model_list)
        models_source = cfg.model_list_source
    else:
        models = suggest_cheaper_models(pricing.harness, cfg.agent_model)
        models_source = "suggested"
    pl = picked_label(cfg)
    models = tuple(m for m in models if m.label != pl)
    warnings.extend(check_mcp_isolation_ready(cfg, llm, models))
    if not cfg.isolate_mcp:
        warnings.append(
            "MCP isolation is off: the agent under test can load your global MCP servers; "
            "--parallel forced to 1."
        )

    layout = create_layout(
        cfg.pack, default_project_for_pack(cfg.pack), cfg.out, slots=cfg.parallel
    )
    if cfg.isolate_mcp:
        write_empty_mcp_slot(layout.mcp_slot)
    write_eval_judge(layout, cfg.judge, source_project=default_project_for_pack(cfg.pack))
    spend = Spend(cap_usd=cfg.budget_usd)
    snap_after = snapshot_source(cfg.pack)
    if snap_before != snap_after:
        raise SkillGateError("Source pack changed during optimize.", exit_code=2)
    cases = tuple(split.train) + tuple(split.held_out)
    return OptimizeState(
        cfg=cfg,
        layout=layout,
        editable=editable,
        split=split,
        cases=cases,
        pricing=pricing,
        models=models,
        models_source=models_source,
        spend=spend,
        warnings=warnings,
    )


def _outcome_label(state: OptimizeState) -> Label:
    if state.status == "aborted":
        return "ABORTED"
    return "PASS" if state.result == "pass" else "FAIL"


def _exit_code(state: OptimizeState) -> int:
    if state.status == "aborted":
        return 2
    return 0 if state.result == "pass" else 1


def _finalize_outputs(
    state: OptimizeState,
    *,
    final_files: Mapping[str, str],
    snap_before: Mapping[str, str],
) -> OptimizeOutcome:
    cfg = state.cfg
    snap_after = snapshot_source(cfg.pack)
    if snap_before != snap_after:
        raise SkillGateError("Source pack changed during optimize.", exit_code=2)
    if state.result != "pass":
        final_files = dict(state.editable.files)
    diff = combined_diff(state.editable.files, final_files).text
    store = state.run_store
    if store is not None:
        try:
            store.flush()
        except OSError as exc:
            state.warnings.append(f"Run cache not saved: {exc}")
    recommended, saving = recommend(state.model_results)
    if state.model_results and state.model_results[0].cost_usd is None:
        state.warnings.append(
            "Picked model cost is unknown; cheaper models were not ranked by cost."
        )
    report = build_report(state, recommended=recommended, saving=saving)
    label = _outcome_label(state)
    exit_code = _exit_code(state)
    report["label"] = label
    report["exit_code"] = exit_code
    outs = output_files(state.editable, final_files)
    if state.edited:
        slug = model_path_slug(picked_label(cfg))
        for rel in changed_paths(state.editable.files, final_files):
            outs[f"optimized/models/{slug}/{rel}"] = final_files[rel]
    for mr in state.model_results:
        if mr.role == "candidate" and mr.edited and mr.files:
            slug = model_path_slug(mr.label)
            for rel in changed_paths(state.editable.files, mr.files):
                outs[f"optimized/models/{slug}/{rel}"] = mr.files[rel]
    report["outputs"] = sorted(
        list(outs.keys()) + ["optimized/combined.diff", "report.md", "report.json"]
    )
    write_outputs(cfg.out, files=outs, diff=diff, report=report)
    if not cfg.keep_sandbox:
        shutil.rmtree(state.layout.run_root, ignore_errors=True)
    return OptimizeOutcome(label, exit_code, report, None, cfg.out)


def run_optimize(cfg, *, runner=run_check, agent=None, grader=None, echo=print) -> OptimizeOutcome:
    snap_before = snapshot_source(cfg.pack)
    state = preflight(cfg)
    print_plan(state, echo=echo)
    if cfg.dry_run:
        shutil.rmtree(state.layout.run_root, ignore_errors=True)
        return OptimizeOutcome(None, 0, None, build_plan(state), None)
    if grader is None:
        grader = make_clef_grader(cfg.second_judge, default_llm_config())
    try:
        grader.probe()
    except SkillGateError:
        shutil.rmtree(state.layout.run_root, ignore_errors=True)
        raise
    scorer = Scorer(
        state.layout,
        cfg,
        state.spend,
        1,
        cfg.pack,
        runner=runner,
        grader=grader,
    )
    state.scorer = scorer
    baseline_sha = candidate_sha(state.editable.files)
    if cfg.cache:
        from skillgate_ai.optimize.run_cache import RunStore, build_cache_context, cache_path

        pricing = resolve_agent_pricing(cfg, default_llm_config(), history_usd=None)
        ctx = build_cache_context(
            cfg,
            state.layout,
            editable_sha=baseline_sha,
            harness=pricing.harness,
            agent_model=pricing.model,
        )
        store = RunStore(cache_path(cfg.pack), ctx, ttl_days=cfg.cache_ttl_days)
        state.run_store = store
    scorer.store = state.run_store
    scorer.store_sha = baseline_sha
    final_files = dict(state.editable.files)
    try:
        if agent is None:
            from skillgate_ai.optimize.optimizer_agent import CliOptimizerAgent

            agent = CliOptimizerAgent(cfg.optimizer, state.layout, bin_path=cfg.cursor_agent_bin)
        loop = run_model_loop(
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
        state.picked_loop = loop
        state.final_check_ran = loop.final_check_ran
        final_files = loop.files if loop.result == "pass" else dict(state.editable.files)
        state.model_results = evaluate_models(
            state, scorer, dict(loop.files), agent=agent, echo=echo
        )
    except BudgetStop:
        state.status = "aborted"
        state.stopped_reason = "budget"
        state.result = "fail"
        return _finalize_outputs(
            state, final_files=dict(state.editable.files), snap_before=snap_before
        )
    except WorkspaceEscapeError as exc:
        role = getattr(exc, "optimize_escape_role", None) or "unknown"
        if role == "agent_under_test":
            raise
        state.status = "aborted"
        state.stopped_reason = WORKSPACE_ESCAPE_MESSAGE
        state.aborted_detail = {
            "role": role,
            "escaped_paths": list(getattr(exc, "escaped_paths", ()) or ()),
            "escaped_path_count": int(getattr(exc, "escaped_path_count", 0) or 0),
        }
        return _finalize_outputs(
            state, final_files=dict(state.editable.files), snap_before=snap_before
        )
    except HeldOutLeakError as exc:
        state.status = "aborted"
        state.stopped_reason = "held_out_leak"
        state.aborted_detail = {"message": exc.message}
        return _finalize_outputs(
            state, final_files=dict(state.editable.files), snap_before=snap_before
        )
    except SkillGateError:
        raise
    except (
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
    ) as exc:
        state.status = "aborted"
        state.stopped_reason = f"error: {type(exc).__name__}: {exc}"
        return _finalize_outputs(
            state, final_files=dict(state.editable.files), snap_before=snap_before
        )
    except KeyboardInterrupt:
        state.status = "aborted"
        state.stopped_reason = "interrupt"
        return _finalize_outputs(
            state, final_files=dict(state.editable.files), snap_before=snap_before
        )
    state.status = "done"
    return _finalize_outputs(state, final_files=final_files, snap_before=snap_before)
