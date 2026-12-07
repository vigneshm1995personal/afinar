"""Improve skill loop: iterate scoring, proposer rounds, strict final check."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from skillgate_ai.optimize.bar import all_pass, failing_runs
from skillgate_ai.optimize.diff_gate import check_candidate_shape
from skillgate_ai.optimize.fixture_text import scan_leakage
from skillgate_ai.optimize.proposer import propose
from skillgate_ai.optimize.scoring import CaseRun

Phase = Literal["iterate", "final"]


@dataclass
class ModelLoop:
    """One model's optimize path: iterate waves then optional strict final check."""

    state: Any
    scorer: Any
    agent: Any
    echo: Callable[[str], None]
    train_ids: list[str]
    held_ids: list[str]
    all_ids: list[str]
    files: dict[str, str]
    runs: list[CaseRun]
    round_no: int = 0

    def score_iterate(
        self,
        *,
        only_cases: Sequence[str] | None = None,
        trajectory: str = "wave",
    ) -> list[CaseRun]:
        cases = self.state.cases
        if only_cases:
            want = set(only_cases)
            cases = [c for c in cases if c.id in want]
        if not cases:
            return list(self.runs)
        fresh = self.round_no == 0 and not only_cases
        new = self.scorer.score(
            self.files,
            cases,
            phase="iterate",
            round_no=self.round_no,
            trajectory=trajectory,
            repeats=1,
            fresh=fresh and trajectory == "wave",
        )
        return self._merge_runs(new, phase="iterate", repeats=1)

    def score_final(self) -> list[CaseRun]:
        cfg = self.state.cfg
        new = self.scorer.score(
            self.files,
            self.state.cases,
            phase="final",
            round_no=self.round_no,
            trajectory="final",
            repeats=cfg.final_runs,
            fresh=True,
        )
        return self._merge_runs(new, phase="final", repeats=cfg.final_runs)

    def _phase_runs(self, phase: Phase) -> list[CaseRun]:
        return [r for r in self.runs if getattr(r, "phase", "iterate") == phase]

    def _merge_runs(
        self, new: Sequence[CaseRun], *, phase: Phase, repeats: int
    ) -> list[CaseRun]:
        del repeats
        if phase == "final":
            self.runs = [r for r in self.runs if getattr(r, "phase", "") != "final"] + list(new)
        else:
            touched = {r.case_id for r in new}
            self.runs = [
                r
                for r in self.runs
                if getattr(r, "phase", "iterate") != "iterate" or r.case_id not in touched
            ] + list(new)
        return self.runs

    def iterate_train_all_pass(self) -> bool:
        return all_pass(self._phase_runs("iterate"), self.train_ids, 1)

    def iterate_held_all_pass(self) -> bool:
        return all_pass(self._phase_runs("iterate"), self.held_ids, 1)

    def final_all_pass(self) -> bool:
        return all_pass(self._phase_runs("final"), self.all_ids, self.state.cfg.final_runs)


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


def _held_out_only_on_iterate(loop: ModelLoop) -> bool:
    return loop.iterate_train_all_pass() and not loop.iterate_held_all_pass()


def improve_skill(
    loop: ModelLoop,
    *,
    feedback: str = "",
) -> dict[str, str]:
    state = loop.state
    cfg = state.cfg
    files = loop.files
    feedback_local = feedback

    if loop.iterate_train_all_pass() and loop.iterate_held_all_pass():
        final_runs = loop.score_final()
        state.final_runs = final_runs
        if loop.final_all_pass():
            state.result, state.stopped_reason = "pass", "baseline_all_pass"
        else:
            state.result = "fail"
            state.stopped_reason = "final_check_failed"
        return files

    if _held_out_only_on_iterate(loop):
        state.final_runs = list(loop.runs)
        state.result = "fail"
        state.stopped_reason = "held_out_only_failures"
        return dict(state.editable.files)

    for round_no in range(1, cfg.max_rounds + 1):
        loop.round_no = round_no
        train_fail = failing_runs(loop.runs, loop.train_ids)
        if not train_fail:
            break
        failed_ids = sorted({r.case_id for r in train_fail})
        loop.score_iterate(only_cases=failed_ids, trajectory="rerun")
        train_fail = failing_runs(loop.runs, loop.train_ids)
        if train_fail:
            p = propose(
                loop.agent,
                state=state,
                base_files=files,
                failures=train_fail,
                feedback=feedback_local,
                round_no=round_no,
            )
            if p.error:
                log_round(state, round_no, "rejected", p.error, ())
                feedback_local = p.error
                continue
            if p.files is None:
                continue
            reason = check_candidate(state, p.files)
            from skillgate_ai.optimize.editable import changed_paths

            changed = tuple(changed_paths(files, p.files))
            if reason:
                log_round(state, round_no, "rejected", reason, changed)
                feedback_local = reason
                continue
            files = p.files
            loop.files = files
            loop.score_iterate(trajectory="post_edit")
            log_round(state, round_no, "evaluated", "", changed, tuple(loop.runs))
            feedback_local = ""
            if _held_out_only_on_iterate(loop):
                state.final_runs = list(loop.runs)
                state.result = "fail"
                state.stopped_reason = "held_out_only_failures"
                state.edited = files != dict(state.editable.files)
                return dict(state.editable.files)
            if loop.iterate_train_all_pass() and loop.iterate_held_all_pass():
                break

    if loop.iterate_train_all_pass() and loop.iterate_held_all_pass():
        final_runs = loop.score_final()
        state.final_runs = final_runs
        if loop.final_all_pass():
            state.result, state.stopped_reason = "pass", "all_pass"
            state.edited = files != dict(state.editable.files)
            return files
        state.result = "fail"
        state.stopped_reason = "final_check_failed"
        state.edited = files != dict(state.editable.files)
        return files

    state.final_runs = list(loop.runs)
    state.result = "fail"
    if _held_out_only_on_iterate(loop):
        state.stopped_reason = "held_out_only_failures"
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
    train_ids = [r.id for r in state.split.train]
    held_ids = [r.id for r in state.split.held_out]
    all_ids = [r.id for r in state.cases]
    files = dict(state.editable.files)
    loop = ModelLoop(
        state=state,
        scorer=scorer,
        agent=agent,
        echo=echo,
        train_ids=train_ids,
        held_ids=held_ids,
        all_ids=all_ids,
        files=files,
        runs=[],
    )
    baseline = loop.score_iterate(trajectory="wave")
    state.baseline = [r for r in baseline if getattr(r, "phase", "iterate") == "iterate"]
    return improve_skill(loop)
