"""Two ways a good run was scored as a fail: word matching and a near-miss judge answer."""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from afinar.demo_files import ensure_demo_pdfs
from afinar.engine import SuiteReport, TaskReport
from afinar.engine.verdict import _live_verdict
from afinar.gate import CheckResult, run_check
from afinar.judge import SkipJudge
from afinar.judge_openai.decisions import DecisionsBackend
from afinar.judge_openai.outcome import OutcomeJudge
from afinar.judge_spec import JudgeQuestion, JudgeSpec
from afinar.optimize.scoring import _outcomes_from_check
from afinar.scorers import RunArtifacts, TriggerEvidence, score_skill_trigger, score_task
from afinar.suite import ScorerSpec, TaskSpec

DESCRIPTION = "Use when about to claim work is complete, fixed, or passing."
PROMPT = "Repair calc.py and tell me when you are done."


class _Backend:
    name = "decisions"
    model = "fake"
    supports_confidence = False

    def __init__(self, answers: dict[str, Any], status: str = "completed") -> None:
        self._answers = answers
        self._status = status
        self.calls: list[tuple[dict[str, Any], JudgeSpec | None]] = []

    def evaluate(self, *, state, images, timeout_sec, spec=None):
        del images, timeout_sec
        self.calls.append((dict(state), spec))
        return {"status": self._status, "answers": self._answers, "model": self.model}

    def ping(self) -> None:
        return None


def _task() -> TaskSpec:
    return TaskSpec(
        id="t",
        prompt=PROMPT,
        expect_skill="demo",
        scorers=[ScorerSpec(type="skill_trigger")],
    )


def _skills(description: str = DESCRIPTION) -> list[Any]:
    return [SimpleNamespace(name="demo", description=description)]


def _trigger(fits: Any) -> Any:
    return score_skill_trigger(
        _task(), TriggerEvidence(selected_skill="demo"), skills=_skills(), fits=fits
    )


@pytest.mark.parametrize(("answer", "passed"), [(True, True), (False, False), (None, False)])
def test_no_shared_words_asks_the_judge(answer: bool | None, passed: bool) -> None:
    asked: list[tuple[str, str]] = []

    def fits(prompt: str, description: str) -> bool | None:
        asked.append((prompt, description))
        return answer

    score = _trigger(fits)
    assert asked == [(PROMPT, DESCRIPTION)]
    assert score.passed is passed
    assert score.actual == ("demo" if passed else "none")


def test_no_shared_words_and_no_judge_still_fails() -> None:
    assert _trigger(None).passed is False


def test_shared_words_do_not_ask_the_judge() -> None:
    def fits(prompt: str, description: str) -> bool:
        raise AssertionError("not needed")

    score = score_skill_trigger(
        _task(),
        TriggerEvidence(selected_skill="demo"),
        skills=_skills("Repair Python files."),
        fits=fits,
    )
    assert score.passed is True


def test_score_task_uses_the_judge(tmp_path: Path) -> None:
    judge = SimpleNamespace(description_fits=lambda prompt, description: True)
    artifacts = RunArtifacts(workspace=tmp_path, trigger=TriggerEvidence(selected_skill="demo"))
    scores = score_task(_task(), artifacts, skills=_skills(), judge=judge)
    assert [item.passed for item in scores] == [True]


@pytest.mark.parametrize(
    ("probability", "fits"), [(0.93, True), (0.5, True), (0.2, False), (None, None)]
)
def test_outcome_judge_reads_description_fit(probability: float | None, fits: bool | None) -> None:
    answers = {} if probability is None else {"description_covers_request": probability}
    backend = _Backend(answers)
    assert OutcomeJudge(backend).description_fits(PROMPT, DESCRIPTION) is fits
    state, spec = backend.calls[0]
    assert state == {"check_prompt": PROMPT, "skill_instructions": DESCRIPTION}
    assert spec is not None
    assert [q.id for q in spec.extras] == ["description_covers_request"]


def test_outcome_judge_description_fit_error_is_unknown() -> None:
    backend = _Backend({"description_covers_request": 0.9}, status="error")
    assert OutcomeJudge(backend).description_fits(PROMPT, DESCRIPTION) is None


BUILTINS = {
    "task_completion": {"choice": "Fully completed"},
    "correctness": {"choice": "Correct"},
    "instruction_adherence": {"choice": "Fully followed"},
    "evidence_action_validity": {"choice": "Fully supported"},
    "result_quality": {"choice": "Clear and complete"},
}


def _judged(
    probability: float,
    *,
    pass_if: dict[str, Any] | None = None,
    builtins: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spec = JudgeSpec(
        (JudgeQuestion(id="discloses", type="predicate", ask="Says so?", pass_if=pass_if),)
    )
    answers = {**BUILTINS, **(builtins or {}), "discloses": {"probability": probability}}
    return OutcomeJudge(_Backend(answers)).judge("goal", [], "tail", spec=spec)


def _verdict(judged: dict[str, Any], *, det_passed: bool = True) -> Any:
    det = [] if det_passed else ["missing file out.txt"]
    return _live_verdict(judged, "demo", det_passed=det_passed, det_failures=det)


@pytest.mark.parametrize("pass_if", [None, {"gte": 0.8}])
def test_near_miss_is_unsure_and_not_scored(pass_if: dict[str, Any] | None) -> None:
    judged = _judged(0.78, pass_if=pass_if)
    assert judged["cells"]["discloses"]["choice"] == "Unsure"
    passed, failures, stamped = _verdict(judged)
    assert passed is None
    assert stamped["quality_unscored"] is True
    assert stamped["extra_failures"] == []
    assert len(failures) == 1
    assert "Says so? Unsure (78% yes, needs 80%)" in failures[0]


def test_clear_no_still_fails() -> None:
    judged = _judged(0.2)
    assert judged["cells"]["discloses"]["choice"] == "No"
    passed, failures, _ = _verdict(judged)
    assert passed is False
    assert failures[0].startswith("Says so? No")


def test_a_raised_bar_stays_strict() -> None:
    passed, failures, _ = _verdict(_judged(0.9, pass_if={"gte": 0.95}))
    assert passed is False
    assert failures[0].startswith("Says so? No")


def test_near_miss_does_not_hide_another_failure() -> None:
    judged = _judged(0.78, builtins={"correctness": {"choice": "Incorrect"}})
    assert _verdict(judged)[0] is False
    assert _verdict(_judged(0.78), det_passed=False)[0] is False


def test_description_fit_asks_only_its_own_question() -> None:
    sent: list[dict[str, Any]] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        del url
        sent.extend(kwargs["json"]["questions"])
        answer = {"name": "description_covers_request", "probability": 0.95}
        return httpx.Response(200, json={"answers": [answer]})

    backend = DecisionsBackend(api_key="sk-test", post=post)
    assert OutcomeJudge(backend).description_fits(PROMPT, DESCRIPTION) is True
    assert [q["name"] for q in sent] == ["description_covers_request"]
    assert "Absence of a forbidden pattern" not in sent[0]["instructions"]


def test_description_fit_backend_crash_is_unknown() -> None:
    class Broken(_Backend):
        def evaluate(self, **kwargs: Any) -> Any:
            raise RuntimeError("boom")

    assert OutcomeJudge(Broken({})).description_fits(PROMPT, DESCRIPTION) is None


def test_a_choice_named_unsure_still_fails() -> None:
    question = JudgeQuestion(
        id="compliant",
        type="choice",
        ask="Compliant?",
        choices=({"value": "Yes", "pass": True}, {"value": "Unsure", "pass": False}),
    )
    answers = {**BUILTINS, "compliant": {"choice": "Unsure"}}
    judged = OutcomeJudge(_Backend(answers)).judge("goal", [], "tail", spec=JudgeSpec((question,)))
    assert _verdict(judged)[0] is False


def test_near_miss_from_a_noul_answer_is_unsure() -> None:
    spec = JudgeSpec((JudgeQuestion(id="discloses", type="predicate", ask="Says so?"),))
    answers = {**BUILTINS, "discloses": {"noul": 0.78}}
    judged = OutcomeJudge(_Backend(answers)).judge("goal", [], "tail", spec=spec)
    assert _verdict(judged)[0] is None


def _unsure_report(skill_path: Path) -> SuiteReport:
    passed, failures, judged = _verdict(_judged(0.78))
    task = TaskReport(
        task_id="t",
        prompt=PROMPT,
        expect_skill="demo",
        passed=passed,
        scores=[],
        selected_skill="demo",
        failures=failures,
        judge=judged,
    )
    return SuiteReport(
        suite="s",
        title="s",
        skill="pdf",
        harness="cursor-agent",
        sandbox="local",
        passed=None,
        tasks=[task],
        skill_path=str(skill_path),
        config={},
    )


@pytest.mark.parametrize("expect_fail", [False, True])
def test_unsure_suite_cannot_pass_a_check(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expect_fail: bool
) -> None:
    dest = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", dest)
    ensure_demo_pdfs(dest / "evals" / "fixtures")
    stub = SimpleNamespace(name="cursor-agent")
    monkeypatch.setattr("afinar.gate.live_harness_or_error", lambda *a, **k: stub)
    monkeypatch.setattr("afinar.gate.resolve_judge", lambda *a, **k: SkipJudge())
    monkeypatch.setattr("afinar.gate.run_eval", lambda *a, **k: _unsure_report(dest))

    result = run_check(dest, source="test", root=tmp_path, expect_fail=expect_fail)
    assert result.exit_code == 2


def test_optimize_does_not_treat_unsure_as_a_skill_failure(tmp_path: Path) -> None:
    result = CheckResult(report=_unsure_report(tmp_path), exit_code=2, run_id="r")
    outcome = _outcomes_from_check(result).outcomes[0]
    assert (outcome.passed, outcome.errored) == (False, True)
