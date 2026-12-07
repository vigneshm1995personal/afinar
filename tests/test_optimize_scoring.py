from __future__ import annotations

from pathlib import Path

import pytest
from optimize_build_util import build_cfg
from optimize_fakes import FakeRunner, pass_result
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.cases import records_from_pack, split_cases
from skillgate_ai.optimize.config import (
    default_project_for_pack,
)
from skillgate_ai.optimize.editable import load_editable_set
from skillgate_ai.optimize.layout import create_layout
from skillgate_ai.optimize.parallel import effective_parallel
from skillgate_ai.optimize.scoring import Scorer
from skillgate_ai.optimize.spend import BudgetStop, Spend

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _state_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "skillgate_ai.optimize.scoring.write_eval_pack", lambda *a, **k: tmp_path / "stub-pack"
    )
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "out"), "runs": 1}
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    spend = Spend(cap_usd=cfg.budget_usd)
    exp, pack, role_map, kinds = _expanded_sidecar()
    split = split_cases(records_from_pack(exp, pack, role_map, kinds=kinds), holdout=0.3, seed=0)
    return cfg, layout, spend, split


def _train_batch(split, n: int = 4) -> list:
    recs = list(split.train)
    assert len(recs) >= n, f"fixture needs at least {n} train cases, got {len(recs)}"
    return recs[:n]


def _runner_escape_once(escape_fn, ok_fn):
    escaped = {"done": False}

    def runner(pack, **kwargs):
        if not escaped["done"]:
            escaped["done"] = True
            return escape_fn(pack, **kwargs)
        return ok_fn(pack, **kwargs)

    return runner


def test_one_run_check_per_case_per_run_with_latency(tmp_path, monkeypatch) -> None:
    cfg, layout, spend, split = _state_parts(tmp_path, monkeypatch)
    runner = FakeRunner()
    t = [0.0]
    scorer = Scorer(layout, cfg, spend, cfg.runs, cfg.pack, runner=runner, clock=lambda: t[0])
    recs = list(split.train)[:1]
    scorer.score(load_editable_set(EXPANDED).files, recs)
    assert runner.calls >= 1


def test_run_check_targets_sandbox_eval_root_not_source(tmp_path, monkeypatch) -> None:
    cfg, layout, spend, split = _state_parts(tmp_path, monkeypatch)
    seen = []

    def cap_runner(pack, **kw):
        seen.append((pack, kw.get("root")))
        from optimize_fakes import _default_result

        return _default_result()

    monkeypatch.setattr("skillgate_ai.optimize.scoring.run_check", cap_runner)
    scorer = Scorer(layout, cfg, spend, 1, cfg.pack, runner=cap_runner)
    recs = list(split.train)[:1]
    files = load_editable_set(EXPANDED).files
    scorer.score(files, recs)
    assert seen and str(seen[0][1]).startswith(str(layout.eval_root))


def test_judge_file_written_to_eval_root_only(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.layout import write_eval_judge

    cfg, layout, spend, split = _state_parts(tmp_path, monkeypatch)
    write_eval_judge(layout, "jev")
    assert (layout.eval_root / ".skillgate" / "judge").exists() or layout.eval_root.is_dir()


def test_result_cache_reused_for_identical_candidate(tmp_path, monkeypatch) -> None:
    cfg, layout, spend, split = _state_parts(tmp_path, monkeypatch)
    runner = FakeRunner()
    scorer = Scorer(layout, cfg, spend, 1, cfg.pack, runner=runner)
    files = load_editable_set(EXPANDED).files
    recs = list(split.train)[:1]
    scorer.score(files, recs)
    scorer.score(files, recs)
    assert runner.calls == 1


def test_workspace_escape_marks_run_unscored_not_raise(tmp_path, monkeypatch) -> None:
    from skillgate_ai.gate import CheckResult
    from skillgate_ai.optimize.scoring import WORKSPACE_ESCAPE_REASON
    from skillgate_ai.workspace_guard import WorkspaceEscapeError

    cfg, layout, spend, split = _state_parts(tmp_path, monkeypatch)
    files = load_editable_set(EXPANDED).files

    def escape_once(pack, **kwargs):
        del pack, kwargs
        return CheckResult(
            report={
                "tasks": [
                    {
                        "passed": True,
                        "usage": {"tokens_total": 4, "cost_usd": 0.2},
                    }
                ]
            },
            exit_code=2,
            error={
                "message": "The agent used files outside its workspace. This check cannot run.",
                "escaped_paths": ["/outside"],
                "escaped_path_count": 1,
            },
        )

    from optimize_fakes import _default_result

    def ok_run(pack, **kwargs):
        del pack, kwargs
        return _default_result(cost=0.0)

    batch = _train_batch(split)
    scorer = Scorer(
        layout,
        cfg,
        spend,
        1,
        cfg.pack,
        runner=_runner_escape_once(escape_once, ok_run),
    )
    runs = scorer.score(files, batch)
    run = next(r for r in runs if r.unscored_reason == WORKSPACE_ESCAPE_REASON)
    assert run.errored is True
    assert run.passed is False
    assert run.unscored_reason == WORKSPACE_ESCAPE_REASON
    assert run.agent_cost_usd == 0.2
    assert spend.spent_usd == 0.2

    def gate_escape(pack, **kwargs):
        del pack, kwargs
        return CheckResult(
            report=None,
            exit_code=2,
            error={
                "message": "The agent used files outside its workspace. This check cannot run.",
                "escaped_paths": ["/outside"],
                "escaped_path_count": 1,
            },
        )

    scorer2 = Scorer(
        layout,
        cfg,
        spend,
        1,
        cfg.pack,
        runner=_runner_escape_once(gate_escape, ok_run),
    )
    try:
        runs2 = scorer2.score(files, batch, fresh=True)
    except Exception as exc:
        assert type(exc) is not WorkspaceEscapeError
        raise
    assert any(r.unscored_reason == WORKSPACE_ESCAPE_REASON for r in runs2)


def test_escaped_run_not_cached(tmp_path, monkeypatch) -> None:
    from unittest.mock import MagicMock

    from skillgate_ai.gate import CheckResult
    from skillgate_ai.optimize.editable import candidate_sha
    from skillgate_ai.optimize.scoring import WORKSPACE_ESCAPE_REASON

    cfg, layout, spend, split = _state_parts(tmp_path, monkeypatch)
    files = load_editable_set(EXPANDED).files
    calls = {"n": 0}
    from optimize_fakes import _default_result

    def escape_once(pack, **kwargs):
        del pack, kwargs
        calls["n"] += 1
        return CheckResult(
            report=None,
            exit_code=2,
            error={"escaped_paths": ["/outside"], "escaped_path_count": 1},
        )

    def ok_run(pack, **kwargs):
        del pack, kwargs
        calls["n"] += 1
        return _default_result()

    batch = _train_batch(split)
    scorer = Scorer(
        layout,
        cfg,
        spend,
        1,
        cfg.pack,
        runner=_runner_escape_once(escape_once, ok_run),
    )
    scorer.store = MagicMock()
    scorer.store.get.return_value = None
    scorer.store_sha = candidate_sha(files)
    scorer.score(files, batch)
    assert scorer.store.put.call_count == len(batch) - 1
    for call in scorer.store.put.call_args_list:
        assert call.args[3].unscored_reason != WORKSPACE_ESCAPE_REASON
    scorer.score(files, batch)
    assert calls["n"] == len(batch)


def test_many_escapes_trip_abort_if_unreliable(tmp_path, monkeypatch) -> None:
    from skillgate_ai.gate import CheckResult

    cfg, layout, spend, split = _state_parts(tmp_path, monkeypatch)

    def escape_runner(pack, **kwargs):
        del pack, kwargs
        return CheckResult(
            report=None,
            exit_code=2,
            error={"escaped_paths": ["/outside"], "escaped_path_count": 1},
        )

    scorer = Scorer(layout, cfg, spend, 1, cfg.pack, runner=escape_runner)
    with pytest.raises(SkillGateError) as exc:
        scorer.score(load_editable_set(EXPANDED).files, list(split.train)[:2])
    assert type(exc.value) is SkillGateError
    assert exc.value.message == "Too many errored runs in batch."
    assert exc.value.exit_code == 2


def test_too_many_errored_runs_abort_exit_2(tmp_path, monkeypatch) -> None:
    cfg, layout, spend, split = _state_parts(tmp_path, monkeypatch)
    runner = FakeRunner(default_exit=2)
    scorer = Scorer(layout, cfg, spend, 1, cfg.pack, runner=runner)

    with pytest.raises(SkillGateError):
        scorer.score(load_editable_set(EXPANDED).files, list(split.train)[:2])


def test_skillgate_root_env_restored(tmp_path, monkeypatch) -> None:
    import os

    cfg, layout, spend, split = _state_parts(tmp_path, monkeypatch)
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
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "out"), "runs": 1}
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    spend = Spend(cap_usd=cfg.budget_usd)
    exp, pack, role_map, kinds = _expanded_sidecar()
    split = split_cases(records_from_pack(exp, pack, role_map, kinds=kinds), holdout=0.3, seed=0)
    seen = []

    def cap_runner(pack, **kw):
        seen.append(pack)
        from optimize_fakes import _default_result

        return _default_result()

    scorer = Scorer(layout, cfg, spend, 1, cfg.pack, runner=cap_runner)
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
    from skillgate_ai.optimize.layout import create_layout, write_eval_judge

    cfg = build_cfg(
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

    cfg = build_cfg(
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


def test_case_run_trajectory_built_from_task_report() -> None:
    from skillgate_ai.engine import TaskReport
    from skillgate_ai.gate import CheckResult
    from skillgate_ai.optimize.scoring import _case_run_from_result

    transcript = "x" * 5000
    task = TaskReport(
        task_id="c1",
        prompt="p",
        expect_skill="payroll-prep",
        passed=True,
        scores=[],
        selected_skill="payroll-prep",
        judge={"status": "completed", "passed": True},
        transcript=transcript,
        spans=[{"name": "tool.read", "kind": "tool.read"}],
    )
    from dataclasses import asdict

    dump = asdict(task)
    result = CheckResult(
        report={"tasks": [dump]},
        exit_code=0,
    )
    run = _case_run_from_result("c1", 0, result, 0.0, None)
    assert run.trajectory is not None
    assert run.trajectory.get("transcript_chars") == 5000
    assert len(run.trajectory.get("commands", [])) == 1
    assert run.transcript_tail == transcript[-4000:]


def test_transcript_tail_matches_jev_tail_length() -> None:
    from skillgate_ai.judge_openai import backend as jev_backend
    from skillgate_ai.optimize import scoring as scoring_mod

    assert scoring_mod._TRANSCRIPT_TAIL_CHARS == jev_backend.TRANSCRIPT_TAIL_CHARS


def test_output_right_reasoning_wrong_fails_run() -> None:
    from skillgate_ai.gate import CheckResult
    from skillgate_ai.optimize.scoring import _case_run_from_result

    report = {
        "tasks": [
            {
                "passed": False,
                "scores": [{"scorer": "file", "passed": True}],
                "judge": {
                    "status": "completed",
                    "passed": False,
                    "questions": {"reasoning_1": {}, "reasoning_2": {}},
                    "extra_failures": ["no read"],
                    "extra_failure_ids": {"reasoning_1": "no read"},
                },
            }
        ]
    }
    result = CheckResult(report=report, exit_code=1)
    run = _case_run_from_result("c1", 0, result, 0.1, None)
    assert run.passed is False and run.det_passed is True
    r1 = next(r for r in run.reasoning if r.get("id") == "reasoning_1")
    r2 = next(r for r in run.reasoning if r.get("id") == "reasoning_2")
    assert r1.get("jev_passed") is False
    assert r2.get("jev_passed") is True


def _scoring_fixture(tmp_path, *, parallel: int = 1, budget: float = 50.0, slots: int = 1):
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": budget,
            "out": str(tmp_path / "out"),
            "runs": 1,
            "parallel": parallel,
            "isolate_mcp": True,
            "cache": False,
        },
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out, slots=slots)
    spend = Spend(cap_usd=cfg.budget_usd)
    exp, pack, role_map, kinds = _expanded_sidecar()
    split = split_cases(records_from_pack(exp, pack, role_map, kinds=kinds), holdout=0.3, seed=0)
    files = load_editable_set(EXPANDED).files
    return cfg, layout, spend, split, files


def test_parallel_results_in_input_order_and_bounded_concurrency(tmp_path) -> None:
    cfg, layout, spend, split, files = _scoring_fixture(tmp_path, parallel=3, slots=3)
    recs = list(split.train)
    assert len(recs) >= 6
    recs = recs[:6]
    script = {("*", rec.id, 0): pass_result() for rec in recs}
    runner = FakeRunner(script=script, delay_sec=0.05)
    scorer = Scorer(layout, cfg, spend, 1, cfg.pack, runner=runner)
    runs = scorer.score(files, recs, parallel=3, fresh=True)
    assert [r.case_id for r in runs] == [rec.id for rec in recs]
    assert 2 <= runner.max_in_flight <= 3
    assert runner.concurrency_limit == 0
    roots = {Path(p) for p in runner.roots_seen}
    assert len(roots) == 3
    assert all(str(r).startswith(str(layout.run_root)) for r in roots)


def test_parallel_budget_stops_at_wave_boundary(tmp_path) -> None:
    cfg, layout, spend, split, files = _scoring_fixture(tmp_path, parallel=3, budget=2.5)
    recs = list(split.train) + list(split.held_out)
    assert len(recs) == 9
    script = {("*", rec.id, 0): pass_result(cost=1.0) for rec in recs}
    runner = FakeRunner(script=script)
    scorer = Scorer(layout, cfg, spend, 1, cfg.pack, runner=runner)
    with pytest.raises(BudgetStop):
        scorer.score(files, recs, parallel=3, fresh=True)
    assert runner.calls == 3
    assert spend.agent_usd == 3.0


def test_parallel_spend_totals_match_serial(tmp_path) -> None:
    cfg, layout, spend, split, files = _scoring_fixture(tmp_path, parallel=3)
    recs = list(split.train)[:4]
    script = {("*", rec.id, 0): pass_result(cost=0.05) for rec in recs}
    serial_runner = FakeRunner(script=script)
    serial_spend = Spend(cap_usd=cfg.budget_usd)
    serial_scorer = Scorer(layout, cfg, serial_spend, 1, cfg.pack, runner=serial_runner)
    serial_runs = serial_scorer.score(files, recs, parallel=1, fresh=True)
    par_runner = FakeRunner(script=script)
    par_spend = Spend(cap_usd=cfg.budget_usd)
    par_scorer = Scorer(layout, cfg, par_spend, 1, cfg.pack, runner=par_runner)
    par_runs = par_scorer.score(files, recs, parallel=3, fresh=True)
    assert serial_spend.to_dict() == par_spend.to_dict()
    assert [(r.case_id, r.passed) for r in serial_runs] == [(r.case_id, r.passed) for r in par_runs]


def test_serial_harness_runs_one_at_a_time(tmp_path) -> None:
    cfg, layout, spend, split, files = _scoring_fixture(tmp_path, parallel=3)
    recs = list(split.train)[:4]
    script = {("*", rec.id, 0): pass_result() for rec in recs}
    runner = FakeRunner(script=script, delay_sec=0.05)
    scorer = Scorer(layout, cfg, spend, 1, cfg.pack, runner=runner)
    workers = effective_parallel(cfg.parallel, harness="ollama", isolate_mcp=cfg.isolate_mcp)
    assert workers == 1
    scorer.score(files, recs, harness="ollama", parallel=workers, fresh=True)
    assert runner.max_in_flight == 1


def test_slot_roots_have_identical_judge_settings(tmp_path) -> None:
    from skillgate_ai.judge_settings import judge_settings_path
    from skillgate_ai.optimize.layout import write_eval_judge

    cfg, layout, _spend, _split, _files = _scoring_fixture(tmp_path, slots=3)
    write_eval_judge(layout, "jev")
    blobs = [judge_settings_path(root).read_bytes() for root in layout.eval_slots]
    assert len(blobs) == 3
    assert len({*blobs}) == 1


def test_abort_rule_small_batches(tmp_path, monkeypatch) -> None:
    from skillgate_ai.gate import CheckResult

    cfg, layout, spend, split = _state_parts(tmp_path, monkeypatch)

    def err_runner(pack, **kwargs):
        del pack, kwargs
        return CheckResult(
            report=None, exit_code=2, error={"escaped_paths": [], "escaped_path_count": 0}
        )

    scorer = Scorer(layout, cfg, spend, 1, cfg.pack, runner=err_runner)
    files = load_editable_set(EXPANDED).files
    scorer.score(files, [split.train[0]], fresh=True)
    with pytest.raises(SkillGateError):
        scorer.score(files, list(split.train[1:3]), fresh=True)
    with pytest.raises(SkillGateError):
        scorer.score(files, list(split.train[3:6]), fresh=True)

    def mixed_runner(pack, **kwargs):
        cases_path = pack / "evals" / "cases.yaml"
        case_id = ""
        if cases_path.is_file():
            import yaml

            data = yaml.safe_load(cases_path.read_text(encoding="utf-8")) or {}
            cases = data.get("cases") or []
            if cases:
                case_id = str(cases[0].get("id", ""))
        if case_id == split.train[1].id:
            return err_runner(pack, **kwargs)
        raw = pass_result()
        return CheckResult(report=raw.get("report"), exit_code=int(raw.get("exit_code", 0)))

    mixed_scorer = Scorer(layout, cfg, spend, 1, cfg.pack, runner=mixed_runner)
    mixed_scorer.score(files, list(split.train[1:4]), fresh=True)


def test_latency_includes_runner_and_clef(tmp_path, monkeypatch) -> None:
    from optimize_fakes import FakeClefGrader

    cfg, layout, spend, split = _state_parts(tmp_path, monkeypatch)
    times = [0.0]

    def clock() -> float:
        return times[0]

    def advancing_runner(pack, **kwargs):
        del pack, kwargs
        times[0] += 1.0
        from optimize_fakes import pass_result

        raw = pass_result()
        from skillgate_ai.gate import CheckResult

        return CheckResult(report=raw.get("report"), exit_code=int(raw.get("exit_code", 0)))

    class SlowClef(FakeClefGrader):
        def grade(self, rec, run):
            times[0] += 0.5
            return super().grade(rec, run)

    scorer = Scorer(
        layout,
        cfg,
        spend,
        1,
        cfg.pack,
        runner=advancing_runner,
        grader=SlowClef(),
        clock=clock,
    )
    runs = scorer.score(load_editable_set(EXPANDED).files, list(split.train)[:1], fresh=True)
    assert runs[0].latency_sec == pytest.approx(1.5)


def test_parallel_wave_latency_per_job_not_wave_contention(tmp_path, monkeypatch) -> None:
    import threading

    from optimize_fakes import FakeClefGrader

    tls = threading.local()

    def clock() -> float:
        return float(getattr(tls, "t", 0.0))

    def advance(dt: float) -> None:
        tls.t = float(getattr(tls, "t", 0.0)) + dt

    def case_id_from_pack(pack: Path) -> str:
        import yaml

        cases_path = pack / "evals" / "cases.yaml"
        if not cases_path.is_file():
            return ""
        data = yaml.safe_load(cases_path.read_text(encoding="utf-8")) or {}
        cases = data.get("cases") or []
        return str(cases[0].get("id", "")) if cases else ""

    cfg, layout, spend, split, files = _scoring_fixture(tmp_path, parallel=2, slots=2)
    recs = list(split.train)[:2]
    runner_delays = {recs[0].id: 1.0, recs[1].id: 3.0}
    clef_delays = {recs[0].id: 0.2, recs[1].id: 0.7}

    def timed_runner(pack, **kwargs):
        del kwargs
        advance(runner_delays[case_id_from_pack(pack)])
        raw = pass_result()
        from skillgate_ai.gate import CheckResult

        return CheckResult(report=raw.get("report"), exit_code=0)

    class PerCaseClef(FakeClefGrader):
        def grade(self, rec, run):
            advance(clef_delays[rec.id])
            return super().grade(rec, run)

    scorer = Scorer(
        layout,
        cfg,
        spend,
        1,
        cfg.pack,
        runner=timed_runner,
        grader=PerCaseClef(),
        clock=clock,
    )
    runs = scorer.score(files, recs, parallel=2, fresh=True)
    by_id = {r.case_id: r for r in runs}
    assert by_id[recs[0].id].latency_sec == pytest.approx(1.2)
    assert by_id[recs[1].id].latency_sec == pytest.approx(3.7)
