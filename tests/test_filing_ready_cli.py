"""CLI tests for afinar filing-ready."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from conftest import plain_text
from test_filing_gate import _pack, _ready_rows, _run, _task, _write
from typer.testing import CliRunner

from afinar.allow_root import set_cli_allow_root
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


def _deep_pack(ws: Path) -> Path:
    pack = ws / "round" / "packs" / "deep"
    pack.mkdir(parents=True)
    (pack / "evals" / "history").mkdir(parents=True)
    (pack / "SKILL.md").write_text(
        "---\nname: deep\ndescription: Writes greeting files.\n---\n# deep\n",
        encoding="utf-8",
    )
    (pack / "evals" / "cases.yaml").write_text(
        yaml.dump(
            {
                "schema": 1,
                "skill": "deep",
                "cases": [
                    {"id": "greet-one", "status": "pinned", "prompt": "p", "tags": ["trap"]},
                ],
            }
        ),
        encoding="utf-8",
    )
    return pack


def test_filing_ready_cli_allow_root_option(tmp_path: Path, monkeypatch) -> None:
    set_cli_allow_root(None)
    monkeypatch.delenv("SKILL" + "GATE_ROOT", raising=False)
    monkeypatch.delenv("AFINAR_ROOT", raising=False)
    ws = tmp_path / "ws"
    (ws / "skills").mkdir(parents=True)
    monkeypatch.chdir(ws)
    deep = _deep_pack(ws)
    row = _run(
        "beforefail01",
        [_task("greet-one", passed=False)],
        ts="2026-12-15T10:00:00+00:00",
        passed=False,
    )
    _write(deep, [row], name="20261215.jsonl")
    result = runner.invoke(
        app,
        ["filing-ready", str(deep), "--before-run", "beforefail01", "--json"],
    )
    assert result.exit_code == 2
    assert "--allow-root" in plain_text(result.stdout + result.stderr)
    result2 = runner.invoke(
        app,
        [
            "filing-ready",
            str(deep),
            "--before-run",
            "beforefail01",
            "--allow-root",
            str(ws / "round"),
            "--json",
        ],
    )
    assert result2.exit_code in {0, 1}
    json.loads(result2.stdout)
    assert "Unknown --before-run" not in result2.stdout


def test_filing_ready_help_lists_allow_root() -> None:
    result = runner.invoke(app, ["filing-ready", "--help"])
    assert "--allow-root" in plain_text(result.stdout + result.stderr)
