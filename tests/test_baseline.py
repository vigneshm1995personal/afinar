from __future__ import annotations

from pathlib import Path

import pytest

from afinar.baseline import (
    BaselineArm,
    BaselineComparison,
    CaseBaselineRow,
    _analyze,
    _delta_cell,
    _pass_cell,
    _task_pass_map,
    build_arms,
    format_baseline_table,
    load_recorded_baseline,
    merge_baseline_into_report,
    run_baseline_comparison,
)
from afinar.engine.models import SuiteReport, TaskReport
from afinar.errors import AfinarError
from afinar.gate import CheckResult


def test_load_recorded_baseline_preserves_message(tmp_path: Path) -> None:
    data = {
        "pack": str(tmp_path),
        "arms": [{"id": "none", "label": "no skill", "skill_path": None}],
        "cases": [{"id": "c1", "passed": {"none": True, "skill": True}}],
        "exit_code": 0,
        "message": "saved message",
    }
    import json

    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    comp = load_recorded_baseline(path)
    assert comp.message == "saved message"


def test_pass_and_delta_cells() -> None:
    assert _pass_cell(True) == "pass"
    assert _pass_cell(False) == "fail"
    assert _pass_cell(None) == "—"
    assert _delta_cell(True, True) == "0"
    assert _delta_cell(None, True) == "—"


def test_build_arms_includes_optional_baseline(tmp_path: Path) -> None:
    broken = tmp_path / "versions" / "broken"
    broken.mkdir(parents=True)
    arms = build_arms(tmp_path, baseline_skill=broken, skill_label="fixed")
    assert [a.id for a in arms] == ["none", "baseline", "skill"]
    assert arms[2].label == "fixed"


def test_case_row_pass_rate() -> None:
    arms = [
        BaselineArm("none", "no skill", None, "none"),
        BaselineArm("skill", "skill", None, "with"),
    ]
    row = CaseBaselineRow("c", {"none": False, "skill": True})
    rates = row.pass_rate(arms)
    assert rates == {"none": 0.0, "skill": 1.0}


def test_to_dict_and_merge_baseline_report() -> None:
    comp = BaselineComparison(
        pack=Path("/pack"),
        arms=[BaselineArm("none", "no skill", None, "none")],
        rows=[],
        exit_code=0,
        regression=False,
        activation_pct=0.0,
        message="ok",
    )
    merged = merge_baseline_into_report({"run": "1"}, comp)
    assert merged["run"] == "1"
    baseline = merged["baseline"]
    assert isinstance(baseline, dict)
    assert baseline["message"] == "ok"


def test_task_pass_map_and_empty_table() -> None:
    assert _task_pass_map(CheckResult(report=None, exit_code=1)) == {}
    task = TaskReport(
        task_id="a",
        prompt="p",
        expect_skill=None,
        passed=True,
        scores=[],
        selected_skill=None,
    )
    report = SuiteReport(
        suite="s",
        title="t",
        skill="sk",
        harness="h",
        sandbox="local",
        passed=True,
        tasks=[task],
    )
    assert _task_pass_map(CheckResult(report=report, exit_code=0)) == {"a": True}
    empty = BaselineComparison(
        pack=Path("p"),
        arms=[],
        rows=[],
        exit_code=0,
        regression=False,
        activation_pct=0.0,
    )
    assert format_baseline_table(empty) == ""


def test_analyze_baseline_arm_regression() -> None:
    arms = [
        BaselineArm("none", "no skill", None, "none"),
        BaselineArm("baseline", "broken", None, "with"),
        BaselineArm("skill", "fixed", None, "with"),
    ]
    rows = [CaseBaselineRow("x", {"none": False, "baseline": True, "skill": False})]
    regression, activation = _analyze(rows, arms)
    assert regression
    assert activation == 0.0


def test_run_baseline_comparison_monkeypatched(tmp_path: Path, monkeypatch) -> None:
    def fake_run_check(_pack, **kwargs):
        arm = (kwargs.get("eval_config_extra") or {}).get("baseline_arm", "none")
        passed = {"none": False, "skill": True, "baseline": False}.get(str(arm), False)
        task = TaskReport(
            task_id="case-1",
            prompt="do",
            expect_skill=None,
            passed=passed,
            scores=[],
            selected_skill=None,
        )
        report = SuiteReport(
            suite="s",
            title="t",
            skill="sk",
            harness="h",
            sandbox="local",
            passed=passed,
            tasks=[task],
        )
        return CheckResult(report=report, exit_code=0)

    monkeypatch.setattr("afinar.baseline.run_check", fake_run_check)
    broken = tmp_path / "broken"
    broken.mkdir()
    comp = run_baseline_comparison(tmp_path, baseline_skill=broken)
    assert comp.exit_code == 0
    assert comp.activation_pct == 100.0
    assert "delta (skill − none)" in format_baseline_table(comp)

    monkeypatch.setattr(
        "afinar.baseline.run_check",
        lambda *_a, **_k: CheckResult(
            report=None,
            exit_code=2,
            error={
                "message": "No agent is available to run checks.",
                "hint": "Checked agent CLIs:\n  Editor agent: not installed",
            },
        ),
    )
    failed = run_baseline_comparison(tmp_path)
    assert failed.exit_code == 2
    assert "Checked agent CLIs" in (failed.message or "")


def test_analyze_no_trigger_rows() -> None:
    arms = [BaselineArm("none", "no skill", None, "none")]
    regression, activation = _analyze(
        [CaseBaselineRow("x", {"none": True, "skill": None})],
        arms,
    )
    assert not regression
    assert activation == 0.0


def test_run_baseline_zero_activation_message(tmp_path: Path, monkeypatch) -> None:
    def fake_run_check(_pack, **kwargs):
        arm = (kwargs.get("eval_config_extra") or {}).get("baseline_arm", "none")
        passed = {"none": False, "skill": False}.get(str(arm), False)
        task = TaskReport(
            task_id="c1",
            prompt="p",
            expect_skill=None,
            passed=passed,
            scores=[],
            selected_skill=None,
        )
        report = SuiteReport(
            suite="s",
            title="t",
            skill="sk",
            harness="h",
            sandbox="local",
            passed=passed,
            tasks=[task],
        )
        return CheckResult(report=report, exit_code=0)

    monkeypatch.setattr("afinar.baseline.run_check", fake_run_check)
    comp = run_baseline_comparison(tmp_path)
    assert comp.exit_code == 1
    assert comp.activation_pct == 0.0
    assert "0% activation" in (comp.message or "")


def test_run_baseline_regression_exit_code(tmp_path: Path, monkeypatch) -> None:
    def fake_run_check(_pack, **kwargs):
        arm = (kwargs.get("eval_config_extra") or {}).get("baseline_arm", "none")
        passed = {"none": True, "skill": False}.get(str(arm), False)
        task = TaskReport(
            task_id="c1",
            prompt="p",
            expect_skill=None,
            passed=passed,
            scores=[],
            selected_skill=None,
        )
        report = SuiteReport(
            suite="s",
            title="t",
            skill="sk",
            harness="h",
            sandbox="local",
            passed=passed,
            tasks=[task],
        )
        return CheckResult(report=report, exit_code=0)

    monkeypatch.setattr("afinar.baseline.run_check", fake_run_check)
    comp = run_baseline_comparison(tmp_path)
    assert comp.exit_code == 1
    assert comp.regression
    assert comp.message is not None


def test_analyze_detects_regression_and_activation() -> None:
    arms = [
        BaselineArm("none", "no skill", None, "none"),
        BaselineArm("skill", "skill", Path("/pack"), "with"),
    ]
    rows = [
        CaseBaselineRow("a", {"none": False, "skill": True}),
        CaseBaselineRow("b", {"none": True, "skill": True}),
    ]
    regression, activation = _analyze(rows, arms)
    assert not regression
    assert activation == 50.0

    rows_bad = [CaseBaselineRow("a", {"none": True, "skill": False})]
    regression, activation = _analyze(rows_bad, arms)
    assert regression
    assert activation == 0.0


def test_format_baseline_table_includes_delta_column() -> None:
    from afinar.baseline import BaselineComparison

    comp = BaselineComparison(
        pack=Path("skills/credit-guard"),
        arms=[
            BaselineArm("none", "no skill", None, "none"),
            BaselineArm("skill", "skill", Path("/pack"), "with"),
        ],
        rows=[CaseBaselineRow("case-1", {"none": False, "skill": True})],
        exit_code=0,
        regression=False,
        activation_pct=100.0,
    )
    text = format_baseline_table(comp)
    assert "delta (skill − none)" in text
    assert "case-1" in text
    assert "+1" in text


def test_format_table_pass_fail_and_zero_activation_message() -> None:
    comp = BaselineComparison(
        pack=Path("p"),
        arms=[
            BaselineArm("none", "no skill", None, "none"),
            BaselineArm("skill", "skill", None, "with"),
        ],
        rows=[
            CaseBaselineRow(
                "a",
                {"none": False, "skill": False},
            )
        ],
        exit_code=1,
        regression=False,
        activation_pct=0.0,
        message="0% activation: the skill never changed outcomes versus no skill.",
    )
    text = format_baseline_table(comp)
    assert "fail" in text
    assert "0% activation" in text
    assert comp.message in text


def test_recorded_credit_guard_example() -> None:
    root = Path(__file__).resolve().parents[1]
    recorded = root / "skills" / "credit-guard" / "evals" / "recorded" / "baseline-show.json"
    comp = load_recorded_baseline(recorded)
    assert len(comp.arms) == 3
    assert comp.rows[0].by_arm["skill"] is True
    assert comp.rows[0].by_arm["baseline"] is False
    assert comp.activation_pct == 50.0


def test_run_baseline_comparison_surfaces_arm_error_without_report(
    tmp_path: Path, monkeypatch
) -> None:
    calls = {"n": 0}

    def fake_run_check(_pack, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            task = TaskReport(
                task_id="case-1",
                prompt="do",
                expect_skill=None,
                passed=False,
                scores=[],
                selected_skill=None,
            )
            report = SuiteReport(
                suite="s",
                title="t",
                skill="sk",
                harness="h",
                sandbox="local",
                passed=False,
                tasks=[task],
            )
            return CheckResult(report=report, exit_code=0)
        return CheckResult(
            report=None,
            exit_code=1,
            error={"message": "Skill folder not found: /up/x", "hint": None},
        )

    monkeypatch.setattr("afinar.baseline.run_check", fake_run_check)
    comp = run_baseline_comparison(tmp_path)
    assert comp.exit_code == 2
    assert comp.message is not None
    assert "Skill folder not found" in comp.message
    assert comp.rows == []


def test_run_baseline_comparison_checks_run_as_tryout(tmp_path: Path, monkeypatch) -> None:
    recorded: list[dict] = []

    def fake(_pack, **_kwargs):
        recorded.append(dict(_kwargs))
        return CheckResult(report=None, exit_code=0)

    monkeypatch.setattr("afinar.baseline.run_check", fake)
    row = {"id": "a", "prompt": "p", "should_trigger": True, "files": []}
    run_baseline_comparison(
        tmp_path,
        checks=[row],
    )
    assert len(recorded) == 2
    for call in recorded:
        assert call["tryout"] is True
        assert call["checks"] == [row]


def test_run_baseline_comparison_rejects_case_id_and_checks(tmp_path: Path) -> None:
    with pytest.raises(AfinarError) as caught:
        run_baseline_comparison(
            tmp_path,
            case_id="x",
            checks=[{"id": "a", "prompt": "p", "should_trigger": True, "files": []}],
        )
    assert caught.value.exit_code == 2


def test_run_baseline_comparison_rejects_empty_checks(tmp_path: Path) -> None:
    with pytest.raises(AfinarError) as caught:
        run_baseline_comparison(tmp_path, checks=[])
    assert caught.value.exit_code == 2


def test_skill_arm_none_staging(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from afinar.engine.task import _skill_arm_from_config, _stage_workspace
    from afinar.ingest import Skill
    from afinar.sandbox import open_sandbox
    from afinar.suite import TaskSpec

    skill = Skill(path=tmp_path, name="demo", description="", body="")
    task = TaskSpec(
        id="t1",
        prompt="do",
        expect_skill="demo",
        files=[],
        scorers=[],
    )
    harness = SimpleNamespace(name="cursor-agent")
    sandbox = open_sandbox("local", "skillgate-sandbox:v0")
    try:
        _stage_workspace(
            task,
            [skill],
            harness,
            sandbox,
            root=tmp_path,
            suite_dir=tmp_path,
            skill_root=tmp_path,
            run_config={"skill_arm": "none"},
        )
        selected = (sandbox.workspace / ".skillgate" / "selected.json").read_text(encoding="utf-8")
        assert '"skill": null' in selected
        skill_dir = sandbox.workspace / ".skillgate" / "skills"
        assert not skill_dir.exists() or not any(skill_dir.iterdir())
    finally:
        sandbox.close()
    assert _skill_arm_from_config({"skill_arm": "none"}) == "none"
