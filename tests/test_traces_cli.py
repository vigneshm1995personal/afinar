"""afinar traces CLI (§4.8)."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import plain_text
from typer.testing import CliRunner

from afinar.cli import app
from tests.test_otlp_export import _pack, _row, _stored_span, _task, _write_history

ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()


def _history_pack(tmp_path: Path) -> Path:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [
            _row(
                "run-cli",
                [_task("extract-hello", passed=False, spans=[_stored_span()])],
            )
        ],
    )
    return pack


def test_traces_export_stdout(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    result = runner.invoke(app, ["traces", "export", str(pack)])
    assert result.exit_code == 0, result.output
    lines = [ln for ln in plain_text(result.stdout).splitlines() if ln.strip()]
    assert lines
    first = json.loads(lines[0])
    assert first.get("traceId")


def test_traces_export_to_file(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    out = tmp_path / "spans.jsonl"
    result = runner.invoke(app, ["traces", "export", str(pack), "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert out.is_file()
    assert out.read_text(encoding="utf-8").strip()


def test_traces_export_json_summary(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    out = tmp_path / "spans.jsonl"
    result = runner.invoke(app, ["traces", "export", str(pack), "--out", str(out), "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["spans"] >= 1


def test_traces_export_no_history_exit_1(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    result = runner.invoke(app, ["traces", "export", str(pack)])
    assert result.exit_code == 1
    assert "No check runs" in plain_text(result.stdout + result.stderr)


def test_traces_import_dry_run(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    out = tmp_path / "spans.jsonl"
    runner.invoke(app, ["traces", "export", str(pack), "--out", str(out)])
    before = (pack / "evals" / "cases.yaml").read_text(encoding="utf-8")
    result = runner.invoke(
        app,
        ["traces", "import", str(pack), str(out), "--dry-run"],
    )
    assert result.exit_code == 0, result.output
    assert "Would import" in plain_text(result.stdout) or "row" in plain_text(result.stdout)
    assert (pack / "evals" / "cases.yaml").read_text(encoding="utf-8") == before


def test_traces_export_bad_format_exit_2(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    result = runner.invoke(
        app,
        ["traces", "export", str(pack), "--format", "yaml"],
    )
    assert result.exit_code == 2
