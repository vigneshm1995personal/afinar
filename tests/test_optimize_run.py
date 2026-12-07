# ruff: noqa: E501
from __future__ import annotations

from pathlib import Path

import pytest
from optimize_build_util import build_cfg
from optimize_fakes import FakeOptimizerAgent, FakeRunner, pass_result
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.cases import records_from_pack, split_cases
from skillgate_ai.optimize.run import run_optimize

EXPANDED = Path(__file__).resolve().parent / "fixtures" / "optimize" / "expanded" / "payroll-prep"


def _pass_script():
    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    script = {}
    for rec in list(split.train) + list(split.held_out):
        for i in range(2):
            script[("*", rec.id, i)] = pass_result()
    return script


def test_dry_run_returns_plan(tmp_path) -> None:
    out = run_optimize(
        build_cfg(EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "d")}),
    )
    assert out.plan is not None
    assert out.exit_code == 0
    assert "picked_model" in out.plan


def test_baseline_pass_exit_zero(tmp_path) -> None:
    out = run_optimize(
        build_cfg(
            EXPANDED, {"out": str(tmp_path / "p"), "runs": 2, "budget_usd": 50, "cache": False}
        ),
        runner=FakeRunner(script=_pass_script()),
        agent=FakeOptimizerAgent(),
    )
    assert out.exit_code == 0
    assert out.label == "PASS"


def test_preflight_raises_on_source_change(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize import run as run_mod
    from skillgate_ai.optimize.pack_prep import snapshot_source

    cfg = build_cfg(
        EXPANDED, {"out": str(tmp_path / "x"), "dry_run": False, "budget_usd": 50, "runs": 2}
    )
    real = snapshot_source(cfg.pack)
    calls = {"n": 0}

    def snap(pack):
        calls["n"] += 1
        return real if calls["n"] == 1 else {"SKILL.md": "tampered"}

    monkeypatch.setattr(run_mod, "snapshot_source", snap)
    with pytest.raises(SkillGateError):
        run_optimize(cfg, runner=FakeRunner(script=_pass_script()), agent=FakeOptimizerAgent())


def test_unknown_picked_cost_warns_even_when_picked_recommended(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize import bar as bar_mod

    def fake_costs(*_a, **_k):
        return None, "unknown"

    monkeypatch.setattr(bar_mod, "_costs_for_runs", fake_costs)
    outcome = run_optimize(
        build_cfg(
            EXPANDED,
            {
                "out": str(tmp_path / "w"),
                "runs": 2,
                "budget_usd": 50,
                "cache": False,
                "model_ladder": "claude:claude-haiku-5-5",
            },
        ),
        runner=FakeRunner(script=_pass_script()),
        agent=FakeOptimizerAgent(),
    )
    report = outcome.report
    assert report is not None
    assert report["recommended_model"] == report["picked_model"]
    assert (
        "Picked model cost is unknown; cheaper models were not ranked by cost."
        in report["warnings"]
    )


def test_optimize_sets_isolation_env_only_during_run(tmp_path, monkeypatch) -> None:
    import os

    monkeypatch.delenv("AFINAR_ISOLATE_MCP", raising=False)
    monkeypatch.delenv("SKILLGATE_ISOLATE_MCP", raising=False)

    class _IsoRunner(FakeRunner):
        def __init__(self) -> None:
            super().__init__()
            self.iso_seen: list[str | None] = []

        def __call__(self, pack, **kwargs):
            self.iso_seen.append(os.environ.get("AFINAR_ISOLATE_MCP"))
            return super().__call__(pack, **kwargs)

    runner = _IsoRunner()
    outcome = run_optimize(
        build_cfg(
            EXPANDED,
            {"out": str(tmp_path / "iso"), "runs": 1, "budget_usd": 50, "cache": False},
        ),
        runner=runner,
        agent=FakeOptimizerAgent(),
    )
    assert outcome.exit_code == 0
    assert runner.iso_seen and all(v == "1" for v in runner.iso_seen)
    assert os.environ.get("AFINAR_ISOLATE_MCP") is None

    off_runner = _IsoRunner()
    run_optimize(
        build_cfg(
            EXPANDED,
            {
                "out": str(tmp_path / "iso-off"),
                "runs": 1,
                "budget_usd": 50,
                "cache": False,
                "isolate_mcp": False,
            },
        ),
        runner=off_runner,
        agent=FakeOptimizerAgent(),
    )
    assert off_runner.iso_seen and all(v == "0" for v in off_runner.iso_seen)


def test_cursor_isolation_requires_api_key_preflight(tmp_path, monkeypatch) -> None:
    from skillgate_ai.config import LLMConfig
    from skillgate_ai.optimize import models as models_mod

    monkeypatch.setattr(
        models_mod,
        "default_llm_config",
        lambda: LLMConfig(cursor_api_key=""),
    )
    cfg = build_cfg(
        EXPANDED,
        {
            "out": str(tmp_path / "k"),
            "dry_run": False,
            "budget_usd": 50,
            "harness": "cursor-agent",
            "agent_model": "composer-2.5",
        },
    )
    runner = FakeRunner(script=_pass_script())
    with pytest.raises(SkillGateError) as exc:
        run_optimize(cfg, runner=runner, agent=FakeOptimizerAgent())
    assert exc.value.exit_code == 2
    assert str(exc.value).startswith("MCP isolation for cursor-agent needs CURSOR_API_KEY")
    assert runner.calls == 0


def test_dry_run_plan_run_once_math(tmp_path) -> None:
    outcome = run_optimize(
        build_cfg(
            EXPANDED,
            {
                "dry_run": True,
                "budget_usd": 50,
                "out": str(tmp_path / "plan"),
                "max_rounds": 6,
                "model_ladder": "claude:claude-haiku-5-5,claude:claude-sonnet-5-5",
            },
        ),
    )
    plan = outcome.plan
    assert plan is not None
    n = len(plan["train"]) + len(plan["held_out"])
    m = len(plan["models_to_try"])
    assert plan["agent_runs_baseline"] == n
    assert plan["agent_runs_final"] == n * int(plan["final_runs"])
    assert plan["agent_runs_max"] == (1 + m) * (
        n + int(plan["max_rounds"]) * n + n * int(plan["final_runs"])
    )
    assert plan["agent_runs_old_design_max"] == 3 * n * (1 + int(plan["max_rounds"]) + m)


def test_dry_run_plan_shows_parallel_and_isolation(tmp_path) -> None:
    from skillgate_ai.optimize.config import build_config

    cfg = build_config(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "p"),
            "harness": "claude",
            "agent_model": "claude-haiku-5-5",
        },
    )
    assert cfg.parallel == 3
    outcome = run_optimize(cfg)
    plan = outcome.plan
    assert plan is not None
    assert plan["parallel"] == 3
    assert plan["isolate_mcp"] is True
    off = run_optimize(
        build_cfg(
            EXPANDED,
            {
                "dry_run": True,
                "budget_usd": 50,
                "out": str(tmp_path / "p2"),
                "isolate_mcp": False,
            },
        ),
    )
    plan2 = off.plan
    assert plan2 is not None
    assert plan2["parallel"] == 1
    assert plan2["isolate_mcp"] is False
    assert plan2.get("parallel_note") == "MCP isolation is off"
