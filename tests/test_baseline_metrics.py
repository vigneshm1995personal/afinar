from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from afinar.baseline import (
    BaselineArm,
    BaselineComparison,
    CaseBaselineRow,
    format_baseline_table,
    load_recorded_baseline,
    run_baseline_comparison,
)
from afinar.baseline import BaselineComparison as BC
from afinar.cli.tree import app
from afinar.engine.models import SuiteReport, TaskReport
from afinar.errors import AGENT_TIMEOUT_MESSAGE
from afinar.gate import CheckResult

runner = CliRunner()


def test_legacy_comparison_reports_arm_metrics_and_deltas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = tmp_path / "broken"
    broken.mkdir()

    def fake_run_check(_pack, **kwargs):
        arm = (kwargs.get("eval_config_extra") or {}).get("baseline_arm", "none")
        usage = {
            "tokens_in": {"none": 10, "skill": 20, "baseline": 15}[str(arm)],
            "tokens_out": 5,
            "cost_usd": 0.01,
        }
        passed = {"none": False, "skill": True, "baseline": False}.get(str(arm), False)
        task = TaskReport(
            task_id="c1",
            prompt="p",
            expect_skill=None,
            passed=passed,
            scores=[],
            selected_skill=None,
            usage=usage,
        )
        report = SuiteReport(
            suite="s",
            title="t",
            skill="sk",
            harness="h",
            sandbox="local",
            passed=passed,
            tasks=[task],
            config={"model": "m", "harness": "h"},
        )
        return CheckResult(report=report, exit_code=0)

    monkeypatch.setattr("afinar.baseline.run_check", fake_run_check)
    comp = run_baseline_comparison(tmp_path, baseline_skill=broken)
    data = comp.to_dict()
    assert set(data["arm_metrics"]) == {"none", "skill", "baseline"}
    assert "skill_vs_none" in data["deltas"]
    table = format_baseline_table(comp)
    assert table.count("wall") >= 3


@pytest.mark.parametrize(
    ("baseline_passes", "expected"),
    [
        ({"c1"}, 50.0),
        ({"c1", "c2", "c3"}, 0.0),
        ({"c1", "c2", "c3", "c4"}, -25.0),
    ],
)
def test_quality_pts_against_the_baseline_skill_uses_both_pass_rates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    baseline_passes: set[str],
    expected: float,
) -> None:
    old = tmp_path / "old"
    old.mkdir()
    passing = {"none": set(), "skill": {"c1", "c2", "c3"}, "baseline": baseline_passes}

    def fake_run_check(_pack, **kwargs):
        arm = str((kwargs.get("eval_config_extra") or {}).get("baseline_arm", "none"))
        tasks = [
            TaskReport(
                task_id=cid,
                prompt="p",
                expect_skill=None,
                passed=cid in passing[arm],
                scores=[],
                selected_skill=None,
                usage={"tokens_in": 10, "tokens_out": 5, "cost_usd": 0.01},
            )
            for cid in ("c1", "c2", "c3", "c4")
        ]
        report = SuiteReport(
            suite="s",
            title="t",
            skill="sk",
            harness="h",
            sandbox="local",
            passed=False,
            tasks=tasks,
            config={"model": "m", "harness": "h"},
        )
        return CheckResult(report=report, exit_code=0)

    monkeypatch.setattr("afinar.baseline.run_check", fake_run_check)
    deltas = run_baseline_comparison(tmp_path, baseline_skill=old).to_dict()["deltas"]

    assert deltas["skill_vs_baseline"]["quality_pts"] == expected
    assert deltas["skill_vs_none"]["quality_pts"] == 75.0


def test_load_recorded_baseline_without_arm_metrics(tmp_path: Path) -> None:
    data = {
        "pack": str(tmp_path),
        "arms": [{"id": "none", "label": "no skill", "skill_path": None}],
        "cases": [{"id": "c1", "passed": {"none": True}}],
        "exit_code": 0,
    }
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    comp = load_recorded_baseline(path)
    assert comp.arm_metrics == {}


def test_delta_arm_timeout_exit_2_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def timeout_arm(_pack, **_kw):
        return CheckResult(
            report=None,
            exit_code=2,
            error={"message": AGENT_TIMEOUT_MESSAGE, "hint": None},
        )

    monkeypatch.setattr("afinar.baseline.run_check", timeout_arm)
    comp = run_baseline_comparison(tmp_path)
    assert comp.exit_code == 2
    assert AGENT_TIMEOUT_MESSAGE in (comp.message or "")


def test_delta_regression_still_exits_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = Path(__file__).resolve().parents[1]
    pack = root / "skills" / "pdf"
    baseline = tmp_path / "baseline-skill"
    baseline.mkdir()
    (baseline / "SKILL.md").write_text("---\nname: pdf\n---\n", encoding="utf-8")
    comp = BC(
        pack=pack,
        arms=[
            BaselineArm("none", "no skill", None, "none"),
            BaselineArm("skill", "skill", None, "with"),
        ],
        rows=[CaseBaselineRow("x", {"none": True, "skill": False})],
        exit_code=1,
        regression=True,
        activation_pct=0.0,
        message="Regression",
    )
    monkeypatch.setattr("afinar.baseline.run_baseline_comparison", lambda *_a, **_k: comp)
    monkeypatch.setattr("afinar.cli.cmd_delta.run_baseline_comparison", lambda *_a, **_k: comp)
    result = runner.invoke(app, ["delta", str(baseline), str(pack)])
    assert result.exit_code == 1


def test_check_legacy_baseline_regression_still_exits_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "SKILL.md").write_text("---\nname: p\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\nskill: p\ncases:\n  - id: c1\n    status: pinned\n    prompt: hi\n",
        encoding="utf-8",
    )
    comp = BaselineComparison(
        pack=pack,
        arms=[BaselineArm("none", "no skill", None, "none")],
        rows=[CaseBaselineRow("c1", {"none": True, "skill": False})],
        exit_code=1,
        regression=True,
        activation_pct=0.0,
        message="Regression",
    )
    monkeypatch.setattr("afinar.baseline.run_baseline_comparison", lambda *_a, **_k: comp)
    result = runner.invoke(app, ["check", str(pack), "--baseline"])
    assert result.exit_code == 1
