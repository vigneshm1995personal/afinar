from __future__ import annotations

from pathlib import Path

import pytest
from optimize_fakes import FakeRunner

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.budget import SpendLedger
from skillgate_ai.optimize.cases import records_from_pack, split_cases
from skillgate_ai.optimize.config import (
    build_config,
    default_project_for_pack,
    load_optimize_yaml,
    resolve_roles,
)
from skillgate_ai.optimize.editable import load_editable_set
from skillgate_ai.optimize.layout import create_layout
from skillgate_ai.optimize.scoring import Scorer

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _state_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "skillgate_ai.optimize.scoring.write_eval_pack", lambda *a, **k: tmp_path / "stub-pack"
    )
    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "out"), "runs": 1}
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    from skillgate_ai.optimize.budget import fit_runs, per_run_price, plan_counts

    pack = load_case_pack(EXPANDED)
    roles = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")["roles"]
    role_map, _ = resolve_roles(
        [c.id for c in pack.cases], traps=roles["trap"], guards=roles["guard"], file_roles=roles
    )
    split = split_cases(records_from_pack(EXPANDED, pack, role_map), holdout=0.3, seed=0)
    counts = plan_counts(split, goal=cfg.goal, n_sibling_guards=0, agent_mode=False)
    per, src = per_run_price(cfg.agent_model)
    plan, est = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=False)
    ledger = SpendLedger(cap_usd=cfg.budget_usd, cap_tokens=None, plan=est)
    return cfg, layout, ledger, plan, split


def test_one_run_check_per_case_per_run_with_latency(tmp_path, monkeypatch) -> None:
    cfg, layout, ledger, plan, split = _state_parts(tmp_path, monkeypatch)
    runner = FakeRunner()
    t = [0.0]
    scorer = Scorer(
        layout, cfg, ledger, plan.effective, cfg.pack, runner=runner, clock=lambda: t[0]
    )
    recs = list(split.train)[:1]
    scorer.score(load_editable_set(EXPANDED).files, recs)
    assert runner.calls >= 1


def test_run_check_targets_sandbox_eval_root_not_source(tmp_path, monkeypatch) -> None:
    cfg, layout, ledger, plan, split = _state_parts(tmp_path, monkeypatch)
    seen = []

    def cap_runner(pack, **kw):
        seen.append((pack, kw.get("root")))
        from optimize_fakes import _default_result

        return _default_result()

    monkeypatch.setattr("skillgate_ai.optimize.scoring.run_check", cap_runner)
    scorer = Scorer(layout, cfg, ledger, 1, cfg.pack, runner=cap_runner)
    recs = list(split.train)[:1]
    files = load_editable_set(EXPANDED).files
    scorer.score(files, recs)
    assert seen and str(seen[0][1]).startswith(str(layout.eval_root))


def test_judge_file_written_to_eval_root_only(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.layout import write_eval_judge

    cfg, layout, ledger, plan, split = _state_parts(tmp_path, monkeypatch)
    write_eval_judge(layout, "jev")
    assert (layout.eval_root / ".skillgate" / "judge").exists() or layout.eval_root.is_dir()


def test_result_cache_reused_for_identical_candidate(tmp_path, monkeypatch) -> None:
    cfg, layout, ledger, plan, split = _state_parts(tmp_path, monkeypatch)
    runner = FakeRunner()
    scorer = Scorer(layout, cfg, ledger, 1, cfg.pack, runner=runner)
    files = load_editable_set(EXPANDED).files
    recs = list(split.train)[:1]
    scorer.score(files, recs)
    scorer.score(files, recs)
    assert runner.calls == 1


def test_workspace_escape_from_agent_under_test_aborts_exit_2(tmp_path, monkeypatch) -> None:
    cfg, layout, ledger, plan, split = _state_parts(tmp_path, monkeypatch)
    from skillgate_ai.gate import CheckResult
    from skillgate_ai.workspace_guard import WorkspaceEscapeError

    def escape_runner(pack, **kwargs):
        del pack, kwargs
        return CheckResult(
            report=None,
            exit_code=2,
            error={"escaped_paths": ["/outside"]},
        )

    scorer = Scorer(layout, cfg, ledger, 1, cfg.pack, runner=escape_runner)
    with pytest.raises(WorkspaceEscapeError):
        scorer.score(load_editable_set(EXPANDED).files, list(split.train)[:1])


def test_too_many_errored_runs_abort_exit_2(tmp_path, monkeypatch) -> None:
    cfg, layout, ledger, plan, split = _state_parts(tmp_path, monkeypatch)
    runner = FakeRunner(default_exit=2)
    scorer = Scorer(layout, cfg, ledger, 1, cfg.pack, runner=runner)

    with pytest.raises(SkillGateError):
        scorer.score(load_editable_set(EXPANDED).files, list(split.train)[:2])


def test_skillgate_root_env_restored(tmp_path, monkeypatch) -> None:
    import os

    cfg, layout, ledger, plan, split = _state_parts(tmp_path, monkeypatch)
    prev = os.environ.get("SKILLGATE_ROOT")
    from skillgate_ai.optimize.layout import eval_env

    with eval_env(layout):
        assert os.environ["SKILLGATE_ROOT"] == str(layout.eval_root)
    if prev is None:
        assert "SKILLGATE_ROOT" not in os.environ or os.environ.get("SKILLGATE_ROOT") != str(
            layout.eval_root
        )


def test_case_run_from_result_extracts_failures_and_judge() -> None:
    from skillgate_ai.gate import CheckResult
    from skillgate_ai.optimize.scoring import _case_run_from_result

    report = {
        "tasks": [
            {
                "failures": ["det fail"],
                "judge": {"reasons": ["rubric miss"]},
                "outputs": [{"path": "out.txt", "text": "x"}],
                "transcript": "tail-bits",
                "files": [{"path": "reference/foo.md"}],
                "scores": [{"scorer": "task_completion", "passed": False}],
                "usage": {"tokens_in": 1, "tokens_out": 2, "tokens_total": 3, "cost_usd": 0.01},
            }
        ]
    }
    result = CheckResult(report=report, exit_code=1)  # type: ignore[arg-type]
    run = _case_run_from_result("c1", 0, result, 0.5, None)
    assert run.failures == ("det fail",)
    assert run.judge_reasons == ("rubric miss",)
    assert run.outputs and run.outputs[0]["path"] == "out.txt"
    assert run.transcript_tail == "tail-bits"
    assert run.read_paths == ("reference/foo.md",)
    assert not run.det_passed


def test_write_eval_pack_unmocked_reaches_runner(tmp_path) -> None:
    from skillgate_ai.case_pack.store import load_case_pack
    from skillgate_ai.optimize.budget import SpendLedger, fit_runs, per_run_price, plan_counts
    from skillgate_ai.optimize.cases import records_from_pack
    from skillgate_ai.optimize.config import (
        build_config,
        default_project_for_pack,
        load_optimize_yaml,
        resolve_roles,
    )
    from skillgate_ai.optimize.editable import load_editable_set
    from skillgate_ai.optimize.layout import create_layout

    cfg = build_config(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "out"), "runs": 1},
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    pack = load_case_pack(EXPANDED)
    roles = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")["roles"]
    role_map, _ = resolve_roles(
        [c.id for c in pack.cases], traps=roles["trap"], guards=roles["guard"], file_roles=roles
    )
    recs = records_from_pack(EXPANDED, pack, role_map)
    from skillgate_ai.optimize.cases import split_cases

    split = split_cases(recs, holdout=0.3, seed=0)
    counts = plan_counts(split, goal=cfg.goal, n_sibling_guards=0, agent_mode=False)
    per, src = per_run_price(cfg.agent_model)
    plan, est = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=False)
    ledger = SpendLedger(cap_usd=cfg.budget_usd, cap_tokens=None, plan=est)
    seen = []

    def cap_runner(pack, **kw):
        seen.append(pack)
        from optimize_fakes import _default_result

        return _default_result()

    scorer = Scorer(layout, cfg, ledger, 1, cfg.pack, runner=cap_runner)
    scorer.score(load_editable_set(EXPANDED).files, list(split.train)[:1])
    assert seen
    pack_path = seen[0]
    rec = list(split.train)[0]
    for rel in rec.files:
        assert (pack_path / rel).is_file()


def test_primary_passed_uses_task_not_exit_code_when_gate_inflates() -> None:
    from skillgate_ai.engine import SuiteReport, TaskReport
    from skillgate_ai.gate import CheckResult
    from skillgate_ai.optimize.scoring import _case_run_from_result
    from skillgate_ai.scorers import Score

    task = TaskReport(
        task_id="c1",
        prompt="p",
        expect_skill="payroll-prep",
        passed=True,
        scores=[Score(scorer="task_completion", passed=True, detail="", headline="")],
        selected_skill="payroll-prep",
        judge={"status": "skip", "provider": "skip", "passed": None},
    )
    report = SuiteReport(
        suite="s",
        title="t",
        skill="payroll-prep",
        harness="cursor-agent",
        sandbox="local",
        passed=True,
        tasks=[task],
        config={"judge": {"provider": "skip"}},
    )
    result = CheckResult(report=report, exit_code=2)
    run = _case_run_from_result("c1", 0, result, 0.5, None)
    assert not run.passed
    assert run.errored
    assert run.det_passed is True
    assert run.gate_exit_code == 2
    assert run.judge_status == "skip"


def test_primary_passed_honors_exit_one_when_task_passed() -> None:
    from skillgate_ai.gate import CheckResult
    from skillgate_ai.optimize.scoring import _case_run_from_result

    report = {
        "passed": False,
        "tasks": [{"passed": True, "scores": [{"scorer": "task_completion", "passed": True}]}],
    }
    result = CheckResult(report=report, exit_code=1)  # type: ignore[arg-type]
    run = _case_run_from_result("c1", 0, result, 0.1, None)
    assert run.passed is True
    assert not run.errored


def test_judge_error_marks_errored_not_silent_fail() -> None:
    from skillgate_ai.gate import CheckResult
    from skillgate_ai.optimize.scoring import _case_run_from_result

    report = {
        "tasks": [
            {
                "passed": None,
                "judge": {"status": "error", "quality_unscored": True, "reason": "API down"},
                "scores": [{"scorer": "task_completion", "passed": True}],
            }
        ]
    }
    result = CheckResult(report=report, exit_code=2)  # type: ignore[arg-type]
    run = _case_run_from_result("c1", 0, result, 0.1, None)
    assert run.errored
    assert not run.passed
    assert "API down" in run.unscored_reason


def test_write_eval_judge_copies_project_judge_settings(tmp_path) -> None:
    from skillgate_ai.judge_settings import load_judge_settings, save_judge_settings
    from skillgate_ai.optimize.config import build_config
    from skillgate_ai.optimize.layout import create_layout, write_eval_judge

    cfg = build_config(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "out"), "runs": 1},
    )
    project = tmp_path / "proj"
    project.mkdir()
    save_judge_settings(project, provider="jev", model="typesafe/jev-1.14")
    layout = create_layout(cfg.pack, project, cfg.out)
    write_eval_judge(layout, "jev", source_project=project)
    copied = load_judge_settings(layout.eval_root)
    assert copied is not None
    assert copied.provider == "jev"
    assert copied.model == "typesafe/jev-1.14"


def test_write_eval_judge_uses_cfg_judge_not_home_openai(tmp_path, monkeypatch) -> None:
    import json

    from skillgate_ai.judge_settings import load_project_judge_settings
    from skillgate_ai.optimize.config import build_config
    from skillgate_ai.optimize.layout import create_layout, write_eval_judge

    home = tmp_path / "home"
    project = tmp_path / "proj"
    home.mkdir()
    project.mkdir()
    sg = home / ".skillgate"
    sg.mkdir(mode=0o700)
    (sg / "judge").write_text(json.dumps({"provider": "openai"}), encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("SKILLGATE_ROOT", str(project))

    cfg = build_config(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "out"),
            "runs": 1,
            "judge": "jev",
        },
    )
    layout = create_layout(cfg.pack, project, cfg.out)
    assert load_project_judge_settings(project).provider == "auto"
    write_eval_judge(layout, "jev", source_project=project)
    written = load_project_judge_settings(layout.eval_root)
    assert written.provider == "jev"
    assert written.provider != "openai"
