"""Read-only guarantee for filing-ready (evaluator + CLI)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from test_filing_gate import _pack, _ready_rows, _write
from typer.testing import CliRunner

from afinar.cli import app
from afinar.filing_gate import evaluate_filing_readiness

runner = CliRunner()


def _digests(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted((root / "evals").rglob("*")):
        if path.is_file():
            out[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def test_filing_is_read_only(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    _write(root, _ready_rows())
    before = _digests(root)
    evaluate_filing_readiness(root)
    assert _digests(root) == before


def test_filing_cli_is_read_only(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    _write(root, _ready_rows())
    before = _digests(root)
    result = runner.invoke(app, ["filing-ready", str(root)])
    assert result.exit_code in (0, 1)
    assert _digests(root) == before
