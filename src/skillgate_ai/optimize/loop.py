"""Improve skill loop: iterate scoring, proposer rounds, strict final check."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from skillgate_ai.optimize.diff_gate import check_candidate_shape
from skillgate_ai.optimize.editable import changed_paths
from skillgate_ai.optimize.fixture_text import scan_leakage
from skillgate_ai.optimize.parallel import effective_parallel
from skillgate_ai.optimize.pass_util import all_pass, failing_runs
from skillgate_ai.optimize.prices import resolve_harness_name
from skillgate_ai.optimize.proposer import propose
from skillgate_ai.optimize.scoring import CaseRun

Phase = Literal["iter", "final"]


@dataclass
class ModelLoop:
    label: str
    harness: str | None
    model: str
    files: dict[str, str]
    edited: bool
    baseline: list[CaseRun]
    iteration_runs: list[CaseRun]
    final_runs: list[CaseRun]
    final_check_ran: bool
    result: Literal["pass", "fail"]
    stopped_reason: str
    rounds_evaluated: int


def log_round(
    state: Any,
    round_no: int,
    status: str,
    reason: str,
    changed: tuple[str, ...],
    runs: tuple = (),
    *,
    model: str = "",
    failing_case_ids: Sequence[str] = (),
    rerun_case_ids: Sequence[str] = (),
) -> None:
    train_ids = [r.id for r in state.split.train]
    held_ids = [r.id for r in state.split.held_out]
    train_fail = (
        sum(1 for r in failing_runs(runs, train_ids)) if runs and status == "evaluated" else 0
    )
    held_fail = (
        sum(1 for r in failing_runs(runs, held_ids)) if runs and status == "evaluated" else 0
    )
    still = sorted({r.case_id for r in runs if not (r.passed and not r.errored)}) if runs else ()
    row: dict[str, object] = {
        "round": round_no,
        "status": status,
        "reason": reason,
        "changed_files": list(changed),
        "train_failed_repeats": train_fail,
        "held_out_failed_repeats": held_fail,
        "model": model,
        "failing_case_ids": list(failing_case_ids),
        "rerun_case_ids": list(rerun_case_ids),
        "still_failing_case_ids": list(still),
    }
    state.rounds.append(row)
    log_path = state.layout.results / "log.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def check_candidate(state: Any, files: Mapping[str, str]) -> str:
    cfg = state.cfg
    code = check_candidate_shape(
        state.editable,
        files,
        max_lines=None,
        max_ratio=None,
        skill_name=cfg.pack.name,
        skillgate_root=state.layout.eval_root,
    )
    if code is not None:
        return f"{code}"
    hits = scan_leakage(files, state.editable, list(state.cases))
    if not hits:
        return ""
    kinds = Counter(h.kind for h in hits)
    counts = ", ".join(f"{k}={n}" for k, n in sorted(kinds.items()))
    return (
        f"LEAKAGE: copied held-out case text ({len(hits)} hit(s): {counts}). "
        "Held-out text is withheld. Rewrite the edit as a general rule; "
        "do not reuse case-specific wording, numbers, names or ids."
    )


def _iterate_runs(runs: Sequence[CaseRun]) -> list[CaseRun]:
    return [r for r in runs if getattr(r, "phase", "iter") in {"iter", "iterate"}]


def _latest_by_case(runs: Sequence[CaseRun]) -> dict[str, CaseRun]:
    out: dict[str, CaseRun] = {}
    for run in runs:
        if getattr(run, "phase", "iter") != "iter":
            continue
        out[run.case_id] = run
    return out


def failing_case_ids(runs: Sequence[CaseRun], case_ids: Sequence[str]) -> list[str]:
    by = _latest_by_case(runs)
    return sorted(
        cid for cid in case_ids if cid in by and not (by[cid].passed and not by[cid].errored)
    )


def _held_out_only(runs: Sequence[CaseRun], train_ids: list[str], held_ids: list[str]) -> bool:
    iter_r = _iterate_runs(runs)
    return all_pass(iter_r, train_ids, 1) and not all_pass(iter_r, held_ids, 1)


def _record_history(state: Any, label: str, run: CaseRun) -> None:
    hist = state.case_history.setdefault(label, {})
    hist.setdefault(run.case_id, []).append(
        {
            "phase": run.phase,
            "round": run.round_no,
            "run_index": run.run_index,
            "passed": run.passed,
            "errored": run.errored,
            "unscored_reason": run.unscored_reason,
            "jev_passed": run.jev_passed,
            "clef_passed": run.clef_passed,
            "jev_reasons": list(run.judge_reasons),
            "clef_reason": getattr(run, "clef_reason", ""),
            "failures": list(run.failures),
            "reasoning": list(getattr(run, "reasoning", ()) or ()),
        }
    )


def run_model_loop(
    state: Any,
    *,
    scorer: Any,
    agent: Any,
    echo: Callable[[str], None],
    label: str,
    harness: str | None = None,
    model: str | None = None,
    start_files: Mapping[str, str] | None = None,
    parallel: int | None = None,
    update_state: bool = True,
) -> ModelLoop:
    del echo, parallel
    cfg = state.cfg
    train_ids = [r.id for r in state.split.train]
    held_ids = [r.id for r in state.split.held_out]
    all_ids = [r.id for r in state.cases]
    orig_files = dict(state.editable.files)
    files = dict(start_files or orig_files)
    from skillgate_ai.optimize.models import default_llm_config

    llm = default_llm_config()
    resolved_harness = resolve_harness_name(
        harness if harness is not None else cfg.harness,
        llm,
    )
    iteration_runs: list[CaseRun] = []
    rounds_evaluated = 0
    feedback = ""

    def score_cases(
        case_ids: Sequence[str] | None,
        *,
        phase: Phase,
        round_no: int,
        fresh: bool,
        repeats: int,
    ) -> list[CaseRun]:
        cases = state.cases
        if case_ids is not None:
            want = set(case_ids)
            cases = [c for c in state.cases if c.id in want]
        par = effective_parallel(
            cfg.parallel,
            harness=resolved_harness,
            isolate_mcp=cfg.isolate_mcp,
        )
        batch = scorer.score(
            files,
            cases,
            model=model,
            harness=harness,
            fresh=fresh,
            phase=phase,
            round_no=round_no,
            repeats=repeats,
            parallel=par,
        )
        for run in batch:
            _record_history(state, label, run)
            if phase == "iter":
                iteration_runs.append(run)
        return batch

    baseline = score_cases(None, phase="iter", round_no=0, fresh=False, repeats=1)
    runs = list(baseline)
    final_check_ran = False
    final_runs: list[CaseRun] = []
    stopped_reason = "max_rounds"

    def finish_pass(reason: str) -> ModelLoop:
        return ModelLoop(
            label=label,
            harness=harness,
            model=model or cfg.agent_model,
            files=files,
            edited=files != orig_files,
            baseline=list(baseline),
            iteration_runs=list(iteration_runs),
            final_runs=list(final_runs),
            final_check_ran=final_check_ran,
            result="pass",
            stopped_reason=reason,
            rounds_evaluated=rounds_evaluated,
        )

    def finish_fail(reason: str, *, out_files: dict[str, str] | None = None) -> ModelLoop:
        out = out_files if out_files is not None else orig_files
        return ModelLoop(
            label=label,
            harness=harness,
            model=model or cfg.agent_model,
            files=dict(out),
            edited=out != orig_files,
            baseline=list(baseline),
            iteration_runs=list(iteration_runs),
            final_runs=list(final_runs),
            final_check_ran=final_check_ran,
            result="fail",
            stopped_reason=reason,
            rounds_evaluated=rounds_evaluated,
        )

    if all_pass(_iterate_runs(runs), all_ids, 1):
        final_check_ran = True
        final_runs = score_cases(
            None, phase="final", round_no=0, fresh=True, repeats=cfg.final_runs
        )
        runs = list(final_runs) + [r for r in runs if getattr(r, "phase", "") != "final"]
        if all_pass(final_runs, all_ids, cfg.final_runs):
            loop = finish_pass("baseline_all_pass")
        else:
            loop = finish_fail("final_check_failed", out_files=orig_files)
        if update_state:
            _apply_picked_state(state, loop, runs=baseline, final_runs=final_runs)
        return loop

    if _held_out_only(runs, train_ids, held_ids):
        loop = finish_fail("held_out_only_failures", out_files=orig_files)
        if update_state:
            _apply_picked_state(state, loop, runs=baseline, final_runs=baseline)
        return loop

    for round_no in range(1, cfg.max_rounds + 1):
        rounds_evaluated = round_no
        train_fail = failing_runs(_iterate_runs(runs), train_ids)
        if not train_fail:
            break
        p = propose(
            agent,
            state=state,
            base_files=files,
            failures=train_fail,
            feedback=feedback,
            round_no=round_no,
        )
        if p.error:
            log_round(state, round_no, "rejected", p.error, (), model=label)
            feedback = p.error
            continue
        if p.files is None:
            continue
        reason = check_candidate(state, p.files)
        changed = tuple(changed_paths(files, p.files))
        if reason:
            log_round(state, round_no, "rejected", reason, changed, model=label)
            feedback = reason
            continue
        files = dict(p.files)
        rerun_ids = failing_case_ids(runs, all_ids)
        new_runs = score_cases(
            rerun_ids,
            phase="iter",
            round_no=round_no,
            fresh=True,
            repeats=1,
        )
        runs = _merge_iterate(runs, new_runs)
        log_round(
            state,
            round_no,
            "evaluated",
            "",
            changed,
            tuple(new_runs),
            model=label,
            failing_case_ids=rerun_ids,
            rerun_case_ids=rerun_ids,
        )
        feedback = ""
        if _held_out_only(runs, train_ids, held_ids):
            loop = finish_fail("held_out_only_failures", out_files=orig_files)
            if update_state:
                _apply_picked_state(state, loop, runs=runs, final_runs=runs)
            return loop
        if all_pass(_iterate_runs(runs), all_ids, 1):
            break

    if all_pass(_iterate_runs(runs), all_ids, 1):
        final_check_ran = True
        final_runs = score_cases(
            None, phase="final", round_no=rounds_evaluated, fresh=True, repeats=cfg.final_runs
        )
        if all_pass(final_runs, all_ids, cfg.final_runs):
            loop = finish_pass("all_pass")
        else:
            loop = finish_fail("final_check_failed", out_files=orig_files)
        if update_state:
            _apply_picked_state(state, loop, runs=baseline + iteration_runs, final_runs=final_runs)
        return loop

    if _held_out_only(runs, train_ids, held_ids):
        stopped_reason = "held_out_only_failures"
    else:
        stopped_reason = "max_rounds"
    loop = finish_fail(stopped_reason, out_files=orig_files)
    if update_state:
        _apply_picked_state(state, loop, runs=runs, final_runs=baseline)
    return loop


def _merge_iterate(existing: Sequence[CaseRun], new: Sequence[CaseRun]) -> list[CaseRun]:
    touched = {r.case_id for r in new if getattr(r, "phase", "iter") == "iter"}
    kept = [
        r for r in existing if getattr(r, "phase", "iter") != "iter" or r.case_id not in touched
    ]
    return kept + list(new)


def _apply_picked_state(
    state: Any,
    loop: ModelLoop,
    *,
    runs: Sequence[CaseRun],
    final_runs: Sequence[CaseRun],
) -> None:
    state.baseline = list(loop.baseline)
    state.final_runs = list(final_runs)
    state.result = loop.result
    state.stopped_reason = loop.stopped_reason
    state.edited = loop.edited
    state.final_check_ran = loop.final_check_ran
    state.picked_loop = loop
    if loop.result == "pass" and loop.edited:
        state.edited = True


def improve_skill(
    state: Any,
    *,
    scorer: Any,
    agent: Any,
    echo: Callable[[str], None],
) -> dict[str, str]:
    from skillgate_ai.optimize.bar import picked_label

    loop = run_model_loop(
        state,
        scorer=scorer,
        agent=agent,
        echo=echo,
        label=picked_label(state.cfg),
        harness=None,
        model=None,
        start_files=state.editable.files,
        update_state=True,
    )
    if loop.result == "pass":
        return loop.files
    return dict(state.editable.files)
