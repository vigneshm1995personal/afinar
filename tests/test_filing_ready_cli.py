"""CLI tests for afinar filing-ready."""

from __future__ import annotations

import json
from pathlib import Path

from test_filing_gate import _pack, _ready_rows, _write
from typer.testing import CliRunner

from afinar.cli import app

runner = CliRunner()

BRIEF_KEYS = {
    "ready",
    "reasons",
    "arms",
    "guard",
    "trap",
    "unassigned_runs",
    "human_verdicts_used",
}


def _ready_pack(tmp_path: Path) -> Path:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    _write(root, _ready_rows())
    return root


def test_cli_exit_codes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    ready = _ready_pack(tmp_path)
    result = runner.invoke(app, ["filing-ready", str(ready)])
    assert result.exit_code == 0

    not_ready = _pack(tmp_path / "ng", [{"id": "g"}, {"id": "t", "tags": ["trap"]}])
    _write(not_ready, _ready_rows())
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["filing-ready", str(not_ready)])
    assert result.exit_code == 1

    result = runner.invoke(app, ["filing-ready", str(tmp_path / "missing")])
    assert result.exit_code == 2

    result = runner.invoke(app, ["filing-ready", str(ready), "--min-runs", "0"])
    assert result.exit_code == 2

    result = runner.invoke(
        app,
        ["filing-ready", str(ready), "--before-run", "b1", "--after-run", "b1"],
    )
    assert result.exit_code == 2

    result = runner.invoke(app, ["filing-ready", str(ready), "--before-run", "abc"])
    assert result.exit_code == 2

    result = runner.invoke(app, ["filing-ready", str(ready), "--ref", "nope"])
    assert result.exit_code == 2

    result = runner.invoke(app, ["filing-ready", str(ready), "--json"])
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert set(data) >= BRIEF_KEYS
