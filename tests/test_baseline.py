from __future__ import annotations

from pathlib import Path

from skillgate_ai.baseline import (
    BaselineArm,
    CaseBaselineRow,
    _analyze,
    format_baseline_table,
    load_recorded_baseline,
)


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
    from skillgate_ai.baseline import BaselineComparison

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


def test_recorded_credit_guard_example() -> None:
    root = Path(__file__).resolve().parents[1]
    recorded = root / "skills" / "credit-guard" / "evals" / "recorded" / "baseline-show.json"
    comp = load_recorded_baseline(recorded)
    assert len(comp.arms) == 3
    assert comp.rows[0].by_arm["skill"] is True
    assert comp.rows[0].by_arm["baseline"] is False
    assert comp.activation_pct == 50.0


def test_skill_arm_none_staging(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from skillgate_ai.engine.task import _skill_arm_from_config, _stage_workspace
    from skillgate_ai.ingest import Skill
    from skillgate_ai.sandbox import open_sandbox
    from skillgate_ai.suite import TaskSpec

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
