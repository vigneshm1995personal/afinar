"""CLI tests for afinar verdict."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest.mock import ANY

from conftest import plain_text
from typer.testing import CliRunner

from afinar.cli import app
from afinar.history import append_eval, latest_human_verdicts

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[1]


def _skill(tmp_path: Path) -> Path:
    dest = tmp_path / "skills" / "pdf"
    shutil.copytree(ROOT / "skills" / "pdf", dest)
    hist = dest / "evals" / "history"
    if hist.is_dir():
        for path in hist.glob("*.jsonl"):
            path.unlink()
    return dest


def test_cli_verdict_set_unknown_run_exit_2(tmp_path: Path, monkeypatch) -> None:
    dest = _skill(tmp_path)
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["verdict", "set", str(dest), "--run", "nope", "--pass"])
    out = plain_text(result.stdout + result.stderr)
    assert result.exit_code == 2
    assert "No run named nope" in out
    assert latest_human_verdicts(dest) == {}


def test_cli_verdict_set_both_flags_exit_2(tmp_path: Path, monkeypatch) -> None:
    dest = _skill(tmp_path)
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    append_eval(dest, run_id="run-1", passed=False)
    both = runner.invoke(app, ["verdict", "set", str(dest), "--run", "run-1", "--pass", "--fail"])
    assert both.exit_code == 2
    neither = runner.invoke(app, ["verdict", "set", str(dest), "--run", "run-1"])
    assert neither.exit_code == 2
    assert latest_human_verdicts(dest) == {}


def test_cli_verdict_bad_arm_exit_2(tmp_path: Path, monkeypatch) -> None:
    dest = _skill(tmp_path)
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    append_eval(dest, run_id="run-1", passed=False)
    result = runner.invoke(
        app, ["verdict", "set", str(dest), "--run", "run-1", "--pass", "--arm", "during"]
    )
    assert result.exit_code == 2


def test_cli_verdict_set_list_clear_roundtrip(tmp_path: Path, monkeypatch) -> None:
    dest = _skill(tmp_path)
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    append_eval(dest, run_id="run-1", passed=False)
    set_res = runner.invoke(
        app,
        [
            "verdict",
            "set",
            str(dest),
            "--run",
            "run-1",
            "--pass",
            "--case",
            "c1",
            "--arm",
            "after",
            "--by",
            "vm",
            "--note",
            "ok",
        ],
    )
    out = plain_text(set_res.stdout + set_res.stderr)
    assert set_res.exit_code == 0
    assert "Judge result unchanged" in out
    listed = runner.invoke(app, ["verdict", "list", str(dest), "--json"])
    assert listed.exit_code == 0
    records = json.loads(listed.stdout)
    assert records == [
        {
            "run_id": "run-1",
            "case_id": "c1",
            "verdict": "pass",
            "arm": "after",
            "by": "vm",
            "at": ANY,
            "note": "ok",
            "judge_passed": False,
        }
    ]
    assert isinstance(records[0]["at"], str)
    clear_res = runner.invoke(
        app, ["verdict", "clear", str(dest), "--run", "run-1", "--case", "c1"]
    )
    assert clear_res.exit_code == 0
    after = json.loads(runner.invoke(app, ["verdict", "list", str(dest), "--json"]).stdout)
    assert after[0]["verdict"] is None
    from afinar.history import load_history

    rows = load_history(dest)
    assert len(rows) == 1
    assert rows[0]["passed"] is False
    assert "human_verdict" not in rows[0]


def test_cli_verdict_list_empty_and_unknown_run(tmp_path: Path, monkeypatch) -> None:
    dest = _skill(tmp_path)
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    append_eval(dest, run_id="run-1", passed=False)
    empty = runner.invoke(app, ["verdict", "list", str(dest)])
    assert empty.exit_code == 0
    assert "No human verdicts yet." in plain_text(empty.stdout)
    empty_json = runner.invoke(app, ["verdict", "list", str(dest), "--json"])
    assert json.loads(empty_json.stdout) == []
    bad = runner.invoke(app, ["verdict", "list", str(dest), "--run", "nope"])
    assert bad.exit_code == 2
