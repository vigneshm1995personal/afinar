from __future__ import annotations

from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from skillgate_ai.baseline import BaselineArm, BaselineComparison, CaseBaselineRow
from skillgate_ai.cli.cmd_delta import _finish_baseline
from skillgate_ai.cli.cmd_try import _draft_cases_from_skill
from skillgate_ai.cli.tree import app

runner = CliRunner()


def test_finish_baseline_json_exits_with_code(tmp_path: Path) -> None:
    comp = BaselineComparison(
        pack=tmp_path,
        arms=[
            BaselineArm("none", "no skill", None, "none"),
            BaselineArm("skill", "skill", None, "with"),
        ],
        rows=[CaseBaselineRow("case", {"none": False, "skill": True})],
        exit_code=0,
        regression=False,
        activation_pct=100.0,
        message=None,
    )
    with pytest.raises(typer.Exit) as caught:
        _finish_baseline(comp, machine=True, summary="json")
    assert caught.value.exit_code == 0

    comp_fail = comp.__class__(
        pack=tmp_path,
        arms=comp.arms,
        rows=comp.rows,
        exit_code=1,
        regression=True,
        activation_pct=0.0,
        message="regressed",
    )
    with pytest.raises(typer.Exit) as caught:
        _finish_baseline(comp_fail, machine=False, summary="cli")
    assert caught.value.exit_code == 1


def test_delta_rejects_non_pack(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    only_skill = tmp_path / "only"
    only_skill.mkdir()
    (only_skill / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")
    result = runner.invoke(
        app,
        ["delta", str(only_skill), str(tmp_path / "missing-pack")],
    )
    assert result.exit_code == 2
    assert "Not a skill pack" in result.stdout or "Not a skill pack" in result.stderr


def test_draft_cases_from_skill_md(tmp_path: Path) -> None:
    skill = tmp_path / "my-skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("# Demo\n- Respect credit limits\n", encoding="utf-8")
    cases = _draft_cases_from_skill(skill)
    assert len(cases) == 3
    assert cases[0]["id"] == "try-trigger"
    assert "Respect credit limits" in cases[0]["prompt"]


def test_try_requires_skill_md(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    result = runner.invoke(app, ["try", str(empty)])
    assert result.exit_code == 2
    assert "SKILL.md" in result.stdout or "SKILL.md" in result.stderr


def test_try_cmd_loose_skill_dry_run(tmp_path: Path, monkeypatch) -> None:
    from skillgate_ai.cli import cmd_try

    monkeypatch.setattr(cmd_try, "project_root", lambda: tmp_path)
    monkeypatch.setattr(cmd_try, "resolve_user_path", lambda path, _root: path.resolve())
    monkeypatch.setattr(cmd_try, "is_skill_pack", lambda _path: False)
    skill = tmp_path / "loose-skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("# Title\n- First rule\n", encoding="utf-8")
    with pytest.raises(typer.Exit) as caught:
        cmd_try.try_cmd(
            skill,
            harness=None,
            sandbox="local",
            json_out=False,
            model=None,
            timeout=None,
            no_judge=False,
            key_env=None,
            write_cases=False,
        )
    assert caught.value.exit_code == 0


def test_try_cmd_write_cases(tmp_path: Path, monkeypatch) -> None:
    from skillgate_ai.cli import cmd_try

    monkeypatch.setattr(cmd_try, "project_root", lambda: tmp_path)
    monkeypatch.setattr(cmd_try, "resolve_user_path", lambda path, _root: path.resolve())
    monkeypatch.setattr(
        cmd_try,
        "run_baseline_comparison",
        lambda *_a, **_k: BaselineComparison(
            pack=tmp_path,
            arms=[BaselineArm("none", "no skill", None, "none")],
            rows=[],
            exit_code=0,
            regression=False,
            activation_pct=0.0,
        ),
    )
    skill = tmp_path / "loose-skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("# Title\n", encoding="utf-8")
    with pytest.raises(typer.Exit) as caught:
        cmd_try.try_cmd(
            skill,
            harness=None,
            sandbox="local",
            json_out=False,
            model=None,
            timeout=None,
            no_judge=False,
            key_env=None,
            write_cases=True,
        )
    assert caught.value.exit_code == 0
    assert (skill / "evals" / "cases.yaml").is_file()


def test_delta_rejects_baseline_without_skill_md(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    pack = root / "skills" / "pdf"
    baseline = tmp_path / "no-skill-md"
    baseline.mkdir()
    result = runner.invoke(app, ["delta", str(baseline), str(pack)])
    assert result.exit_code == 2
    assert "No SKILL.md" in result.stdout or "No SKILL.md" in result.stderr
