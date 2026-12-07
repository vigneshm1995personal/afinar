from __future__ import annotations

from pathlib import Path

import pytest
from optimize_build_util import build_cfg
from typer.testing import CliRunner

from skillgate_ai.cli.base import app

EXPANDED = Path(__file__).resolve().parent / "fixtures" / "optimize" / "expanded" / "payroll-prep"


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_optimize_dry_run_json(runner: CliRunner, tmp_path: Path) -> None:
    r = runner.invoke(
        app,
        [
            "optimize",
            str(EXPANDED),
            "--dry-run",
            "--json",
            "--out",
            str(tmp_path / "out"),
            "--agent-model",
            "claude-haiku-5-5",
        ],
    )
    assert r.exit_code == 0, r.output
    assert "picked_model" in r.stdout


@pytest.mark.parametrize(
    "extra",
    [
        ["--goal", "performance"],
        ["--held-out-judge", "clef"],
        ["--refix-per-rung"],
        ["--candidate", "x"],
    ],
)
def test_removed_flags_rejected(runner: CliRunner, tmp_path: Path, extra: list[str]) -> None:
    r = runner.invoke(
        app,
        ["optimize", str(EXPANDED), "--out", str(tmp_path / "o"), *extra, "--agent-model", "x"],
    )
    assert r.exit_code == 2


def test_model_ladder_flag_reaches_config(tmp_path: Path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "ml"),
            "model_ladder": "claude:claude-haiku-5-5",
        },
    )
    assert cfg.model_list and cfg.model_list[0].label == "claude:claude-haiku-5-5"
    assert cfg.model_list_source == "flag"


def test_second_judge_flag_reaches_config(tmp_path: Path) -> None:
    from skillgate_ai.optimize.clef_grade import SecondJudgeSpec

    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "sj"),
            "second_judge": "clef-flash",
        },
    )
    assert cfg.second_judge == SecondJudgeSpec("clef", "clef-flash")


def test_second_judge_none_rejected(tmp_path: Path) -> None:
    import pytest

    from skillgate_ai.errors import SkillGateError
    from skillgate_ai.optimize.clef_grade import parse_second_judge

    with pytest.raises(SkillGateError) as exc:
        parse_second_judge("none")
    assert exc.value.exit_code == 2


def test_dry_run_plan_includes_second_judge(tmp_path: Path) -> None:
    from skillgate_ai.optimize.run import run_optimize

    out = run_optimize(
        build_cfg(
            EXPANDED,
            {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "plan")},
        ),
    )
    assert out.plan is not None
    assert out.plan["second_judge"] == "openrouter:cloudflare/clef"


def test_runs_flag_deprecated_warns_and_sets_final_runs(runner: CliRunner, tmp_path: Path) -> None:
    r = runner.invoke(
        app,
        [
            "optimize",
            str(EXPANDED),
            "--dry-run",
            "--json",
            "--runs",
            "2",
            "--out",
            str(tmp_path / "o"),
            "--agent-model",
            "claude-haiku-5-5",
        ],
    )
    assert r.exit_code == 0, r.output
    combined = (r.stdout or "") + (r.stderr or "") + (r.output or "")
    assert "--runs is deprecated" in combined
    assert '"final_runs": 2' in r.stdout


def test_final_runs_flag(runner: CliRunner, tmp_path: Path) -> None:
    r = runner.invoke(
        app,
        [
            "optimize",
            str(EXPANDED),
            "--dry-run",
            "--json",
            "--final-runs",
            "3",
            "--out",
            str(tmp_path / "f3"),
            "--agent-model",
            "claude-haiku-5-5",
        ],
    )
    assert r.exit_code == 0
    assert '"final_runs": 3' in r.stdout
    bad = runner.invoke(
        app,
        [
            "optimize",
            str(EXPANDED),
            "--dry-run",
            "--final-runs",
            "0",
            "--out",
            str(tmp_path / "f0"),
            "--agent-model",
            "x",
        ],
    )
    assert bad.exit_code == 2
    assert "--final-runs must be between 1 and 10." in bad.stdout + bad.stderr


def test_final_runs_wins_over_runs(runner: CliRunner, tmp_path: Path) -> None:
    r = runner.invoke(
        app,
        [
            "optimize",
            str(EXPANDED),
            "--dry-run",
            "--json",
            "--runs",
            "2",
            "--final-runs",
            "1",
            "--out",
            str(tmp_path / "win"),
            "--agent-model",
            "claude-haiku-5-5",
        ],
    )
    assert r.exit_code == 0
    combined = (r.stdout or "") + (r.stderr or "") + (r.output or "")
    assert "--runs is deprecated" in combined
    assert '"final_runs": 1' in r.stdout


def test_parallel_flag_bounds(runner: CliRunner, tmp_path: Path) -> None:
    bad = runner.invoke(
        app,
        [
            "optimize",
            str(EXPANDED),
            "--dry-run",
            "--parallel",
            "5",
            "--out",
            str(tmp_path / "p5"),
            "--agent-model",
            "x",
        ],
    )
    assert bad.exit_code == 2
    assert "--parallel must be between 1 and 4." in bad.stdout + bad.stderr
    ok = runner.invoke(
        app,
        [
            "optimize",
            str(EXPANDED),
            "--dry-run",
            "--json",
            "--parallel",
            "2",
            "--harness",
            "claude",
            "--out",
            str(tmp_path / "p2"),
            "--agent-model",
            "claude-haiku-5-5",
        ],
    )
    assert ok.exit_code == 0
    assert '"parallel": 2' in ok.stdout


def test_runs_hidden_from_help(runner: CliRunner) -> None:
    import re

    r = runner.invoke(app, ["optimize", "--help"])
    assert r.exit_code == 0
    plain = re.sub(r"\x1b\[[0-9;]*m", "", r.stdout or "")
    assert "--runs " not in plain
    assert "--final-runs" in plain
    assert "--parallel" in plain
    assert "--no-isolate-mcp" in plain
