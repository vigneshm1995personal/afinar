from __future__ import annotations

import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, cast

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.errors import WORKSPACE_ESCAPE_MESSAGE, SkillGateError
from skillgate_ai.gate import run_check
from skillgate_ai.optimize.budget import (
    BudgetStop,
    RunsPlan,
    SpendEstimate,
    SpendLedger,
    fit_runs,
    per_run_from_history,
    plan_counts,
)
from skillgate_ai.optimize.cases import check_coverage, records_from_pack, split_cases
from skillgate_ai.optimize.confidence import CaseConfidence
from skillgate_ai.optimize.config import OptimizeConfig, default_project_for_pack
from skillgate_ai.optimize.diff_gate import check_candidate_shape, combined_diff
from skillgate_ai.optimize.editable import (
    candidate_sha,
    changed_paths,
    load_candidate,
    load_editable_set,
)
from skillgate_ai.optimize.fixture_text import build_fixture_index, check_fixture_text
from skillgate_ai.optimize.gates import (
    GateOutcome,
    ReasonCode,
    held_out_gate,
    win_gate,
)
from skillgate_ai.optimize.layout import create_layout, write_eval_judge
from skillgate_ai.optimize.models import (
    default_llm_config,
    resolve_train_judge_model,
    validate_role_models,
)
from skillgate_ai.optimize.pack_prep import load_source_cases, snapshot_source
from skillgate_ai.optimize.plan import build_plan, print_plan
from skillgate_ai.optimize.prices import resolve_agent_pricing
from skillgate_ai.optimize.report import Label, build_report, output_files, write_outputs
from skillgate_ai.optimize.scoring import CaseRun, Scorer
from skillgate_ai.optimize.second_judge import CliJudge, JudgeAuthError, SecondJudge
from skillgate_ai.optimize.sweep import sibling_guard_cases
from skillgate_ai.optimize.vault_cases import build_confirm_variants, build_final_variants
from skillgate_ai.workspace_guard import WorkspaceEscapeError


@dataclass(frozen=True)
class Candidate:
    id: str
    files: Mapping[str, str]
    sha: str
    parent: str
    changed: tuple[str, ...]
    hypothesis: str
    general_rule: str
    model: str | None = None
    harness: str | None = None


@dataclass
class OptimizeState:
    cfg: OptimizeConfig
    layout: Any
    normalization: Any
    editable: Any
    split: Any
    runs: RunsPlan
    estimate: SpendEstimate
    ledger: SpendLedger
    warnings: list[str]
    baseline: list[CaseRun] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    rejected: list[tuple[Candidate, GateOutcome]] = field(default_factory=list)
    accepted: list[tuple[Candidate, GateOutcome, Mapping[str, float]]] = field(default_factory=list)
    final: GateOutcome | None = None
    status: Literal["done", "aborted", "dry_run"] = "done"
    stopped_reason: str | None = None
    aborted_detail: dict[str, object] | None = None
    all_records: list = field(default_factory=list)
    after_runs: list = field(default_factory=list)
    rounds_log: list = field(default_factory=list)
    source_unchanged: bool = True
    fixture_soft_hits: list[str] = field(default_factory=list)
    reference_files_read: list[str] = field(default_factory=list)
    failure_runs: list[CaseRun] = field(default_factory=list)
    vault_index: tuple[str, ...] = ()
    round_no: int = 0
    invalid_action_count: int = 0
    optimizer_cost_estimated: bool = False
    screen_log: list = field(default_factory=list)
    run_store: Any | None = None
    bars: dict[str, object] = field(default_factory=dict)
    ref_conf: dict[str, dict[str, CaseConfidence]] = field(default_factory=dict)
    fix_reference_runs: list[CaseRun] = field(default_factory=list)
    confidence_targets: list = field(default_factory=list)
    phase_rung: Any | None = None
    ladder: dict[str, object] | None = None
    overfitting: dict[str, object] | None = None
    fresh_runs: list[CaseRun] = field(default_factory=list)
    ladder_pricing: list = field(default_factory=list)
    reference_pricing: Any | None = None


@dataclass(frozen=True)
class OptimizeOutcome:
    label: Label | None
    exit_code: int
    report: Mapping[str, Any] | None
    plan: Mapping[str, Any] | None
    out_dir: Path | None


def preflight(cfg: OptimizeConfig, *, judge2: SecondJudge | None = None) -> OptimizeState:
    snap_before = snapshot_source(cfg.pack)
    _, norm = load_source_cases(cfg.pack)
    editable = load_editable_set(cfg.pack)
    pack = load_case_pack(cfg.pack)
    if pack is None:
        raise SkillGateError("Missing cases.", exit_code=2)
    authored = records_from_pack(cfg.pack, pack, cfg.roles, kinds=cfg.kinds, origin="authored")
    check_coverage(authored, min_cases=cfg.min_cases)
    split = split_cases(authored, holdout=cfg.holdout, seed=cfg.seed)
    llm = default_llm_config()
    train_model = resolve_train_judge_model(llm, cfg.judge)
    warnings = list(cfg.config_warnings) + list(
        validate_role_models(cfg, train_judge_model=train_model)
    )
    if split.floor_added:
        ids = ", ".join(split.floor_added)
        warnings.append(
            f"held-out grew by {len(split.floor_added)} to cover every case kind: {ids}"
        )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    if judge2 is None:
        judge2 = CliJudge(cfg.held_out_judge, layout, bin_path=cfg.cursor_agent_bin)
    judge2.probe()
    agent_mode = cfg.candidate_path is None
    siblings_preview = sibling_guard_cases(
        cfg.pack,
        lambda _p: cfg.roles,
        skip={cfg.out.resolve()},
    )
    n_sib = sum(len(v) for v in siblings_preview.values())
    counts = plan_counts(split, goal=cfg.goal, n_sibling_guards=n_sib, agent_mode=agent_mode)
    pricing = resolve_agent_pricing(cfg, llm, history_usd=None)
    hist = None
    if not pricing.subscription and cfg.agent_run_usd is None:
        hist = per_run_from_history(cfg.pack, cfg.agent_model, subscription=False)
    pricing = resolve_agent_pricing(cfg, llm, history_usd=hist)
    ladder_pricing: list = []
    reference_pricing = pricing
    if cfg.goal == "ladder":
        from skillgate_ai.optimize import ladder as ladder_mod

        ladder_pricing = [
            (rung, ladder_mod.rung_pricing(cfg, rung, llm, history_usd=None))
            for rung in cfg.ladder_rungs
        ]
        labels = [r.label for r, _p in ladder_pricing]
        metered_prices = [
            p.per_run_usd for _r, p in ladder_pricing if p.source not in {"local", "subscription"}
        ]
        if len(metered_prices) > 1 and any(
            metered_prices[i] > metered_prices[i + 1] for i in range(len(metered_prices) - 1)
        ):
            warnings.append("Ladder is not cheapest-first by estimated price: " + ", ".join(labels))
    if pricing.model_source == "harness_default" and not pricing.subscription:
        warnings.append(
            f"Agent model not set; priced as {pricing.model} (metered). "
            "Pass --agent-model or --agent-run-usd."
        )
    runs_plan, estimate = fit_runs(
        cfg,
        counts,
        per_run_usd=pricing.per_run_usd,
        per_run_source=pricing.source,
        agent_mode=agent_mode,
        agent_pricing=pricing,
        ladder_pricing=ladder_pricing,
        reference_pricing=reference_pricing,
    )
    weakened = list(cfg.weakened_gates)
    if runs_plan.effective < 3:
        weakened.append(f"noise: runs={runs_plan.effective} (requested {runs_plan.requested})")
    cfg = replace(cfg, weakened_gates=tuple(weakened))
    train_list = list(split.train)
    final_vars = build_final_variants(train_list, cfg)
    confirm_vars = build_confirm_variants(train_list, cfg, round_no=1)
    all_records = list(split.train) + list(split.held_out) + list(final_vars) + list(confirm_vars)
    from skillgate_ai.optimize.agent_protocol import build_vault_index

    vault_index = build_vault_index(split.held_out, tuple(final_vars) + tuple(confirm_vars))
    ledger = SpendLedger(cap_usd=cfg.budget_usd, cap_tokens=cfg.budget_tokens, plan=estimate)
    ledger.reserve(estimate.final_reserve_usd, estimate.final_reserve_tokens)
    write_eval_judge(layout, cfg.judge, source_project=default_project_for_pack(cfg.pack))
    state = OptimizeState(
        cfg=cfg,
        ladder_pricing=ladder_pricing,
        reference_pricing=reference_pricing,
        layout=layout,
        normalization=norm,
        editable=editable,
        split=split,
        runs=runs_plan,
        estimate=estimate,
        ledger=ledger,
        warnings=warnings,
        all_records=all_records,
        vault_index=vault_index,
        status="dry_run" if cfg.dry_run else "done",
    )
    if snapshot_source(cfg.pack) != snap_before:
        raise SkillGateError("Source pack changed during preflight.", exit_code=2)
    return state


def evaluate_candidate(state, cand, scorer, judge2, *, train_runs=None) -> GateOutcome:
    if any(c.sha == cand.sha for c in state.candidates):
        return GateOutcome(False, ReasonCode.DUPLICATE, "duplicate", {})
    state.candidates.append(cand)
    shape = check_candidate_shape(
        state.editable,
        cand.files,
        max_lines=state.cfg.max_diff_lines,
        max_ratio=state.cfg.max_diff_ratio,
        skill_name=state.cfg.pack.name,
        skillgate_root=state.layout.eval_root,
    )
    if shape:
        return GateOutcome(False, shape, "shape", {})
    index = build_fixture_index(
        state.all_records,
        original_skill=state.editable.files.get("SKILL.md", ""),
        name_pool=(),
    )
    hits, _ = check_fixture_text(
        cand.files,
        index,
        original=state.editable,
        base=state.editable.files,
    )
    if hits:
        return GateOutcome(
            False, ReasonCode.FIXTURE_TEXT, "fixture_text", {"hits": [h.__dict__ for h in hits]}
        )
    train_recs = [r for r in state.all_records if r.split == "train"]
    if state.cfg.screen and state.cfg.goal == "performance" and train_recs:
        import json

        from skillgate_ai.optimize.screen import screen_candidate

        res = screen_candidate(state, cand, scorer)
        entry = {
            "candidate": cand.id,
            "sha": cand.sha,
            "round": state.round_no,
            "passed": res.passed,
            "reason": res.outcome.reason.value if res.outcome else "OK",
            "delta": res.delta,
            "base_rate": res.base_rate,
            "cand_rate": res.cand_rate,
            "case_ids": list(res.case_ids),
            "guard_regressions": list(res.guard_regressions),
            "runs": res.runs,
        }
        state.screen_log.append(entry)
        log_path = state.layout.results / "log.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.open("a", encoding="utf-8").write(
            json.dumps({"round": state.round_no, "screen": entry}) + "\n"
        )
        if not res.passed and res.outcome is not None:
            return res.outcome

    confirm_recs = [r for r in state.all_records if r.origin == "confirm"]
    runs_n = state.runs.effective if train_runs is None else train_runs
    if train_recs:
        train_cand = scorer.score(cand.files, train_recs, model=cand.model, harness=cand.harness)
        confirm: list = []
        if confirm_recs:
            confirm = scorer.score(cand.files, confirm_recs, model=cand.model, harness=cand.harness)
        win = win_gate(
            state.cfg.goal,
            state.baseline,
            train_cand,
            confirm,
            state.all_records,
            state.cfg,
            runs=runs_n,
        )
        if not win.accepted:
            return win
        if state.cfg.goal == "ladder":
            from skillgate_ai.optimize import ladder as ladder_mod

            cwin = ladder_mod.confidence_win(state, train_cand)
            if not cwin.accepted:
                return cwin
        held_recs = [r for r in state.all_records if r.split == "held_out"]
        if held_recs:
            held_cand = scorer.score(cand.files, held_recs, model=cand.model, harness=cand.harness)
            for run in held_cand:
                rec = next(r for r in held_recs if r.id == run.case_id)
                from skillgate_ai.optimize.second_judge import judge_and_charge

                judge_and_charge(judge2, rec, run, state.ledger)
            held = held_out_gate(state.baseline, held_cand, state.all_records)
            if not held.accepted:
                return held
            if state.cfg.goal == "ladder":
                from skillgate_ai.optimize import ladder as ladder_mod

                ch = ladder_mod.confidence_held_out(state, held_cand)
                if not ch.accepted:
                    return ch
    return GateOutcome(True, ReasonCode.OK, "evaluate", {})


def _second_judge_held_out(state, judge2) -> None:
    from skillgate_ai.optimize.second_judge import judge_and_charge

    held_ids = {r.id for r in state.all_records if r.split == "held_out"}
    for run in state.baseline:
        if run.case_id not in held_ids:
            continue
        if run.second is not None:
            continue
        rec = next(r for r in state.all_records if r.id == run.case_id)
        judge_and_charge(judge2, rec, run, state.ledger)


def _finalize_outputs(
    state,
    *,
    label: str,
    exit_code: int,
    final_files,
    snap_before,
) -> OptimizeOutcome:
    cfg = state.cfg
    snap_after = snapshot_source(cfg.pack)
    state.source_unchanged = snap_before == snap_after
    if not state.source_unchanged:
        raise SkillGateError("Source pack changed during optimize.", exit_code=2)
    diff = combined_diff(state.editable.files, final_files).text
    if label == "NO IMPROVEMENT" or state.status == "aborted":
        final_files = dict(state.editable.files)
        diff = ""
    store = getattr(state, "run_store", None)
    if store is not None:
        try:
            store.flush()
        except OSError as exc:
            state.warnings.append(f"Run cache not saved: {exc}")
    report = build_report(state)
    report["label"] = label
    report["exit_code"] = exit_code
    outs = output_files(state.editable, final_files)
    pending_rungs = getattr(state, "pending_rung_writes", None)
    if isinstance(pending_rungs, dict) and pending_rungs:
        outs = {**outs, **pending_rungs}
    report["outputs"] = sorted(
        list(outs.keys()) + ["optimized/combined.diff", "report.md", "report.json"]
    )
    write_outputs(cfg.out, files=outs, diff=diff, report=report)
    if not cfg.keep_sandbox:
        shutil.rmtree(state.layout.run_root, ignore_errors=True)
    return OptimizeOutcome(cast(Label, label), exit_code, report, None, cfg.out)


def _run_final_sweep(state, scorer, judge2, final_files) -> tuple[str, int]:
    label = "RECOMMENDED"
    exit_code = 0
    from skillgate_ai.optimize.sweep import final_sweep

    siblings = sibling_guard_cases(
        state.cfg.pack,
        lambda _path: state.cfg.roles,
        skip={state.cfg.out.resolve(), state.layout.run_root.resolve()},
    )
    state.final = final_sweep(
        scorer,
        judge2,
        original=state.editable.files,
        candidate=final_files,
        records=state.all_records,
        siblings=siblings,
        cfg=state.cfg,
        adaptive=state.cfg.adaptive_repeats,
    )
    detail = state.final.detail if state.final else {}
    if isinstance(detail, dict) and detail.get("adaptive_truncated"):
        state.warnings.append("Final sweep adaptive repeats truncated by budget.")
    if state.final and not state.final.accepted:
        return "NO IMPROVEMENT", 1
    gap = build_report(state).get("gap", {})
    if isinstance(gap, dict) and gap.get("likely_overfit"):
        return "NOT RECOMMENDED (likely overfit)", 1
    return label, exit_code


def run_optimize(cfg, *, runner=run_check, judge2=None, agent=None, echo=print):
    snap_before = snapshot_source(cfg.pack)
    try:
        state = preflight(cfg, judge2=judge2)
    except SkillGateError:
        raise
    print_plan(state, echo=echo)
    if cfg.dry_run:
        shutil.rmtree(state.layout.run_root, ignore_errors=True)
        return OptimizeOutcome(None, 0, None, build_plan(state), None)
    judge2 = judge2 or CliJudge(cfg.held_out_judge, state.layout, bin_path=cfg.cursor_agent_bin)
    baseline_sha = candidate_sha(state.editable.files)
    store = None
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
    scorer = Scorer(state.layout, cfg, state.ledger, state.runs.effective, cfg.pack, runner=runner)
    scorer.store = store
    scorer.store_sha = baseline_sha
    final_files = dict(state.editable.files)
    label: Label = "NO IMPROVEMENT"
    exit_code = 1
    try:
        try:
            authored_recs = [r for r in state.all_records if r.origin == "authored"]
            state.baseline = scorer.score(state.editable.files, authored_recs)
            from skillgate_ai.optimize.scoring import append_train_failure_runs

            append_train_failure_runs(state, state.baseline)
        except BudgetStop:
            state.status = "aborted"
            return _finalize_outputs(
                state,
                label=label,
                exit_code=2,
                final_files=final_files,
                snap_before=snap_before,
            )
        _second_judge_held_out(state, judge2)
        if cfg.goal == "ladder":
            from skillgate_ai.optimize import ladder as ladder_mod

            ladder_mod.init_confidence(state)
        if cfg.candidate_path:
            files = load_candidate(cfg.candidate_path, state.editable, pack=cfg.pack)
            cand = Candidate(
                "cand",
                files,
                candidate_sha(files),
                "original",
                changed_paths(state.editable.files, files),
                "h",
                "g",
            )
            gate = evaluate_candidate(state, cand, scorer, judge2)
            if gate.accepted:
                state.accepted.append((cand, gate, {}))
                final_files = dict(files)
                state.ledger.release_reserve()
                non_final = [r for r in state.all_records if r.origin != "final"]
                state.after_runs = scorer.score(files, non_final)
                label = "RECOMMENDED"
                exit_code = 0
            else:
                state.rejected.append((cand, gate))
        else:
            if agent is None:
                from skillgate_ai.optimize.optimizer_agent import CliOptimizerAgent

                agent = CliOptimizerAgent(
                    cfg.optimizer,
                    state.layout,
                    bin_path=cfg.cursor_agent_bin,
                )
            from skillgate_ai.optimize.loop import run_agent_loop

            run_agent_loop(state, agent=agent, scorer=scorer, judge2=judge2, echo=echo)
            if state.accepted:
                final_files = dict(state.accepted[-1][0].files)
                state.ledger.release_reserve()
                non_final = [r for r in state.all_records if r.origin != "final"]
                state.after_runs = scorer.score(final_files, non_final)
                label = "RECOMMENDED"
                exit_code = 0
        if exit_code == 0 and state.accepted:
            try:
                sweep_label, exit_code = _run_final_sweep(state, scorer, judge2, final_files)
                finals = [r for r in state.all_records if r.origin == "final"]
                state.after_runs.extend(scorer.cached_runs(final_files, finals))
                label = cast(Label, sweep_label)
            finally:
                state.ledger.release_reserve()
            if label == "NO IMPROVEMENT":
                final_files = dict(state.editable.files)
    except WorkspaceEscapeError as exc:
        state.status = "aborted"
        state.stopped_reason = WORKSPACE_ESCAPE_MESSAGE
        state.aborted_detail = {
            "role": getattr(exc, "optimize_escape_role", None) or "unknown",
            "escaped_paths": list(getattr(exc, "escaped_paths", ()) or ()),
            "escaped_path_count": int(getattr(exc, "escaped_path_count", 0) or 0),
        }
        return _finalize_outputs(
            state,
            label="NO IMPROVEMENT",
            exit_code=2,
            final_files=dict(state.editable.files),
            snap_before=snap_before,
        )
    except JudgeAuthError:
        raise
    except SkillGateError as exc:
        state.status = "aborted"
        if not state.stopped_reason:
            state.stopped_reason = f"error: {type(exc).__name__}: {exc}"
        return _finalize_outputs(
            state,
            label="NO IMPROVEMENT",
            exit_code=2,
            final_files=dict(state.editable.files),
            snap_before=snap_before,
        )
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
            state,
            label="NO IMPROVEMENT",
            exit_code=2,
            final_files=dict(state.editable.files),
            snap_before=snap_before,
        )
    except KeyboardInterrupt:
        state.status = "aborted"
        state.stopped_reason = "interrupt"
        return _finalize_outputs(
            state,
            label="NO IMPROVEMENT",
            exit_code=2,
            final_files=dict(state.editable.files),
            snap_before=snap_before,
        )
    if cfg.goal == "ladder":
        from skillgate_ai.optimize import ladder as ladder_mod

        label, exit_code, fin_files = ladder_mod.finish_ladder_goal(
            state,
            scorer,
            judge2,
            final_files=final_files,
            label=label,
            exit_code=exit_code,
            agent=agent,
            echo=echo,
        )
        final_files = dict(fin_files)
    state.status = "done"
    return _finalize_outputs(
        state,
        label=label,
        exit_code=exit_code,
        final_files=final_files,
        snap_before=snap_before,
    )
