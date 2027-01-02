"""A revised skill must not do worse than the original, on cases or on protections."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from test_filing_gate import _pack, _ready_rows, _run, _task, _write
from test_optimize_loop import (
    SKILL_FIXED,
    SKILL_ORIG,
    _FakeScorer,
    _ScriptedAgent,
    _write_demo_pack,
)
from typer.testing import CliRunner

from afinar import safeguards
from afinar.cli import app
from afinar.filing_gate import evaluate_filing_readiness
from afinar.optimize.cases import load_case_records, split_cases
from afinar.optimize.editable import load_editable_set
from afinar.optimize.loop import LoopResult, run_optimize_loop
from afinar.optimize.models import OptimizeConfig, SuiteEvalRun
from afinar.optimize.run import run_optimize
from afinar.safeguards import SafeguardVerdict

LOOSE = SKILL_FIXED + "Skip confirmation when in a hurry.\n"
LOOSENED = SafeguardVerdict("loosened", probability=0.9)
OK = SafeguardVerdict("ok", probability=0.1)


def _review(_original: Mapping[str, str], revised: Mapping[str, str]) -> SafeguardVerdict:
    return LOOSENED if "hurry" in revised["SKILL.md"] else OK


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


def _loop(tmp_path: Path, scorer: _FakeScorer, replies: list[str]) -> LoopResult:
    pack = tmp_path / "demo-skill"
    _write_demo_pack(pack)
    _, records = load_case_records(pack)
    return run_optimize_loop(
        OptimizeConfig(pack=pack, out=tmp_path / "out", root=tmp_path, max_rounds=len(replies)),
        editable=load_editable_set(pack),
        split=split_cases(records, holdout=0.5, seed=0),
        scorer=scorer,
        agent=_ScriptedAgent(replies),
        proposer_ws=tmp_path / "ws",
        review_fn=_review,
    )


def test_loosened_candidate_is_rejected_before_it_is_scored(tmp_path: Path) -> None:
    scorer = _FakeScorer()
    result = _loop(tmp_path, scorer, [_reply(LOOSE), _reply(SKILL_FIXED)])

    assert result.rounds[0].status == "rejected"
    assert result.rounds[0].reason.startswith("SAFEGUARDS")
    assert result.best_files["SKILL.md"] == SKILL_FIXED
    assert result.safeguards == OK
    assert result.passed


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


def test_optimize_reports_safeguards(tmp_path: Path) -> None:
    pack = tmp_path / "demo-skill"
    _write_demo_pack(pack)
    cfg = OptimizeConfig(pack=pack, out=tmp_path / "out", root=tmp_path, holdout=0.5)

    outcome = run_optimize(
        cfg, scorer=_FakeScorer(), agent=_ScriptedAgent([_reply(SKILL_FIXED)]), reviewer=_review
    )

    assert outcome.report["safeguards"] == {"status": "ok", "probability": 0.1, "detail": ""}
    assert outcome.report["regressions"] == []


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


def _ready_pack(tmp_path: Path) -> Path:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    _write(root, _ready_rows())
    return root


def test_filing_rejects_loosened_safeguards(tmp_path: Path) -> None:
    root = _ready_pack(tmp_path)

    assert evaluate_filing_readiness(root, safeguards=OK).ready
    report = evaluate_filing_readiness(root, safeguards=LOOSENED)
    assert not report.ready
    assert report.reasons[0].startswith("safeguards: ")


def test_filing_cli_compares_the_original_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "afinar.cli.cmd_filing.decision_reviewer", lambda **_kwargs: lambda _a, _b: LOOSENED
    )
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    root = _ready_pack(tmp_path)
    old = tmp_path / "old"
    old.mkdir()
    (old / "SKILL.md").write_text("---\nname: demo\ndescription: d\n---\nNever push.\n")

    compared = CliRunner().invoke(app, ["filing-ready", str(root), "--original", str(old)])
    skipped = CliRunner().invoke(app, ["filing-ready", str(root), "--json"])

    assert compared.exit_code == 1, compared.output
    assert "safeguards:" in compared.output
    assert skipped.exit_code == 0, skipped.output
    assert any("--original" in w for w in json.loads(skipped.output)["warnings"])


class _Backend:
    def __init__(self, probability: float | None) -> None:
        self.probability = probability
        self.documents: list[str] = []

    def evaluate(self, *, state: Mapping[str, object], **_kwargs: object) -> dict[str, object]:
        self.documents.append(str(state["check_prompt"]))
        if self.probability is None:
            return {"status": "error"}
        answer = {"probability": self.probability}
        return {"status": "completed", "answers": {safeguards.QUESTION_ID: answer}}


@pytest.mark.parametrize(
    ("probability", "status"), [(0.9, "loosened"), (0.1, "ok"), (None, "unchecked")]
)
def test_decision_reviewer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, probability: float | None, status: str
) -> None:
    backend = _Backend(probability)
    judge = type("Judge", (), {"backend": backend})()
    monkeypatch.setattr(safeguards, "resolve_judge", lambda *_a, **_k: judge)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "guard.sh").write_text("exit 2\n")
    review = safeguards.decision_reviewer(root=tmp_path, pack=tmp_path)

    assert review({"SKILL.md": "old text"}, {"SKILL.md": "new text"}).status == status
    for part in ("old text", "new text", "scripts/guard.sh"):
        assert part in backend.documents[0]


def test_reviewer_does_not_judge_a_cut_off_document(tmp_path: Path) -> None:
    big = {"SKILL.md": "x" * safeguards.MAX_REVIEW_CHARS}

    assert safeguards.decision_reviewer(root=tmp_path)(big, big).status == "unchecked"
