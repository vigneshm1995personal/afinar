from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from conftest import plain_text
from typer.testing import CliRunner

from afinar.baseline import BaselineArm, BaselineComparison, CaseBaselineRow
from afinar.cli.tree import app
from afinar.errors import AGENT_TIMEOUT_MESSAGE
from afinar.gate import CheckResult
from tests.no_skill_test_helpers import (
    check_result,
    default_control_result,
    make_pack,
    patch_skill_and_control,
    task,
)

runner = CliRunner()


def test_check_default_includes_no_skill_baseline_without_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result()
    control = default_control_result()
    calls = patch_skill_and_control(monkeypatch, skill=skill, control=control)
    result = runner.invoke(app, ["check", str(pack), "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    block = payload.get("no_skill_baseline")
    assert block is not None
    assert block["status"] == "ok"
    assert block["comparison_only"] is True
    assert len(calls["control"]) == 1


def test_check_human_output_prints_comparison_table(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    patch_skill_and_control(
        monkeypatch,
        skill=check_result(),
        control=default_control_result(),
    )
    result = runner.invoke(app, ["check", str(pack)])
    out = plain_text(result.stdout + result.stderr)
    assert "No-skill baseline (comparison only" in out
    assert "no skill" in out
    assert "delta" in out
    assert "cost (agent+judge)" in out


def test_check_github_summary_appends_no_skill_table(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    summary_file = tmp_path / "gh-summary.md"
    patch_skill_and_control(
        monkeypatch,
        skill=check_result(),
        control=default_control_result(),
    )
    result = runner.invoke(
        app,
        ["check", str(pack), "--summary", "github"],
        env={"GITHUB_STEP_SUMMARY": str(summary_file)},
    )
    assert result.exit_code == 0
    text = summary_file.read_text(encoding="utf-8")
    assert "No-skill baseline (comparison only" in text


def test_run_pack_includes_default_baseline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    patch_skill_and_control(
        monkeypatch,
        skill=check_result(),
        control=default_control_result(),
    )
    result = runner.invoke(app, ["run", str(pack), "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload.get("no_skill_baseline", {}).get("status") == "ok"


@pytest.mark.parametrize("exit_code", [0, 1])
def test_check_skill_below_no_skill_warns_and_keeps_gate_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exit_code: int,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result(
        tasks=[task("c1", passed=True), task("c2", passed=False)],
        passed=exit_code == 0,
        exit_code=exit_code,
    )
    control = default_control_result(
        tasks=[task("c1", passed=True), task("c2", passed=True)],
        passed=True,
    )
    patch_skill_and_control(monkeypatch, skill=skill, control=control)
    result = runner.invoke(app, ["check", str(pack), "--json"])
    assert result.exit_code == exit_code
    payload = json.loads(result.stdout)
    warning = payload["no_skill_baseline"]["warning"]
    assert warning.startswith("WARNING: skill scored below no-skill baseline by 50.0 pts")
    assert warning in plain_text(result.stderr)


def test_skill_below_no_skill_human_output_warns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result(
        tasks=[task("c1", passed=False), task("c2", passed=False)],
        passed=False,
        exit_code=1,
    )
    control = default_control_result(
        tasks=[task("c1", passed=True), task("c2", passed=True)],
    )
    patch_skill_and_control(monkeypatch, skill=skill, control=control)
    result = runner.invoke(app, ["check", str(pack)])
    out = plain_text(result.stdout + result.stderr)
    assert "WARNING: skill scored below no-skill baseline" in out
    assert result.exit_code == 1


def test_control_error_does_not_change_gate_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    control_err = CheckResult(
        report=None,
        exit_code=2,
        error={"message": "boom", "hint": None},
        run_id="c",
    )
    patch_skill_and_control(
        monkeypatch,
        skill=check_result(passed=True, exit_code=0),
        control=control_err,
    )
    green = runner.invoke(app, ["check", str(pack)])
    assert green.exit_code == 0
    assert "No-skill baseline unavailable" in plain_text(green.stdout)

    patch_skill_and_control(
        monkeypatch,
        skill=check_result(passed=False, exit_code=1),
        control=control_err,
    )
    red = runner.invoke(app, ["check", str(pack)])
    assert red.exit_code == 1


def test_skill_arm_error_exit_code_and_no_control(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result(
        error={"message": "skill broke", "hint": "fix it"},
        exit_code=2,
    )
    calls = patch_skill_and_control(
        monkeypatch,
        skill=skill,
        control=default_control_result(),
    )
    result = runner.invoke(app, ["check", str(pack), "--json"])
    assert result.exit_code == 2
    assert "skill broke" in result.stdout
    assert not calls["control"]
    payload = json.loads(result.stdout)
    block = payload["no_skill_baseline"]
    assert block["status"] == "skipped"
    assert block["reason"] == "skill_arm_error"


def test_skill_arm_timeout_exit_2_no_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result(
        error={"message": AGENT_TIMEOUT_MESSAGE, "hint": None},
        exit_code=2,
    )
    calls = patch_skill_and_control(
        monkeypatch,
        skill=skill,
        control=default_control_result(),
    )
    result = runner.invoke(app, ["check", str(pack)])
    assert result.exit_code == 2
    assert AGENT_TIMEOUT_MESSAGE in plain_text(result.stdout)
    assert "Traceback" not in result.stdout + result.stderr
    assert not calls["control"]


def test_skill_arm_timeoutexpired_raised_maps_to_exit_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)

    def boom(_pack, **_kw):
        raise subprocess.TimeoutExpired(cmd="x", timeout=1)

    calls = patch_skill_and_control(
        monkeypatch,
        skill=check_result(),
        control=default_control_result(),
        on_skill=boom,
    )
    result = runner.invoke(app, ["check", str(pack)])
    assert result.exit_code == 2
    assert not calls["control"]


def test_refresh_baseline_forces_rerun_and_overwrites(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    patch_skill_and_control(
        monkeypatch,
        skill=check_result(),
        control=default_control_result(run_id="ctrl-1"),
    )
    runner.invoke(app, ["check", str(pack), "--json"])
    calls = patch_skill_and_control(
        monkeypatch,
        skill=check_result(run_id="skill-2"),
        control=default_control_result(run_id="ctrl-2"),
    )
    result = runner.invoke(app, ["check", str(pack), "--refresh-baseline", "--json"])
    assert result.exit_code == 0
    block = json.loads(result.stdout)["no_skill_baseline"]
    assert block["cache"]["refreshed"] is True
    assert block["cache"]["cached"] is False
    assert len(calls["control"]) == 1
    assert block["cache"]["source_run_id"] == "ctrl-2"


def test_no_baseline_skips_control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pack = make_pack(tmp_path)
    calls = patch_skill_and_control(
        monkeypatch,
        skill=check_result(),
        control=default_control_result(),
    )
    result = runner.invoke(app, ["check", str(pack), "--no-baseline", "--json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["no_skill_baseline"] is None
    assert not calls["control"]


def test_no_baseline_and_refresh_conflict_exit_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    calls = patch_skill_and_control(
        monkeypatch,
        skill=check_result(),
        control=default_control_result(),
    )
    result = runner.invoke(
        app,
        ["check", str(pack), "--no-baseline", "--refresh-baseline", "--json"],
    )
    assert result.exit_code == 2
    assert "Pick one" in plain_text(result.stdout + result.stderr)
    assert not calls["skill"] and not calls["control"]


def test_no_baseline_with_legacy_baseline_conflict_exit_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    result = runner.invoke(app, ["check", str(pack), "--no-baseline", "--baseline", "--json"])
    assert result.exit_code == 2


@pytest.mark.parametrize(
    "extra_args",
    [["--case", "c1"], ["--expect-fail"]],
)
def test_case_tryout_and_expect_fail_skip_default_baseline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra_args: list[str],
) -> None:
    pack = make_pack(tmp_path)
    calls = patch_skill_and_control(
        monkeypatch,
        skill=check_result(),
        control=default_control_result(),
    )
    args = ["check", str(pack), *extra_args, "--json"]
    result = runner.invoke(app, args)
    assert json.loads(result.stdout).get("no_skill_baseline") is None
    assert not calls["control"]


def test_legacy_baseline_flag_unchanged_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    default_hits: list[int] = []

    def track_default(*_a, **_k):
        default_hits.append(1)
        raise AssertionError("run_default_baseline must not run")

    comp = BaselineComparison(
        pack=pack,
        arms=[BaselineArm("none", "no skill", None, "none")],
        rows=[CaseBaselineRow("c1", {"none": False, "skill": True})],
        exit_code=0,
        regression=False,
        activation_pct=100.0,
    )

    monkeypatch.setattr("afinar.no_skill_baseline.run_default_baseline", track_default)
    monkeypatch.setattr("afinar.baseline.run_baseline_comparison", lambda *_a, **_k: comp)
    result = runner.invoke(app, ["check", str(pack), "--baseline"])
    assert result.exit_code == 0
    assert not default_hits
