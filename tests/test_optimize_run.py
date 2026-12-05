"""run_optimize error handling and reports."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from optimize_fakes import FakeRunner, FakeSecondJudge

from skillgate_ai.errors import IngestError, SkillGateError
from skillgate_ai.optimize.config import build_config
from skillgate_ai.optimize.run import run_optimize

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"


def test_run_optimize_skill_gate_error_writes_aborted_report(tmp_path: Path) -> None:
    cfg = build_config(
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
    cfg = build_config(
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
