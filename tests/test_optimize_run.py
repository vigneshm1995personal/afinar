"""run_optimize error handling and reports."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from optimize_build_util import build_cfg
from optimize_fakes import FakeRunner, FakeSecondJudge

from skillgate_ai.errors import IngestError, SkillGateError
from skillgate_ai.optimize.run import run_optimize

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"


def test_run_optimize_skill_gate_error_writes_aborted_report(tmp_path: Path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": False,
            "budget_usd": 50,
            "out": str(tmp_path / "out"),
            "max_rounds": 0,
        },
    )

    def boom(*_args, **_kwargs):
        raise IngestError("strict ingest failed during optimize")

    with patch("skillgate_ai.optimize.run._second_judge_held_out", side_effect=boom):
        outcome = run_optimize(
            cfg,
            runner=FakeRunner(),
            judge2=FakeSecondJudge(),
            echo=lambda _s: None,
        )

    assert outcome.exit_code == 2
    assert outcome.report is not None
    assert outcome.report["status"] == "aborted"
    assert outcome.report["stopped_reason"] == (
        "error: IngestError: strict ingest failed during optimize"
    )
    report_json = tmp_path / "out" / "report.json"
    assert report_json.is_file()
    assert "strict ingest failed" in report_json.read_text(encoding="utf-8")


def test_preflight_kind_split_refusal_dry_run_exit_2_no_paid_calls(
    tmp_path: Path, monkeypatch
) -> None:
    from optimize_cases_util import six_case_uncoverable_pack
    from optimize_fakes import FakeRunner, FakeSecondJudge

    runner = FakeRunner()
    judge = FakeSecondJudge()

    recs = six_case_uncoverable_pack()

    def fake_records(*_args, **_kwargs):
        return recs

    from skillgate_ai.optimize.cases import split_cases as real_split

    def fail_split(_authored, *, holdout, seed):
        return real_split(recs, holdout=0.7, seed=seed)

    monkeypatch.setattr("skillgate_ai.optimize.run.records_from_pack", fake_records)
    monkeypatch.setattr("skillgate_ai.optimize.run.split_cases", fail_split)
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "split-out"),
        },
    )
    out = Path(cfg.out)
    from skillgate_ai.optimize.cases import ROLE_COVERAGE_HINT

    with pytest.raises(SkillGateError) as exc:
        run_optimize(cfg, runner=runner, judge2=judge, echo=lambda _s: None)
    assert exc.value.exit_code == 2
    assert exc.value.hint == ROLE_COVERAGE_HINT
    assert "Missing from held-out: trap." in str(exc.value)
    assert runner.calls == 0
    assert judge.calls == 0
    assert not out.exists()


def _eval_state(tmp_path, monkeypatch):
    from skillgate_ai.optimize.editable import candidate_sha, changed_paths
    from skillgate_ai.optimize.gates import GateOutcome, ReasonCode
    from skillgate_ai.optimize.run import Candidate, preflight
    from skillgate_ai.optimize.scoring import Scorer

    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": False,
            "budget_usd": 50,
            "out": str(tmp_path / "out"),
            "runs": 1,
            "screen": False,
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    scorer = Scorer(st.layout, cfg, st.ledger, 1, cfg.pack, runner=FakeRunner())
    st.baseline = scorer.score(
        st.editable.files, [r for r in st.all_records if r.origin == "authored"]
    )
    monkeypatch.setattr("skillgate_ai.optimize.run.check_candidate_shape", lambda *a, **k: None)
    monkeypatch.setattr("skillgate_ai.optimize.run.check_fixture_text", lambda *a, **k: ([], None))
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.win_gate",
        lambda *a, **k: GateOutcome(True, ReasonCode.OK, "win", {}),
    )
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.held_out_gate",
        lambda *a, **k: GateOutcome(True, ReasonCode.OK, "held_out", {}),
    )
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.win_gate",
        lambda *a, **k: GateOutcome(True, ReasonCode.OK, "win", {}),
    )
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.held_out_gate",
        lambda *a, **k: GateOutcome(True, ReasonCode.OK, "held_out", {}),
    )
    files = {**st.editable.files, "SKILL.md": st.editable.files["SKILL.md"] + "\nTweak.\n"}
    cand = Candidate(
        "cand",
        files,
        candidate_sha(files),
        "original",
        changed_paths(st.editable.files, files),
        "h",
        "g",
    )
    n_held = sum(1 for r in st.all_records if r.split == "held_out")
    return st, cand, scorer, FakeSecondJudge(), n_held


def test_evaluate_candidate_charges_held_out_second_judge(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.run import evaluate_candidate

    st, cand, scorer, judge, n_held = _eval_state(tmp_path, monkeypatch)
    before = st.ledger.by_kind()["second_judge"]
    evaluate_candidate(st, cand, scorer, judge)
    assert judge.calls == n_held
    assert n_held > 0
    assert st.ledger.by_kind()["second_judge"] - before == pytest.approx(0.02 * n_held)


def test_evaluate_candidate_budget_stop_before_second_judge(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.budget import BudgetStop
    from skillgate_ai.optimize.run import evaluate_candidate

    st, cand, scorer, judge, _n_held = _eval_state(tmp_path, monkeypatch)
    orig_check = st.ledger.check

    def wrap(kind, **kwargs):
        if kind == "second_judge":
            raise BudgetStop("cap")
        return orig_check(kind, **kwargs)

    monkeypatch.setattr(st.ledger, "check", wrap)
    with pytest.raises(BudgetStop):
        evaluate_candidate(st, cand, scorer, judge)
    assert judge.calls == 0


def test_final_reserve_released_before_after_runs(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.budget import SpendLedger
    from skillgate_ai.optimize.gates import GateOutcome, ReasonCode

    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": False,
            "budget_usd": 50,
            "out": str(tmp_path / "reserve-out"),
            "runs": 1,
            "candidate": str(FIXTURES / "human-fix"),
            "screen": False,
            "optimizer_model": "claude:claude-sonnet-5-5",
        },
    )
    runner = FakeRunner()
    monkeypatch.setattr("skillgate_ai.optimize.run.check_candidate_shape", lambda *a, **k: None)
    monkeypatch.setattr("skillgate_ai.optimize.run.check_fixture_text", lambda *a, **k: ([], None))
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.win_gate",
        lambda *a, **k: GateOutcome(True, ReasonCode.OK, "win", {}),
    )
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.held_out_gate",
        lambda *a, **k: GateOutcome(True, ReasonCode.OK, "held_out", {}),
    )
    monkeypatch.setattr(
        "skillgate_ai.optimize.sweep.final_sweep",
        lambda *a, **k: GateOutcome(True, ReasonCode.OK, "sweep", {}),
    )

    release_calls: list[float] = []
    real_release = SpendLedger.release_reserve

    def wrap_release(self):
        release_calls.append(self.reserve_usd)
        return real_release(self)

    monkeypatch.setattr(SpendLedger, "release_reserve", wrap_release)
    outcome = run_optimize(cfg, runner=runner, judge2=FakeSecondJudge(), echo=lambda _s: None)
    assert outcome.exit_code == 0
    assert outcome.report is not None
    assert outcome.report["label"] == "RECOMMENDED"
    assert release_calls, "expected release_reserve before after_runs"
    assert release_calls[0] > 0


def test_existing_goals_unaffected_by_ladder(tmp_path, monkeypatch) -> None:
    from optimize_fakes import FakeRunner, FakeSecondJudge

    # performance path with candidate
    cfg = build_cfg(
        FIXTURES / "expanded" / "payroll-prep",
        {
            "dry_run": False,
            "budget_usd": 50,
            "out": str(tmp_path / "perf"),
            "goal": "performance",
            "runs": 1,
            "candidate": str(FIXTURES / "human-fix"),
            "screen": False,
            "optimizer_model": "claude:claude-sonnet-5-5",
        },
    )
    monkeypatch.setattr("skillgate_ai.optimize.run.check_candidate_shape", lambda *a, **k: None)
    monkeypatch.setattr("skillgate_ai.optimize.run.check_fixture_text", lambda *a, **k: ([], None))
    monkeypatch.setattr(
        "skillgate_ai.optimize.sweep.final_sweep",
        lambda *a, **k: __import__(
            "skillgate_ai.optimize.gates", fromlist=["GateOutcome", "ReasonCode"]
        ).GateOutcome(
            True,
            __import__("skillgate_ai.optimize.gates", fromlist=["ReasonCode"]).ReasonCode.OK,
            "sweep",
            {},
        ),
    )
    out = run_optimize(cfg, runner=FakeRunner(), judge2=FakeSecondJudge(), echo=lambda _s: None)
    assert out.report is not None
    assert "confidence" not in out.report
    assert "ladder" not in out.report
    assert "overfitting" not in out.report
    assert out.report["models"]["recommended_model"] is None

    # cost goal
    cfg_cost = build_cfg(
        FIXTURES / "expanded" / "payroll-prep",
        {
            "dry_run": False,
            "budget_usd": 50,
            "out": str(tmp_path / "cost"),
            "goal": "cost",
            "runs": 1,
            "candidate": str(FIXTURES / "human-fix"),
            "screen": False,
            "optimizer_model": "claude:claude-sonnet-5-5",
        },
    )
    out_cost = run_optimize(
        cfg_cost,
        runner=FakeRunner(),
        judge2=FakeSecondJudge(),
        echo=lambda _s: None,
    )
    assert out_cost.report is not None
    assert "ladder" not in out_cost.report
    assert "overfitting" not in out_cost.report

    # model goal
    cfg_model = build_cfg(
        FIXTURES / "expanded" / "payroll-prep",
        {
            "dry_run": False,
            "budget_usd": 50,
            "out": str(tmp_path / "model"),
            "goal": "model",
            "model_ladder": "claude:haiku",
            "runs": 1,
            "candidate": str(FIXTURES / "human-fix"),
            "screen": False,
            "optimizer_model": "claude:claude-sonnet-5-5",
        },
    )
    out_model = run_optimize(
        cfg_model,
        runner=FakeRunner(),
        judge2=FakeSecondJudge(),
        echo=lambda _s: None,
    )
    assert out_model.report is not None
    assert "ladder" not in out_model.report


def test_session_continues_after_agent_escape(tmp_path: Path, monkeypatch) -> None:
    from optimize_fakes import FakeRunner

    from skillgate_ai.errors import WORKSPACE_ESCAPE_MESSAGE
    from skillgate_ai.gate import CheckResult

    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": False,
            "cache": False,
            "budget_usd": 50,
            "runs": 1,
            "out": str(tmp_path / "out"),
            "max_rounds": 0,
        },
    )
    calls = {"n": 0}
    base_runner = FakeRunner()

    def runner(pack, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return CheckResult(
                report=None,
                exit_code=2,
                error={
                    "escaped_paths": ["/outside"],
                    "escaped_path_count": 1,
                    "message": WORKSPACE_ESCAPE_MESSAGE,
                },
            )
        return base_runner(pack, **kwargs)

    monkeypatch.setattr("skillgate_ai.optimize.loop.run_agent_loop", lambda *a, **k: None)
    outcome = run_optimize(cfg, runner=runner, judge2=FakeSecondJudge(), echo=lambda _s: None)
    assert outcome.report is not None
    assert outcome.report["status"] == "done"
    assert outcome.report.get("stopped_reason") != WORKSPACE_ESCAPE_MESSAGE
    assert outcome.report.get("aborted_detail") is None
    cases = outcome.report.get("cases") or []
    assert any(
        (c.get("primary_eval") or {}).get("unscored_reason") == "workspace_escape" for c in cases
    )


def test_optimizer_role_escape_still_aborts(tmp_path: Path, monkeypatch) -> None:
    from optimize_fakes import FakeRunner

    from skillgate_ai.errors import WORKSPACE_ESCAPE_MESSAGE, WorkspaceEscapeError

    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": False,
            "cache": False,
            "budget_usd": 50,
            "runs": 1,
            "out": str(tmp_path / "out-opt"),
            "max_rounds": 0,
        },
    )

    def boom(*a, **k):
        exc = WorkspaceEscapeError(["/outside/vault"])
        exc.optimize_escape_role = "optimizer"  # type: ignore[attr-defined]
        raise exc

    monkeypatch.setattr("skillgate_ai.optimize.loop.run_agent_loop", boom)
    outcome = run_optimize(cfg, runner=FakeRunner(), judge2=FakeSecondJudge(), echo=lambda _s: None)
    assert outcome.exit_code == 2
    assert outcome.report is not None
    assert outcome.report["status"] == "aborted"
    assert outcome.report["stopped_reason"] == WORKSPACE_ESCAPE_MESSAGE
    detail = outcome.report.get("aborted_detail") or {}
    assert detail.get("role") == "optimizer"
    assert detail.get("escaped_paths") == ["/outside/vault"]
