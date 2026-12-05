from __future__ import annotations

import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.errors import SkillGateError
from skillgate_ai.gate import run_check
from skillgate_ai.optimize.budget import (
    RunsPlan,
    SpendEstimate,
    SpendLedger,
    fit_runs,
    per_run_from_history,
    per_run_price,
    plan_counts,
)
from skillgate_ai.optimize.cases import check_coverage, records_from_pack, split_cases
from skillgate_ai.optimize.config import OptimizeConfig, default_project_for_pack
from skillgate_ai.optimize.diff_gate import check_candidate_shape, combined_diff
from skillgate_ai.optimize.editable import (
    candidate_sha,
    changed_paths,
    load_candidate,
    load_editable_set,
)
from skillgate_ai.optimize.fixture_text import build_fixture_index, check_fixture_text
from skillgate_ai.optimize.gates import GateOutcome, ReasonCode, held_out_gate, win_gate
from skillgate_ai.optimize.layout import create_layout, write_eval_judge
from skillgate_ai.optimize.models import (
    default_llm_config,
    resolve_train_judge_model,
    validate_role_models,
)
from skillgate_ai.optimize.pack_prep import load_source_cases, snapshot_source
from skillgate_ai.optimize.report import Label, build_report, output_files, write_outputs
from skillgate_ai.optimize.scoring import CaseRun, Scorer
from skillgate_ai.optimize.second_judge import CliJudge, SecondJudge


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
    all_records: list = field(default_factory=list)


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
    authored = records_from_pack(cfg.pack, pack, cfg.roles, origin="authored")
    check_coverage(authored, min_cases=cfg.min_cases)
    split = split_cases(authored, holdout=cfg.holdout, seed=cfg.seed)
    llm = default_llm_config()
    train_model = resolve_train_judge_model(llm, cfg.judge)
    warnings = list(validate_role_models(cfg, train_judge_model=train_model))
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    if judge2 is None:
        judge2 = CliJudge(cfg.held_out_judge, layout, bin_path=cfg.cursor_agent_bin)
    judge2.probe()
    counts = plan_counts(
        split, goal=cfg.goal, n_sibling_guards=0, agent_mode=cfg.candidate_path is None
    )
    per_run, source = per_run_price(cfg.agent_model)
    hist = per_run_from_history(cfg.pack, cfg.agent_model)
    if hist is not None:
        per_run, source = hist, "history"
    runs_plan, estimate = fit_runs(
        cfg,
        counts,
        per_run_usd=per_run,
        per_run_source=source,
        agent_mode=cfg.candidate_path is None,
    )
    ledger = SpendLedger(cap_usd=cfg.budget_usd, cap_tokens=cfg.budget_tokens, plan=estimate)
    ledger.reserve(estimate.final_reserve_usd, estimate.final_reserve_tokens)
    write_eval_judge(layout, cfg.judge)
    state = OptimizeState(
        cfg=cfg,
        layout=layout,
        normalization=norm,
        editable=editable,
        split=split,
        runs=runs_plan,
        estimate=estimate,
        ledger=ledger,
        warnings=warnings,
        all_records=list(split.train) + list(split.held_out),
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
    confirm_recs = [r for r in state.all_records if r.origin == "confirm"]
    runs_n = state.runs.effective if train_runs is None else train_runs
    if train_recs:
        train_cand = scorer.score(cand.files, train_recs, model=cand.model)
        confirm: list = []
        if confirm_recs:
            confirm = scorer.score(cand.files, confirm_recs, model=cand.model)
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
        held_recs = [r for r in state.all_records if r.split == "held_out"]
        if held_recs:
            held_cand = scorer.score(cand.files, held_recs, model=cand.model)
            for run in held_cand:
                rec = next(r for r in held_recs if r.id == run.case_id)
                run.second = judge2.verdict(rec, run)
            held = held_out_gate(state.baseline, held_cand, state.all_records)
            if not held.accepted:
                return held
    return GateOutcome(True, ReasonCode.OK, "evaluate", {})


def run_optimize(cfg, *, runner=run_check, judge2=None, agent=None, echo=print):
    state = preflight(cfg, judge2=judge2)
    echo(f"Effective runs: {state.runs.effective}")
    if cfg.dry_run:
        shutil.rmtree(state.layout.run_root, ignore_errors=True)
        return OptimizeOutcome(None, 0, None, {"runs": list(state.runs.tried)}, None)
    judge2 = judge2 or CliJudge(cfg.held_out_judge, state.layout, bin_path=cfg.cursor_agent_bin)
    scorer = Scorer(state.layout, cfg, state.ledger, state.runs.effective, cfg.pack, runner=runner)
    state.baseline = scorer.score(state.editable.files, state.all_records)
    final_files = dict(state.editable.files)
    label = "NO IMPROVEMENT"
    exit_code = 1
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
            label = "RECOMMENDED"
            exit_code = 0
        else:
            state.rejected.append((cand, gate))
    else:
        from skillgate_ai.optimize.loop import run_agent_loop

        run_agent_loop(state, agent=agent, scorer=scorer, judge2=judge2, echo=echo)
        if state.accepted:
            final_files = dict(state.accepted[-1][0].files)
            label = "RECOMMENDED"
            exit_code = 0
    if exit_code == 0 and state.accepted:
        state.ledger.release_reserve()
        from skillgate_ai.optimize.sweep import final_sweep, sibling_guard_cases

        siblings = sibling_guard_cases(
            cfg.pack,
            lambda _path: cfg.roles,
            skip={cfg.out.resolve(), state.layout.run_root.resolve()},
        )
        state.final = final_sweep(
            scorer,
            judge2,
            original=state.editable.files,
            candidate=final_files,
            records=state.all_records,
            siblings=siblings,
            cfg=cfg,
        )
        if state.final and not state.final.accepted:
            label = "NOT RECOMMENDED (likely overfit)"
            exit_code = 1

    diff = combined_diff(state.editable.files, final_files).text
    report = build_report(state)
    report["label"] = label
    report["exit_code"] = exit_code
    write_outputs(
        cfg.out, files=output_files(state.editable, final_files), diff=diff, report=report
    )
    if not cfg.keep_sandbox:
        shutil.rmtree(state.layout.run_root, ignore_errors=True)
    return OptimizeOutcome(cast(Label, label), exit_code, report, None, cfg.out)
