"""afinar traces CLI (§4.8)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest
from conftest import plain_text
from test_delta_allow_root import _deep_pack, _outside_roots_ws
from test_otlp_export import _pack, _row, _stored_span, _task, _write_history
from test_otlp_push import FakeHttpx, FakeResponse
from typer.testing import CliRunner

from afinar.case_pack import load_case_pack
from afinar.cli import app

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
    stdout = plain_text(result.stdout)
    assert "Would import 1 check(s) from otlp." in stdout
    assert (pack / "evals" / "cases.yaml").read_text(encoding="utf-8") == before


def test_traces_import_dry_run_json_reports_planned_count(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    out = tmp_path / "spans.jsonl"
    runner.invoke(app, ["traces", "export", str(pack), "--out", str(out)])
    before = (pack / "evals" / "cases.yaml").read_text(encoding="utf-8")
    result = runner.invoke(
        app,
        ["traces", "import", str(pack), str(out), "--dry-run", "--json"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert payload["planned"] == 1
    assert payload["imported"] == 0
    assert len(payload["rows"]) == 1
    assert payload["rows"][0]["action"] == "add"
    assert (pack / "evals" / "cases.yaml").read_text(encoding="utf-8") == before


def test_traces_import_dry_run_skip_conflict_reports_zero_planned(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    out = tmp_path / "spans.jsonl"
    runner.invoke(app, ["traces", "export", str(pack), "--out", str(out)])
    first = runner.invoke(app, ["traces", "import", str(pack), str(out)])
    assert first.exit_code == 0, first.output
    result = runner.invoke(
        app,
        ["traces", "import", str(pack), str(out), "--dry-run", "--on-conflict", "skip"],
    )
    assert result.exit_code == 0, result.output
    assert "Would import 0 check(s) from otlp." in plain_text(result.stdout)


def test_traces_export_bad_format_exit_2(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    result = runner.invoke(
        app,
        ["traces", "export", str(pack), "--format", "yaml"],
    )
    assert result.exit_code == 2


def test_traces_export_refuses_out_inside_pack(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    inside = pack / "evals" / "exported.jsonl"
    result = runner.invoke(app, ["traces", "export", str(pack), "--out", str(inside)])
    assert result.exit_code == 2
    assert "outside the skill pack" in plain_text(result.stdout + result.stderr)


def test_traces_export_json_requires_destination(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    result = runner.invoke(app, ["traces", "export", str(pack), "--json"])
    assert result.exit_code == 2
    assert "--json needs" in plain_text(result.stdout + result.stderr)


def test_traces_export_allow_root_deep_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _outside_roots_ws(tmp_path, monkeypatch)
    pack = _deep_pack(ws)
    _write_history(
        pack,
        [
            _row(
                "run-deep",
                [_task("greet-one", passed=False, spans=[_stored_span()])],
                skill="deep",
            )
        ],
    )
    out = tmp_path / "deep-out.jsonl"
    round_dir = str(ws / "round")
    result = runner.invoke(
        app,
        [
            "traces",
            "export",
            "round/packs/deep",
            "--allow-root",
            round_dir,
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    assert out.is_file()


def test_traces_export_otlp_push_hides_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack = _history_pack(tmp_path)
    secret = "Bearer super-secret-push-token"
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", f"Authorization={secret}")
    client = FakeHttpx([FakeResponse(200, {"partialSuccess": {}})])
    monkeypatch.setattr(httpx, "post", client.post)
    result = runner.invoke(
        app,
        [
            "traces",
            "export",
            str(pack),
            "--otlp-endpoint",
            "http://127.0.0.1:4318/v1/traces",
            "--json",
        ],
        env={**os.environ, "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization={secret}"},
    )
    assert result.exit_code == 0, result.output
    combined = plain_text(result.stdout + result.stderr)
    assert secret not in combined
    assert client.calls[0][2]["Authorization"] == secret


def test_traces_export_no_labels(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    out = tmp_path / "nolabels.jsonl"
    result = runner.invoke(
        app,
        ["traces", "export", str(pack), "--no-labels", "--out", str(out)],
    )
    assert result.exit_code == 0, result.output
    first = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
    assert "events" not in first


def test_traces_import_writes_cases(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    out = tmp_path / "spans.jsonl"
    runner.invoke(app, ["traces", "export", str(pack), "--out", str(out)])
    result = runner.invoke(app, ["traces", "import", str(pack), str(out)])
    assert result.exit_code == 0, result.output
    loaded = load_case_pack(pack)
    assert any(c.id.startswith("otlp-") or "extract" in c.id for c in loaded.cases)


def test_traces_import_conflict_fail(tmp_path: Path) -> None:
    pack = _history_pack(tmp_path)
    out = tmp_path / "spans.jsonl"
    runner.invoke(app, ["traces", "export", str(pack), "--out", str(out)])
    runner.invoke(app, ["traces", "import", str(pack), str(out)])
    before = (pack / "evals" / "cases.yaml").read_text(encoding="utf-8")
    result = runner.invoke(app, ["traces", "import", str(pack), str(out)])
    assert result.exit_code == 1
    assert (pack / "evals" / "cases.yaml").read_text(encoding="utf-8") == before


def test_traces_import_no_failed_traces_exit_0(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [_row("run-pass", [_task("c1", passed=True, spans=[_stored_span()])])],
    )
    out = tmp_path / "pass.jsonl"
    runner.invoke(app, ["traces", "export", str(pack), "--out", str(out)])
    result = runner.invoke(app, ["traces", "import", str(pack), str(out)])
    assert result.exit_code == 0, result.output
    assert "No failed traces" in plain_text(result.stdout + result.stderr)


def test_traces_help_lists_commands() -> None:
    result = runner.invoke(app, ["traces", "--help"])
    assert result.exit_code == 0
    text = plain_text(result.stdout)
    assert "export" in text and "import" in text


def test_traces_import_help() -> None:
    result = runner.invoke(app, ["traces", "import", "--help"])
    assert result.exit_code == 0
    assert "--on-conflict" in plain_text(result.stdout)
