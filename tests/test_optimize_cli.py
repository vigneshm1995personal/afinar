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
