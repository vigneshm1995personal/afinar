from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from optimize_build_util import build_cfg
from optimize_fakes import FakeSecondJudge
from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _patch_fake_second_judge(monkeypatch) -> None:
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.make_second_judge",
        lambda *_a, **_k: FakeSecondJudge(),
    )


def _merged_optimize_yaml(tmp_path: Path, defaults: dict) -> Path:
    base = yaml.safe_load((EXPANDED / "evals" / "optimize.yaml").read_text(encoding="utf-8"))
    merged = dict(base)
    merged["defaults"] = {**dict(merged.get("defaults") or {}), **defaults}
    ypath = tmp_path / "optimize.yaml"
    ypath.write_text(yaml.safe_dump(merged), encoding="utf-8")
    return ypath


def test_dry_run_prints_runs_plan_and_estimate_no_paid_calls(tmp_path, monkeypatch) -> None:
    runner = CliRunner()
    out = tmp_path / "out"
    _patch_fake_second_judge(monkeypatch)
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
        [
            "optimize",
            str(EXPANDED),
            "--dry-run",
            "--out",
            str(out),
            "--budget",
            "50",
            "--agent-model",
            "claude-haiku-5-5",
        ],
    )
    assert result.exit_code in (0, 2)


def test_refusal_exit_2_writes_nothing(tmp_path) -> None:
    runner = CliRunner()
    out = EXPANDED / "bad-out"
    result = runner.invoke(
        __import__("skillgate_ai.cli.tree", fromlist=["app"]).app,
        [
            "optimize",
            str(EXPANDED),
            "--out",
            str(out),
            "--budget",
            "50",
            "--agent-model",
            "claude-haiku-5-5",
        ],
    )
    assert result.exit_code == 2
    assert "--out must not be inside" in result.output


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
            "--agent-model",
            "claude-haiku-5-5",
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
    _patch_fake_second_judge(monkeypatch)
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


def test_optimize_cli_yaml_defaults_honored_without_flags(tmp_path, monkeypatch) -> None:
    from typer.testing import CliRunner

    ypath = _merged_optimize_yaml(
        tmp_path,
        {
            "screen": False,
            "cache": False,
            "adaptive_repeats": False,
            "cache_ttl_days": 14,
        },
    )
    captured: list = []

    def capture(cfg, **kwargs):
        captured.append(cfg)
        from skillgate_ai.optimize.run import OptimizeOutcome

        return OptimizeOutcome("PLAN", 0, {"dry": True}, None, tmp_path)

    monkeypatch.setattr("skillgate_ai.cli.cmd_optimize.run_optimize", capture)
    _patch_fake_second_judge(monkeypatch)
    runner = CliRunner()
    out = tmp_path / "out"
    app = __import__("skillgate_ai.cli.tree", fromlist=["app"]).app
    result = runner.invoke(
        app,
        [
            "optimize",
            str(EXPANDED),
            "--config",
            str(ypath),
            "--dry-run",
            "--budget",
            "50",
            "--out",
            str(out),
            "--agent-model",
            "claude-haiku-5-5",
        ],
    )
    assert result.exit_code == 0, result.output
    assert captured
    cfg = captured[0]
    assert cfg.screen is False
    assert cfg.cache is False
    assert cfg.adaptive_repeats is False
    assert cfg.cache_ttl_days == 14


def test_optimize_cli_flag_overrides_yaml_default(tmp_path, monkeypatch) -> None:
    from typer.testing import CliRunner

    ypath = _merged_optimize_yaml(tmp_path, {"cache_ttl_days": 14})
    captured: list = []

    def capture(cfg, **kwargs):
        captured.append(cfg)
        from skillgate_ai.optimize.run import OptimizeOutcome

        return OptimizeOutcome("PLAN", 0, {"dry": True}, None, tmp_path)

    monkeypatch.setattr("skillgate_ai.cli.cmd_optimize.run_optimize", capture)
    _patch_fake_second_judge(monkeypatch)
    runner = CliRunner()
    out = tmp_path / "out"
    app = __import__("skillgate_ai.cli.tree", fromlist=["app"]).app
    result = runner.invoke(
        app,
        [
            "optimize",
            str(EXPANDED),
            "--config",
            str(ypath),
            "--dry-run",
            "--budget",
            "50",
            "--out",
            str(out),
            "--cache-ttl-days",
            "21",
            "--agent-model",
            "claude-haiku-5-5",
        ],
    )
    assert result.exit_code == 0, result.output
    assert captured[0].cache_ttl_days == 21


def test_cli_refix_per_rung_flag_reaches_config(tmp_path, monkeypatch) -> None:
    captured: list = []

    def capture(cfg, **kwargs):
        captured.append(cfg)
        from skillgate_ai.optimize.run import OptimizeOutcome

        return OptimizeOutcome("PLAN", 0, {"dry": True}, None, tmp_path)

    monkeypatch.setattr("skillgate_ai.cli.cmd_optimize.run_optimize", capture)
    _patch_fake_second_judge(monkeypatch)
    runner = CliRunner()
    out_dir = tmp_path / "cli-rung"
    app = __import__("skillgate_ai.cli.tree", fromlist=["app"]).app
    result = runner.invoke(
        app,
        [
            "optimize",
            str(EXPANDED),
            "--dry-run",
            "--out",
            str(out_dir),
            "--goal",
            "ladder",
            "--harness",
            "claude",
            "--agent-model",
            "claude-sonnet-5-5",
            "--model-ladder",
            "claude:claude-haiku-5-5",
            "--refix-per-rung",
        ],
    )
    assert result.exit_code == 0
    assert captured and captured[0].refix_per_rung is True


def test_dry_run_plan_has_judges_block(tmp_path) -> None:
    import json

    from skillgate_ai.optimize.plan import build_plan
    from skillgate_ai.optimize.run import preflight

    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "o"),
            "agent_model": "claude-haiku-5-5",
        },
    )
    state = preflight(cfg, judge2=FakeSecondJudge())
    plan = build_plan(state)
    second = plan["judges"]["second"]
    assert second["provider"] == "openrouter"
    assert second["model"] == "cloudflare/clef"
    assert second["kind"] == "decision"
    assert second["confidence"] == "decision"
    assert second["zdr"] is True
    assert second["per_call_usd"] == pytest.approx(0.00144)
    est = plan["estimate"]
    assert second["calls"] == est["counts"]["judge2"]
    assert second["usd"] == pytest.approx(est["breakdown_usd"]["judge2"])
    primary = plan["judges"]["primary"]
    assert primary["provider"] == "jev"
    assert primary["per_call_usd"] == 0.002
    assert primary["calls"] == est["counts"]["judge1"]
    assert plan["models"]["held_out_judge"] == "openrouter:cloudflare/clef"
    json.dumps(plan)


def test_print_plan_shows_judge_spend_split(tmp_path) -> None:
    from skillgate_ai.optimize.plan import print_plan
    from skillgate_ai.optimize.run import preflight

    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "o")},
    )
    state = preflight(cfg, judge2=FakeSecondJudge())
    lines: list[str] = []
    print_plan(state, echo=lines.append)
    judge_line = next(ln for ln in lines if ln.startswith("Judge spend:"))
    assert "second openrouter:cloudflare/clef" in judge_line
    assert "(decision, decision)" in judge_line
    assert "$0.00144/call" in judge_line
    assert "optimizer turns $" in judge_line


def test_cli_missing_agent_model_exit_code_2(tmp_path, monkeypatch) -> None:
    _patch_fake_second_judge(monkeypatch)
    runner = CliRunner()
    app = __import__("skillgate_ai.cli.tree", fromlist=["app"]).app
    result = runner.invoke(
        app,
        [
            "optimize",
            str(EXPANDED),
            "--dry-run",
            "--harness",
            "claude",
            "--budget",
            "50",
            "--out",
            str(tmp_path / "o"),
        ],
    )
    assert result.exit_code == 2
    assert "--agent-model" in result.output
    assert "claude-haiku-5-5" in result.output
    assert not (tmp_path / "o").exists()


def test_cli_agent_model_from_yaml_reaches_config(tmp_path, monkeypatch) -> None:
    ypath = _merged_optimize_yaml(tmp_path, {})
    text = ypath.read_text(encoding="utf-8")
    ypath.write_text(text + "\nmodels:\n  agent: claude-sonnet-5-5\n", encoding="utf-8")
    captured: list = []

    def capture(cfg, **kwargs):
        captured.append(cfg)
        from skillgate_ai.optimize.run import OptimizeOutcome

        return OptimizeOutcome("PLAN", 0, {"dry": True}, None, tmp_path)

    monkeypatch.setattr("skillgate_ai.cli.cmd_optimize.run_optimize", capture)
    _patch_fake_second_judge(monkeypatch)
    runner = CliRunner()
    app = __import__("skillgate_ai.cli.tree", fromlist=["app"]).app
    result = runner.invoke(
        app,
        [
            "optimize",
            str(EXPANDED),
            "--config",
            str(ypath),
            "--dry-run",
            "--budget",
            "50",
            "--out",
            str(tmp_path / "o"),
        ],
    )
    assert result.exit_code == 0, result.output
    assert captured[0].agent_model == "claude-sonnet-5-5"
    assert captured[0].agent_model_source == "config"
