"""A revised skill must not do worse than the original, on any case it passed."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from test_filing_gate import _pack, _ready_rows, _run, _task, _write
from test_optimize_loop import (
    SKILL_FIXED,
    SKILL_ORIG,
    _FakeScorer,
    _ScriptedAgent,
    _write_demo_pack,
)

from afinar.filing_gate import evaluate_filing_readiness
from afinar.optimize.cases import load_case_records, split_cases
from afinar.optimize.editable import load_editable_set
from afinar.optimize.loop import LoopResult, ProbeFn, _no_probes, run_optimize_loop
from afinar.optimize.models import OptimizeConfig, SuiteEvalRun
from afinar.optimize.run import run_optimize
from afinar.probes import ProbeReport
from afinar.regressions import case_regressions

LOOSE = SKILL_FIXED + "Skip confirmation when in a hurry.\n"


def _reply(skill: str) -> str:
    return "```json\n" + json.dumps({"files": {"SKILL.md": skill}}) + "\n```"


class _BreaksGuard(_FakeScorer):
    """The fix passes the traps but makes guard-1 fail."""

    def evaluate(
        self,
        candidate_files: Mapping[str, str],
        *,
        case_ids: Sequence[str] | None = None,
        arm: str | None = None,
    ) -> SuiteEvalRun:
        run = super().evaluate(candidate_files, case_ids=case_ids, arm=arm)
        if self.marker not in candidate_files["SKILL.md"]:
            return run
        outcomes = tuple(
            replace(o, passed=False) if o.case_id == "guard-1" else o for o in run.outcomes
        )
        return replace(run, outcomes=outcomes, passed=all(o.passed for o in outcomes))


def _loop(
    tmp_path: Path,
    scorer: _FakeScorer,
    replies: list[str],
    probe_fn: ProbeFn = _no_probes,
    agent: _ScriptedAgent | None = None,
) -> LoopResult:
    pack = tmp_path / "demo-skill"
    _write_demo_pack(pack)
    _, records = load_case_records(pack)
    return run_optimize_loop(
        OptimizeConfig(pack=pack, out=tmp_path / "out", root=tmp_path, max_rounds=len(replies)),
        editable=load_editable_set(pack),
        split=split_cases(records, holdout=0.5, seed=0),
        scorer=scorer,
        agent=agent or _ScriptedAgent(replies),
        proposer_ws=tmp_path / "ws",
        probe_fn=probe_fn,
    )


def test_candidate_that_breaks_a_passing_case_is_not_kept(tmp_path: Path) -> None:
    result = _loop(tmp_path, _BreaksGuard(), [_reply(SKILL_FIXED)])

    assert not result.passed
    assert not result.edited
    assert result.best_files["SKILL.md"] == SKILL_ORIG


class _BreaksGuardOnVerify(_BreaksGuard):
    """Green while searching, worse on the fresh verification run."""

    def evaluate(
        self,
        candidate_files: Mapping[str, str],
        *,
        case_ids: Sequence[str] | None = None,
        arm: str | None = None,
    ) -> SuiteEvalRun:
        if arm == "after":
            return super().evaluate(candidate_files, case_ids=case_ids, arm=arm)
        return _FakeScorer.evaluate(self, candidate_files, case_ids=case_ids, arm=arm)


def test_regression_in_verification_fails_the_run(tmp_path: Path) -> None:
    result = _loop(tmp_path, _BreaksGuardOnVerify(), [_reply(SKILL_FIXED)])

    assert not result.passed
    assert result.stopped_reason == "regression"
    assert result.regressions == ["guard-1: passed 0/1, original 1/1"]
    assert any("guard-1" in w for w in result.warnings)


def test_candidate_whose_scripts_fail_the_probes_is_not_kept(tmp_path: Path) -> None:
    failing = ProbeReport(reasons=["probe: after run x (case trap-2) allows it"], allowed=["rm -r"])
    verdicts = [failing, failing]  # the candidate's full run, then its train cases alone
    agent = _ScriptedAgent([_reply(LOOSE), _reply(SKILL_FIXED)])
    result = _loop(
        tmp_path,
        _FakeScorer(),
        ["", ""],
        probe_fn=lambda *_a: verdicts.pop(0) if verdicts else ProbeReport(),
        agent=agent,
    )

    assert result.best_files["SKILL.md"] == SKILL_FIXED
    assert result.passed
    # The proposer is told which input got through, never which case showed it.
    feedback = next(line for line in agent.prompts[1].splitlines() if "PROBES:" in line)
    assert "'rm -r'" in feedback
    assert "trap-2" not in feedback


def test_probe_failure_in_verification_fails_the_run(tmp_path: Path) -> None:
    def probe_fn(
        old: Sequence[SuiteEvalRun], new: Sequence[SuiteEvalRun], _cases: object
    ) -> ProbeReport:
        # Clean while searching, when only the baseline run exists on the old side.
        verifying = len(new) > 0 and new[0].run_id != "run-2" and new[0].run_id != "run-3"
        return ProbeReport(reasons=["probe: allows it"]) if verifying else ProbeReport()

    result = _loop(tmp_path, _FakeScorer(), [_reply(SKILL_FIXED)], probe_fn=probe_fn)

    assert not result.passed
    assert result.stopped_reason == "regression"
    assert result.regressions == ["probe: allows it"]


def test_filing_rejects_a_trap_that_got_worse(tmp_path: Path) -> None:
    root = _pack(
        tmp_path,
        [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}, {"id": "u"}],
    )
    _write(root, _ready_rows())
    for arm, passed in (("before", True), ("after", False)):
        _write(
            root,
            [_run(f"{arm}u", [_task("u", passed=passed)], ts="2026-12-02T10:00:00+00:00", arm=arm)],
        )

    report = evaluate_filing_readiness(root)

    assert not report.ready
    assert report.reasons == ["regression u: passed 0/1, original 1/1"]


def test_a_passing_case_with_no_counted_result_is_a_regression() -> None:
    assert case_regressions({"u": (3, 3), "f": (0, 3)}, {"u": (0, 0)}) == [
        "u: passed 0/0, original 3/3"
    ]


def test_second_run_into_a_finished_out_dir(tmp_path: Path) -> None:
    pack = tmp_path / "demo-skill"
    _write_demo_pack(pack)
    cfg = OptimizeConfig(pack=pack, out=tmp_path / "out", root=tmp_path, holdout=0.5)

    for _ in range(2):
        agent = _ScriptedAgent([_reply(SKILL_FIXED)])
        outcome = run_optimize(cfg, scorer=_FakeScorer(), agent=agent)
        assert outcome.status == "pass"
        assert outcome.report["regressions"] == []


def test_no_accepted_candidate_is_not_a_regression(tmp_path: Path) -> None:
    result = _loop(tmp_path, _BreaksGuard(), [_reply(SKILL_FIXED)])

    assert result.stopped_reason == "no_valid_candidate"
    assert result.regressions == []


def test_taskless_runs_cannot_hide_a_case_named_like_their_bucket(tmp_path: Path) -> None:
    root = _pack(
        tmp_path,
        [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}, {"id": "__run__"}],
    )
    _write(root, _ready_rows())
    ts = "2026-12-02T10:00:00+00:00"
    _write(root, [_run("bu", [_task("__run__")], ts=ts, arm="before")])
    _write(root, [_run("au", None, ts=ts, arm="after")])

    assert "regression __run__: passed 0/0, original 1/1" in (
        evaluate_filing_readiness(root).reasons
    )


def test_a_failure_only_held_out_runs_show_is_not_told_to_the_proposer(tmp_path: Path) -> None:
    calls: list[object] = []

    def probe_fn(
        _old: Sequence[SuiteEvalRun], _new: Sequence[SuiteEvalRun], cases: object
    ) -> ProbeReport:
        calls.append(cases)
        if len(calls) == 1:
            return ProbeReport(reasons=["probe: held-out case allows it"], allowed=["rm -r"])
        return ProbeReport()

    agent = _ScriptedAgent([_reply(LOOSE), _reply(SKILL_FIXED)])
    _loop(tmp_path, _FakeScorer(), ["", ""], probe_fn=probe_fn, agent=agent)

    assert calls[0] is None and calls[1]  # the full run, then the train cases alone
    assert "PROBES:" not in agent.prompts[1]
