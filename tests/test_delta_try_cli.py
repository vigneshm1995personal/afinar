from __future__ import annotations

import json
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

import afinar.cli.base as base
from afinar.baseline import BaselineArm, BaselineComparison, CaseBaselineRow
from afinar.case_pack import load_case_pack
from afinar.case_pack.suites import suite_from_pack
from afinar.cli import cmd_try
from afinar.cli.cmd_delta import _finish_baseline
from afinar.cli.cmd_try import PREVIEW_LABEL, _draft_cases_from_skill
from afinar.cli.tree import app

runner = CliRunner()

_SKILL_MD = "---\nname: demo\ndescription: d\n---\n# Demo\n- First rule\n"


def _demo_skill(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(cmd_try, "project_root", lambda: tmp_path)
    skill = tmp_path / "demo"
    skill.mkdir()
    (skill / "SKILL.md").write_text(_SKILL_MD, encoding="utf-8")
    return skill


def _fake_comparison(
    skill: Path,
    *,
    exit_code: int = 0,
    regression: bool = False,
    activation_pct: float = 100.0,
    message: str | None = None,
) -> BaselineComparison:
    return BaselineComparison(
        pack=skill,
        arms=[
            BaselineArm("none", "no skill", None, "none"),
            BaselineArm("skill", "skill", skill, "with"),
        ],
        rows=[CaseBaselineRow("try-trigger", {"none": False, "skill": True})],
        exit_code=exit_code,
        regression=regression,
        activation_pct=activation_pct,
        message=message,
    )


def _patch_baseline(monkeypatch, skill: Path, comp: BaselineComparison, recorder: list) -> None:
    def fake(*_a, **k):
        recorder.append(k)
        return comp

    monkeypatch.setattr(cmd_try, "run_baseline_comparison", fake)


def test_delta_json_stdout_parseable_when_message_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack = tmp_path / "pack"
    baseline = tmp_path / "baseline"
    pack.mkdir()
    baseline.mkdir()
    for d in (pack, baseline):
        (d / "SKILL.md").write_text("---\nname: x\ndescription: d\n---\n# x\n", encoding="utf-8")
    (pack / "evals").mkdir()
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\nskill: x\ncases:\n  - id: c1\n    prompt: hi\n    status: pinned\n",
        encoding="utf-8",
    )
    msg = "0% activation: the skill never changed outcomes versus no skill."
    comp = _fake_comparison(
        pack,
        exit_code=1,
        activation_pct=0.0,
        message=msg,
    )
    monkeypatch.setattr(
        "afinar.cli.cmd_delta.run_baseline_comparison",
        lambda *a, **k: comp,
    )
    result = runner.invoke(app, ["delta", str(baseline), str(pack), "--json"])
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["message"] == msg
    assert msg in result.stderr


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
    from afinar.cli import cmd_try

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
            pin=False,
            expect=None,
            no_run=True,
        )
    assert caught.value.exit_code == 0


def test_try_cmd_write_cases(tmp_path: Path, monkeypatch) -> None:
    from afinar.cli import cmd_try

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
            pin=None,
            expect=None,
            no_run=False,
        )
    assert caught.value.exit_code == 0
    assert (skill / "evals" / "cases.yaml").is_file()


def test_try_preview_passes_draft_checks_without_output_path(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    calls: list[dict] = []
    _patch_baseline(monkeypatch, skill, _fake_comparison(skill), calls)
    result = runner.invoke(app, ["try", str(skill), "--no-pin"])
    assert result.exit_code == 0
    assert PREVIEW_LABEL in result.stdout
    assert len(calls) == 1
    checks = calls[0]["checks"]
    assert [c["id"] for c in checks] == ["try-trigger", "try-edge", "try-no-trigger"]
    assert all("output_path" not in c for c in checks)
    no_trig = next(c for c in checks if c["id"] == "try-no-trigger")
    assert no_trig["contains"] == ["print"]
    assert not (skill / "evals" / "cases.yaml").exists()
    assert not (skill / "evals" / "golden").exists()


def test_try_preview_exit_0_when_comparison_red(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    comp = _fake_comparison(
        skill,
        exit_code=1,
        regression=True,
        activation_pct=0.0,
        message="Regression: x",
    )
    _patch_baseline(monkeypatch, skill, comp, [])
    result = runner.invoke(app, ["try", str(skill), "--no-pin"])
    assert result.exit_code == 0
    assert result.stdout.count("Preview note: Regression: x") == 1


def test_try_preview_exit_2_on_real_error_skips_pin(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    comp = _fake_comparison(skill, exit_code=2, message="No harness")
    _patch_baseline(monkeypatch, skill, comp, [])
    result = runner.invoke(app, ["try", str(skill), "--pin"])
    assert result.exit_code == 2
    assert "No harness" in result.stdout
    assert not (skill / "evals" / "cases.yaml").exists()


def test_try_non_tty_without_flag_does_not_pin(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    _patch_baseline(monkeypatch, skill, _fake_comparison(skill), [])
    monkeypatch.setattr(base, "_stdin_is_tty", lambda: False)
    result = runner.invoke(app, ["try", str(skill)])
    assert result.exit_code == 0
    assert "--pin" in result.stdout
    assert not (skill / "evals" / "cases.yaml").exists()


def test_try_pin_writes_pinned_cases_with_expect(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    _patch_baseline(monkeypatch, skill, _fake_comparison(skill), [])
    result = runner.invoke(
        app,
        ["try", str(skill), "--pin", "--expect", "try-trigger=hello"],
    )
    assert result.exit_code == 0
    pack = load_case_pack(skill)
    by_id = {c.id: c for c in pack.cases}
    assert all(c.status == "pinned" for c in pack.cases)
    assert by_id["try-trigger"].contains == ["hello"]
    assert by_id["try-trigger"].golden is not None
    assert by_id["try-edge"].golden is None
    assert by_id["try-edge"].contains == []
    assert by_id["try-no-trigger"].should_trigger is False


def test_try_pinned_drafts_build_a_suite(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    _patch_baseline(monkeypatch, skill, _fake_comparison(skill), [])
    runner.invoke(
        app,
        ["try", str(skill), "--pin", "--expect", "try-trigger=hello"],
    )
    suite = suite_from_pack(load_case_pack(skill), str(skill))
    assert len(suite.tasks) == 3


def test_try_write_cases_is_pin(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    _patch_baseline(monkeypatch, skill, _fake_comparison(skill), [])
    result = runner.invoke(app, ["try", str(skill), "--write-cases"])
    assert result.exit_code == 0
    pack = load_case_pack(skill)
    assert all(c.status == "pinned" for c in pack.cases)


def test_try_write_cases_with_no_pin_exits_2(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    result = runner.invoke(app, ["try", str(skill), "--write-cases", "--no-pin"])
    assert result.exit_code == 2


def test_try_expect_without_equals_exits_2(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    called: list[object] = []

    def fake(*_a, **_k):
        called.append(1)
        return _fake_comparison(skill)

    monkeypatch.setattr(cmd_try, "run_baseline_comparison", fake)
    result = runner.invoke(app, ["try", str(skill), "--expect", "hello"])
    assert result.exit_code == 2
    assert not called


def test_try_expect_unknown_id_exits_2(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    result = runner.invoke(app, ["try", str(skill), "--expect", "nope=x"])
    assert result.exit_code == 2


def test_try_expect_on_no_trigger_draft_exits_2(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    result = runner.invoke(app, ["try", str(skill), "--expect", "try-no-trigger=x"])
    assert result.exit_code == 2


def test_try_interactive_confirm_pins(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    _patch_baseline(monkeypatch, skill, _fake_comparison(skill), [])
    monkeypatch.setattr(base, "_stdin_is_tty", lambda: True)
    result = runner.invoke(app, ["try", str(skill)], input="y\nhello\n\n")
    assert result.exit_code == 0
    pack = load_case_pack(skill)
    by_id = {c.id: c for c in pack.cases}
    assert all(c.status == "pinned" for c in pack.cases)
    assert by_id["try-trigger"].contains == ["hello"]
    assert by_id["try-edge"].golden is None


def test_try_interactive_decline_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    _patch_baseline(monkeypatch, skill, _fake_comparison(skill), [])
    monkeypatch.setattr(base, "_stdin_is_tty", lambda: True)
    result = runner.invoke(app, ["try", str(skill)], input="n\n")
    assert result.exit_code == 0
    assert not (skill / "evals" / "cases.yaml").exists()


def test_try_json_is_preview_and_never_prompts(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    comp = _fake_comparison(skill, exit_code=1, regression=True, message="regressed")
    _patch_baseline(monkeypatch, skill, comp, [])
    monkeypatch.setattr(base, "_stdin_is_tty", lambda: True)
    result = runner.invoke(app, ["try", str(skill), "--json"], input="")
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["preview"] is True
    assert data["gate"] is None
    assert data["counts_for_filing"] is False
    assert data["pinned"] == []
    assert data["comparison"]["exit_code"] == 1
    assert "Pin these drafts" not in result.stdout


def test_try_no_run_skips_preview(tmp_path: Path, monkeypatch) -> None:
    skill = _demo_skill(tmp_path, monkeypatch)
    called: list[object] = []

    def fake(*_a, **_k):
        called.append(1)
        return _fake_comparison(skill)

    monkeypatch.setattr(cmd_try, "run_baseline_comparison", fake)
    result = runner.invoke(app, ["try", str(skill), "--no-run", "--no-pin"])
    assert result.exit_code == 0
    assert not called
    assert "try-trigger" in result.stdout


def test_delta_rejects_baseline_without_skill_md(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    pack = root / "skills" / "pdf"
    baseline = tmp_path / "no-skill-md"
    baseline.mkdir()
    result = runner.invoke(app, ["delta", str(baseline), str(pack)])
    assert result.exit_code == 2
    assert "No SKILL.md" in result.stdout or "No SKILL.md" in result.stderr
