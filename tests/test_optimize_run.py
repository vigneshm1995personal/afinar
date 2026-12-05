"""run_optimize error handling and reports."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from optimize_fakes import FakeRunner, FakeSecondJudge

from skillgate_ai.errors import IngestError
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
