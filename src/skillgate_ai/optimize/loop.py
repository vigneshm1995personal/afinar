"""Improve skill loop: proposer rounds until all-pass or stop."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from skillgate_ai.optimize.bar import all_pass, failing_runs
from skillgate_ai.optimize.diff_gate import check_candidate_shape
from skillgate_ai.optimize.editable import changed_paths
from skillgate_ai.optimize.fixture_text import scan_leakage
from skillgate_ai.optimize.proposer import propose


def log_round(
    state: Any,
    round_no: int,
    status: str,
    reason: str,
    changed: tuple[str, ...],
    runs: tuple = (),
) -> None:
    train_ids = [r.id for r in state.split.train]
    held_ids = [r.id for r in state.split.held_out]
    train_fail = (
        sum(1 for r in failing_runs(runs, train_ids)) if runs and status == "evaluated" else 0
    )
    held_fail = (
        sum(1 for r in failing_runs(runs, held_ids)) if runs and status == "evaluated" else 0
    )
    row: dict[str, object] = {
        "round": round_no,
        "status": status,
        "reason": reason,
        "changed_files": list(changed),
        "train_failed_repeats": train_fail,
        "held_out_failed_repeats": held_fail,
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
    train_literals = sorted({h.literal for h in hits if h.split == "train"})
    held_n = sum(1 for h in hits if h.split == "held_out")
    msg = "LEAKAGE: copied case text: " + ", ".join(train_literals)[:500]
    if held_n:
        msg += f" (+{held_n} held-out hits not shown)"
    return msg


def improve_skill(
    state: Any,
    *,
    scorer: Any,
    agent: Any,
    echo: Callable[[str], None],
) -> dict[str, str]:
    del echo
    cfg = state.cfg
    all_ids = [r.id for r in state.cases]
    train_ids = [r.id for r in state.split.train]
    files = dict(state.editable.files)
    runs = state.baseline
    feedback = ""
    held_ids = [r.id for r in state.split.held_out]
    if all_pass(runs, all_ids, cfg.runs):
        state.result, state.stopped_reason = "pass", "baseline_all_pass"
        state.final_runs = runs
        return files
    if not failing_runs(runs, train_ids) and failing_runs(runs, held_ids):
        state.final_runs = runs
        state.result = "fail"
        state.stopped_reason = "final_check_failed"
        return dict(state.editable.files)
    for round_no in range(1, cfg.max_rounds + 1):
        train_fail = failing_runs(runs, train_ids)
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
            log_round(state, round_no, "rejected", p.error, ())
            feedback = p.error
            continue
        if p.files is None:
            continue
        reason = check_candidate(state, p.files)
        changed = tuple(changed_paths(files, p.files))
        if reason:
            log_round(state, round_no, "rejected", reason, changed)
            feedback = reason
            continue
        files = p.files
        runs = scorer.score(files, state.cases)
        log_round(state, round_no, "evaluated", "", changed, tuple(runs))
        feedback = ""
        if not failing_runs(runs, train_ids) and failing_runs(runs, held_ids):
            state.final_runs = runs
            state.result = "fail"
            state.stopped_reason = "final_check_failed"
            state.edited = files != dict(state.editable.files)
            return dict(state.editable.files)
        if all_pass(runs, all_ids, cfg.runs):
            break
    if all_pass(runs, all_ids, cfg.runs):
        state.final_runs = runs
        state.result, state.stopped_reason = "pass", "all_pass"
        state.edited = files != dict(state.editable.files)
        return files
    state.final_runs = list(state.baseline)
    state.result = "fail"
    held_ids = [r.id for r in state.split.held_out]
    if not failing_runs(runs, train_ids) and failing_runs(runs, held_ids):
        state.stopped_reason = "final_check_failed"
    else:
        state.stopped_reason = "max_rounds"
    return dict(state.editable.files)


def run_model_loop(
    state: Any,
    *,
    scorer: Any,
    agent: Any,
    echo: Callable[[str], None],
) -> dict[str, str]:
    state.baseline = scorer.score(state.editable.files, state.cases)
    return improve_skill(state, scorer=scorer, agent=agent, echo=echo)
