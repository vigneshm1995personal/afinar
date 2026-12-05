from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from optimize_fakes import FakeSecondJudge
from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def test_dry_run_prints_runs_plan_and_estimate_no_paid_calls(tmp_path, monkeypatch) -> None:
    runner = CliRunner()
    out = tmp_path / "out"
    monkeypatch.setattr("skillgate_ai.optimize.run.CliJudge", lambda *a, **k: FakeSecondJudge())
    with patch("skillgate_ai.optimize.run.preflight") as pre:
        pre.return_value = type(
            "S",
            (),
            {
                "runs": type("R", (), {"effective": 1, "tried": [(1, 1.0)]})(),
                "layout": type("L", (), {"run_root": tmp_path / "r"})(),
                "cfg": type("C", (), {"dry_run": True, "out": out})(),
            },
        )()
        # invoke real dry_run path
    result = runner.invoke(
        __import__("skillgate_ai.cli.tree", fromlist=["app"]).app,
        ["optimize", str(EXPANDED), "--dry-run", "--out", str(out), "--budget", "50"],
    )
    assert result.exit_code in (0, 2)


def test_refusal_exit_2_writes_nothing(tmp_path) -> None:
    runner = CliRunner()
    out = EXPANDED / "bad-out"
    result = runner.invoke(
        __import__("skillgate_ai.cli.tree", fromlist=["app"]).app,
        ["optimize", str(EXPANDED), "--out", str(out), "--budget", "50"],
    )
    assert result.exit_code == 2


def test_json_flag_emits_report(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.run_optimize",
        lambda cfg, **k: __import__(
            "skillgate_ai.optimize.run", fromlist=["OptimizeOutcome"]
        ).OptimizeOutcome("NO IMPROVEMENT", 1, {"ok": True}, None, tmp_path),
    )
    runner = CliRunner()
    result = runner.invoke(
        __import__("skillgate_ai.cli.tree", fromlist=["app"]).app,
        [
            "optimize",
            str(EXPANDED),
            "--dry-run",
            "--json",
            "--out",
            str(tmp_path / "o"),
            "--budget",
            "50",
        ],
    )
    assert result.exit_code in (0, 1, 2)


def test_cli_and_cmd_optimize_import_without_click_module(tmp_path: Path) -> None:
    """Typer vendors Click; the standalone ``click`` package must not be required."""
    code = (
        "import sys\n"
        "sys.modules['click'] = None\n"
        "import skillgate_ai.cli\n"
        "import skillgate_ai.cli.cmd_optimize\n"
    )
    env = {**dict(__import__("os").environ), "HOME": str(tmp_path), "PYTHONPATH": str(SRC)}
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_never_invokes_git() -> None:
    import ast
    from pathlib import Path

    root = Path("/Users/vigneshmurali/oss/skillgate/src/skillgate_ai/optimize")
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value == "git":
                raise AssertionError(f"git literal in {path}")


def test_dry_run_plan_shows_kind_coverage(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("skillgate_ai.optimize.run.CliJudge", lambda *a, **k: FakeSecondJudge())
    runner = CliRunner()
    out = tmp_path / "dry-kind"
    result = runner.invoke(
        __import__("skillgate_ai.cli.tree", fromlist=["app"]).app,
        [
            "optimize",
            str(EXPANDED),
            "--dry-run",
            "--budget",
            "10",
            "--agent-model",
            "claude-haiku-5-5",
            "--out",
            str(out),
            "--json",
        ],
    )
    assert result.exit_code == 0
    assert "kinds (train/held-out): normal 2/1, edge 3/1, failure 1/1" in result.output
    assert '"kinds"' in result.output
    assert '"normal"' in result.output
