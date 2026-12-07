# ruff: noqa: E501
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from optimize_build_util import build_cfg
from optimize_fakes import FakeClefGrader, FakeOptimizerAgent, FakeRunner, fail_result, pass_result
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize import clef_grade
from skillgate_ai.optimize import run as run_mod
from skillgate_ai.optimize.cases import CaseRecord, records_from_pack, split_cases
from skillgate_ai.optimize.clef_grade import (
    DEFAULT_SECOND_JUDGE,
    ClefGrader,
    SecondJudgeSpec,
    openrouter_provider_pin,
    parse_second_judge,
)
from skillgate_ai.optimize.models import default_llm_config
from skillgate_ai.optimize.run import run_optimize
from skillgate_ai.optimize.scoring import CLEF_ERROR_REASON

EXPANDED = Path(__file__).resolve().parent / "fixtures" / "optimize" / "expanded" / "payroll-prep"


def _split():
    expanded, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(expanded, pack, roles, kinds=kinds, origin="authored")
    return expanded, split_cases(records, holdout=0.3, seed=0)


def _pass_script(split, runs: int) -> dict:
    script: dict = {}
    for rec in split.train + split.held_out:
        for i in range(runs):
            script[("*", rec.id, i)] = pass_result()
    return script


def _cfg(tmp_path, **extra):
    return build_cfg(
        EXPANDED,
        {
            "cache": False,
            "out": str(tmp_path / "out"),
            "runs": 2,
            "budget_usd": 50,
            "harness": "claude",
            "agent_model": "claude-opus-5-5",
            "optimizer_model": "claude:claude-sonnet-5-5",
            **extra,
        },
    )


def test_default_second_judge_is_openrouter_clef() -> None:
    assert parse_second_judge(DEFAULT_SECOND_JUDGE) == SecondJudgeSpec(
        "openrouter", "cloudflare/clef"
    )
    cfg = build_cfg(EXPANDED, {"dry_run": True, "budget_usd": 50, "out": "/tmp/x"})
    assert cfg.second_judge.label == "openrouter:cloudflare/clef"


def test_parse_second_judge_direct_clef_ids() -> None:
    assert parse_second_judge("clef") == SecondJudgeSpec("clef", "clef")
    assert parse_second_judge("clef-flash") == SecondJudgeSpec("clef", "clef-flash")
    assert parse_second_judge("openrouter:cloudflare/clef-flash") == SecondJudgeSpec(
        "openrouter", "cloudflare/clef-flash"
    )


def test_parse_second_judge_rejects_none_and_unknown() -> None:
    for raw in ("none", "claude:x"):
        with pytest.raises(SkillGateError) as exc:
            parse_second_judge(raw)
        assert exc.value.exit_code == 2


def test_openrouter_provider_pin_zdr_cloudflare_no_fallbacks() -> None:
    assert openrouter_provider_pin() == {
        "zdr": True,
        "only": ["Cloudflare"],
        "allow_fallbacks": False,
    }


def test_openrouter_backend_uses_pin() -> None:
    llm = replace(default_llm_config(), jev_api_key="test-key")
    grader = ClefGrader(parse_second_judge(DEFAULT_SECOND_JUDGE), llm)
    backend = grader._build().backend
    from skillgate_ai.judge_providers.jev import OPENROUTER_DECISIONS_URL

    assert backend.extra_body == {"provider": openrouter_provider_pin()}
    assert backend.require_provider == "Cloudflare"
    assert backend.base_url == OPENROUTER_DECISIONS_URL


def test_missing_openrouter_key_exit_2() -> None:
    grader = ClefGrader(parse_second_judge(DEFAULT_SECOND_JUDGE), default_llm_config())
    with pytest.raises(SkillGateError) as exc:
        grader.probe()
    assert exc.value.exit_code == 2
    assert "JEV_API_KEY" in str(exc.value)


def test_missing_cloudflare_creds_exit_2() -> None:
    grader = ClefGrader(parse_second_judge("clef"), default_llm_config())
    with pytest.raises(SkillGateError) as exc:
        grader.probe()
    assert exc.value.exit_code == 2


def test_grade_uses_reported_cost() -> None:
    rec = SimpleNamespace(
        id="c1", case=SimpleNamespace(prompt="p", pass_rubric="", golden=None), files={}
    )
    run = SimpleNamespace(run_index=0, outputs=[])
    judge = MagicMock()
    judge.judge.return_value = {
        "status": "completed",
        "passed": True,
        "reasons": [],
        "usage": {"cost_usd": 0.002, "tokens_in": 5000, "tokens_out": 10},
    }
    llm = replace(default_llm_config(), jev_api_key="k")
    g = ClefGrader(parse_second_judge(DEFAULT_SECOND_JUDGE), llm, judge=judge)
    v = g.grade(rec, run)
    assert v.usd == 0.002
    assert v.tokens == 5010
    assert v.passed is True


def test_grade_estimates_cost_without_usage() -> None:
    rec = SimpleNamespace(
        id="c1", case=SimpleNamespace(prompt="p", pass_rubric=None, golden=None), files={}
    )
    run = SimpleNamespace(run_index=0, outputs=[])
    judge = MagicMock()
    judge.judge.return_value = {"status": "completed", "passed": True, "reasons": []}
    llm = replace(default_llm_config(), jev_api_key="k")
    g = ClefGrader(parse_second_judge(DEFAULT_SECOND_JUDGE), llm, judge=judge)
    v = g.grade(rec, run)
    assert v.usd == pytest.approx(6000 * 0.24 / 1e6)


def test_grade_non_completed_or_raise_is_errored_fail() -> None:
    rec = SimpleNamespace(
        id="c1", case=SimpleNamespace(prompt="p", pass_rubric=None, golden=None), files={}
    )
    run = SimpleNamespace(run_index=0, outputs=[])
    judge_err = MagicMock()
    judge_err.judge.return_value = {"status": "errored", "reasons": ["x"]}
    llm = replace(default_llm_config(), jev_api_key="k")
    g1 = ClefGrader(parse_second_judge(DEFAULT_SECOND_JUDGE), llm, judge=judge_err)
    v1 = g1.grade(rec, run)
    assert v1.passed is False and v1.errored is True

    judge_raise = MagicMock()
    judge_raise.judge.side_effect = RuntimeError("boom")
    g2 = ClefGrader(parse_second_judge(DEFAULT_SECOND_JUDGE), llm, judge=judge_raise)
    v2 = g2.grade(rec, run)
    assert v2.passed is False and v2.errored is True


def test_repeat_needs_both_graders(tmp_path) -> None:
    _, split = _split()
    outcome = run_optimize(
        _cfg(tmp_path),
        runner=FakeRunner(script=_pass_script(split, 2)),
        agent=FakeOptimizerAgent(),
    )
    report = outcome.report
    assert report is not None
    assert report["result"] == "pass"
    for m in report["models"]:
        if m.get("skipped_reason"):
            continue
        for case in m["cases"]:
            for rep in case["repeats"]:
                assert rep["jev_passed"] is True
                assert rep["clef_passed"] is True


def test_clef_fail_fails_repeat_even_if_jev_passes(tmp_path) -> None:
    _, split = _split()
    train_id = split.train[0].id
    grader = FakeClefGrader(script={(train_id, 0): False})
    runner = FakeRunner(script=_pass_script(split, 2))
    outcome = run_optimize(
        _cfg(tmp_path),
        runner=runner,
        agent=FakeOptimizerAgent(),
        grader=grader,
    )
    report = outcome.report
    assert report is not None
    baseline = report["baseline"]
    case = next(c for c in baseline["cases"] if c["case_id"] == train_id)
    rep0 = next(r for r in case["repeats"] if r["run_index"] == 0)
    assert rep0["passed"] is False
    assert rep0["jev_passed"] is True
    assert rep0["clef_passed"] is False
    assert rep0["errored"] is False
    assert runner.calls >= 1


def test_clef_fail_on_held_out_fails_session(tmp_path) -> None:
    _, split = _split()
    script = {(held.id, r): False for held in split.held_out for r in (0, 1)}
    grader = FakeClefGrader(script=script)
    agent = FakeOptimizerAgent()
    outcome = run_optimize(
        _cfg(tmp_path),
        runner=FakeRunner(script=_pass_script(split, 2)),
        agent=agent,
        grader=grader,
    )
    report = outcome.report
    assert report is not None
    assert report["result"] == "fail"
    assert report["stopped_reason"] == "held_out_only_failures"
    assert agent.calls == 0


def test_clef_skipped_when_check_failed(tmp_path) -> None:
    _, split = _split()
    fail_id = split.train[0].id
    script = _pass_script(split, 2)
    script[("*", fail_id, 0)] = fail_result()
    grader = FakeClefGrader()
    outcome = run_optimize(
        _cfg(tmp_path),
        runner=FakeRunner(script=script),
        agent=FakeOptimizerAgent(),
        grader=grader,
    )
    report = outcome.report
    assert not any(c[0] == fail_id and c[1] == 0 for c in grader.calls)
    assert report is not None
    case = next(c for c in report["baseline"]["cases"] if c["case_id"] == fail_id)
    rep0 = next(r for r in case["repeats"] if r["run_index"] == 0)
    assert rep0["clef_passed"] is None
    assert rep0["clef_cost_usd"] == 0


def test_clef_grades_every_repeat_all_models(tmp_path) -> None:
    _, split = _split()
    n_cases = len(split.train) + len(split.held_out)
    cfg = _cfg(tmp_path, model_ladder="claude:claude-haiku-5-5,claude:claude-sonnet-5-5")
    final_runs = cfg.final_runs
    grader = FakeClefGrader()
    run_optimize(
        cfg,
        runner=FakeRunner(
            script=_pass_script(split, 2),
            model_script={
                ("claude:claude-opus-5-5", "*", "*"): pass_result(),
                ("claude:claude-haiku-5-5", "*", "*"): pass_result(),
                ("claude:claude-sonnet-5-5", "*", "*"): pass_result(),
            },
        ),
        agent=FakeOptimizerAgent(),
        grader=grader,
    )
    model_rungs = 1 + len(cfg.model_list)
    expected = n_cases * (1 + final_runs) * model_rungs
    assert len(grader.calls) == expected
    seen_ids = {c[0] for c in grader.calls}
    expected = {r.id for r in split.train + split.held_out}
    assert expected <= seen_ids


def test_clef_cost_in_spend_and_repeat(tmp_path) -> None:
    _, split = _split()
    grader = FakeClefGrader(usd=0.001, tokens=100)
    outcome = run_optimize(
        _cfg(tmp_path),
        runner=FakeRunner(script=_pass_script(split, 2)),
        agent=FakeOptimizerAgent(),
        grader=grader,
    )
    report = outcome.report
    assert report is not None
    n_calls = len(grader.calls)
    assert report["spend"]["clef_usd"] == pytest.approx(0.001 * n_calls)
    agent = report["spend"]["agent_usd"]
    assert report["spend"]["spent_usd"] == pytest.approx(agent + report["spend"]["clef_usd"])
    rep = report["baseline"]["cases"][0]["repeats"][0]
    assert rep["cost_usd"] == pytest.approx(0.021)
    assert rep["tokens_total"] == 1600


def test_clef_error_is_errored_and_not_cached(tmp_path) -> None:
    _, split = _split()
    fail_id = split.train[0].id
    script = {(fail_id, 0): "error"}
    grader = FakeClefGrader(script=script)
    from skillgate_ai.optimize.run_cache import cache_path

    cp = cache_path(EXPANDED)
    if cp.is_file():
        cp.unlink()
    cfg = _cfg(tmp_path / "c1", cache=True, model_ladder="claude:claude-opus-5-5")
    runner1 = FakeRunner(script=_pass_script(split, 2))
    run_optimize(cfg, runner=runner1, agent=FakeOptimizerAgent(), grader=grader)
    assert runner1.calls > 0
    out2 = tmp_path / "c2"
    out2.mkdir()
    runner2 = FakeRunner(script=_pass_script(split, 2))
    outcome = run_optimize(
        _cfg(out2, cache=True, model_ladder="claude:claude-opus-5-5"),
        runner=runner2,
        agent=FakeOptimizerAgent(),
        grader=FakeClefGrader(script=script),
    )
    report = outcome.report
    assert report is not None
    case = next(c for c in report["baseline"]["cases"] if c["case_id"] == fail_id)
    rep0 = next(r for r in case["repeats"] if r["run_index"] == 0)
    assert rep0["unscored_reason"] == CLEF_ERROR_REASON
    assert rep0["errored"] is True
    assert runner2.calls >= 1


def test_clef_verdict_reused_from_cache(tmp_path) -> None:
    _, split = _split()
    n_cases = len(split.train) + len(split.held_out)
    from skillgate_ai.optimize.run_cache import cache_path as _cache_path

    cp = _cache_path(EXPANDED)
    if cp.is_file():
        cp.unlink()
    grader = FakeClefGrader()
    cache_opts = {
        "cache": True,
        "model_ladder": "claude:claude-opus-5-5",
        "out": str(tmp_path / "o1"),
    }
    run_optimize(
        _cfg(tmp_path, **cache_opts),
        runner=FakeRunner(script=_pass_script(split, 2)),
        agent=FakeOptimizerAgent(),
        grader=grader,
    )
    calls_first = len(grader.calls)
    assert calls_first > 0
    grader2 = FakeClefGrader()
    runner2 = FakeRunner(script=_pass_script(split, 2))
    run_optimize(
        _cfg(tmp_path, cache=True, model_ladder="claude:claude-opus-5-5", out=str(tmp_path / "o2")),
        runner=runner2,
        agent=FakeOptimizerAgent(),
        grader=grader2,
    )
    assert runner2.calls >= n_cases * 2
    assert len(grader2.calls) <= len(grader.calls)


def test_missing_key_aborts_before_any_run(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(run_mod, "make_clef_grader", clef_grade.make_clef_grader)
    runner = FakeRunner(script={})
    with pytest.raises(SkillGateError) as exc:
        run_optimize(_cfg(tmp_path), runner=runner, agent=FakeOptimizerAgent())
    assert exc.value.exit_code == 2
    assert runner.calls == 0


def test_clef_receives_trajectory_and_transcript_tail() -> None:
    from unittest.mock import MagicMock

    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.scoring import CaseRun

    rec = CaseRecord(
        "c1",
        "payroll-prep",
        "guard",
        "authored",
        "c1",
        "train",
        SimpleNamespace(prompt="p", pass_rubric="r", golden=None),
        {},
        kind="normal",
    )
    run = CaseRun(
        case_id="c1",
        run_index=0,
        passed=True,
        det_passed=True,
        errored=False,
        failures=(),
        judge_reasons=(),
        outputs=(),
        transcript_tail="TAIL",
        tokens_in=0,
        tokens_out=0,
        tokens_total=0,
        agent_cost_usd=0.0,
        judge_cost_usd=0.0,
        latency_sec=0.0,
        model=None,
        trajectory={"commands": [{"kind": "tool.read"}]},
    )
    judge = MagicMock()
    judge.judge.return_value = {"status": "completed", "passed": True}
    llm = default_llm_config()
    g = ClefGrader(parse_second_judge(DEFAULT_SECOND_JUDGE), llm, judge=judge)
    g.grade(rec, run)
    assert judge.judge.call_args.args[2] == "TAIL"
    assert judge.judge.call_args.kwargs["agent_trajectory"] == run.trajectory


def test_clef_gets_case_spec_with_reasoning_questions(tmp_path) -> None:
    from unittest.mock import MagicMock

    from skillgate_ai.judge_spec.model import CHECK_CELL_ORDER
    from skillgate_ai.optimize.reasoning import (
        apply_reasoning_questions,
    )
    from skillgate_ai.optimize.scoring import CaseRun

    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    recs, _ = apply_reasoning_questions(records, enabled=True)
    rec = recs[0]
    run = CaseRun(
        case_id=rec.id,
        run_index=0,
        passed=True,
        det_passed=True,
        errored=False,
        failures=(),
        judge_reasons=(),
        outputs=(),
        transcript_tail="",
        tokens_in=0,
        tokens_out=0,
        tokens_total=0,
        agent_cost_usd=0.0,
        judge_cost_usd=0.0,
        latency_sec=0.0,
        model=None,
    )
    judge = MagicMock()
    judge.judge.return_value = {"status": "completed", "passed": True}
    g = ClefGrader(parse_second_judge(DEFAULT_SECOND_JUDGE), default_llm_config(), judge=judge)
    g.grade(rec, run)
    spec = judge.judge.call_args.kwargs["spec"]
    ids = {e.id for e in spec.extras}
    assert {"reasoning_1", "reasoning_2"} <= ids
    _ = CHECK_CELL_ORDER

    bare = CaseRecord(
        "x",
        "payroll-prep",
        "guard",
        "authored",
        "x",
        "train",
        records[0].case.model_copy(update={"judge": None}),
        {},
        kind="normal",
    )
    judge2 = MagicMock()
    judge2.judge.return_value = {"status": "completed", "passed": True}
    ClefGrader(parse_second_judge(DEFAULT_SECOND_JUDGE), default_llm_config(), judge=judge2).grade(
        bare,
        run,
    )
    assert "spec" not in judge2.judge.call_args.kwargs


def test_clef_reasoning_failure_fails_even_if_output_passes() -> None:
    from unittest.mock import MagicMock

    from skillgate_ai.optimize.scoring import CaseRun

    exp, pack, roles, kinds = _expanded_sidecar()
    rec = records_from_pack(exp, pack, roles, kinds=kinds)[0]
    run = CaseRun(
        case_id=rec.id,
        run_index=0,
        passed=True,
        det_passed=True,
        errored=False,
        failures=(),
        judge_reasons=(),
        outputs=(),
        transcript_tail="",
        tokens_in=0,
        tokens_out=0,
        tokens_total=0,
        agent_cost_usd=0.0,
        judge_cost_usd=0.0,
        latency_sec=0.0,
        model=None,
    )
    judge = MagicMock()
    judge.judge.return_value = {
        "status": "completed",
        "passed": True,
        "extra_failures": ["x"],
        "extra_failure_ids": {"reasoning_2": "x"},
        "questions": {"reasoning_1": {}, "reasoning_2": {}},
    }
    g = ClefGrader(parse_second_judge(DEFAULT_SECOND_JUDGE), default_llm_config(), judge=judge)
    v = g.grade(rec, run)
    assert v.passed is False and v.errored is False
    row = next(r for r in v.reasoning if r.get("id") == "reasoning_2")
    assert row.get("clef_passed") is False


def test_clef_pin_and_zdr_unchanged() -> None:
    pin = openrouter_provider_pin()
    assert pin == {"zdr": True, "only": ["Cloudflare"], "allow_fallbacks": False}
    llm = replace(default_llm_config(), jev_api_key="test-key")
    g = ClefGrader(parse_second_judge(DEFAULT_SECOND_JUDGE), llm)
    g.probe()
    backend = g._judge.backend
    assert backend.extra_body == {"provider": pin}
    assert getattr(backend, "require_provider", None) == "Cloudflare"
    assert backend.model == "cloudflare/clef"
