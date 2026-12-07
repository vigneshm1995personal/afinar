# ruff: noqa: E501
"""Unit and integration tests for optimize bar (pass bar and recommendations)."""

from __future__ import annotations

from pathlib import Path

import pytest
from optimize_build_util import build_cfg
from optimize_fakes import FakeOptimizerAgent, FakeRunner, fail_result, pass_result
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.optimize.bar import ModelResult, all_pass, recommend
from skillgate_ai.optimize.cases import records_from_pack, split_cases
from skillgate_ai.optimize.prices import suggest_cheaper_models
from skillgate_ai.optimize.run import run_optimize
from skillgate_ai.optimize.scoring import CaseRun


def _run(*, case_id: str, run_index: int, passed: bool, errored: bool = False) -> CaseRun:
    return CaseRun(
        case_id=case_id,
        run_index=run_index,
        passed=passed,
        det_passed=passed,
        errored=errored,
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


def test_all_pass_requires_every_repeat() -> None:
    runs = [
        _run(case_id="a", run_index=0, passed=True),
        _run(case_id="a", run_index=1, passed=True),
    ]
    assert all_pass(runs, ["a"], 2) is True
    bad = [
        _run(case_id="a", run_index=0, passed=False),
        _run(case_id="a", run_index=1, passed=True),
    ]
    assert all_pass(bad, ["a"], 2) is False
    assert all_pass(runs, ["a"], 3) is False
    esc = [_run(case_id="a", run_index=0, passed=True, errored=True)]
    assert all_pass(esc, ["a"], 1) is False


def _model(
    label: str, *, all_pass: bool, cost: float | None, role: str = "candidate"
) -> ModelResult:
    return ModelResult(
        label=label,
        harness="claude",
        model=label.split(":")[-1],
        role=role,  # type: ignore[arg-type]
        runs=(),
        all_pass=all_pass,
        cost_usd=cost,
        cost_label="metered",
        tokens_total=0,
        latency_sec_total=0.0,
        latency_sec_median=0.0,
    )


def test_recommend_keeps_picked_when_no_cheaper_passes() -> None:
    picked = _model("claude:opus", all_pass=True, cost=0.10, role="picked")
    fail = _model("claude:haiku", all_pass=False, cost=0.01)
    pricey = _model("claude:sonnet", all_pass=True, cost=0.20)
    rec, saving = recommend([picked, fail, pricey])
    assert rec is picked
    assert saving["usd"] == 0.0
    assert saving["pct"] == 0.0


def test_recommend_none_when_picked_fails() -> None:
    picked = _model("claude:opus", all_pass=False, cost=0.10, role="picked")
    rec, saving = recommend([picked])
    assert rec is None
    assert saving["usd"] is None
    assert saving["pct"] is None


def test_recommend_picks_lowest_cost_not_list_order() -> None:
    picked = _model("claude:opus", all_pass=True, cost=0.10, role="picked")
    sonnet = _model("claude:sonnet", all_pass=True, cost=0.05)
    haiku = _model("claude:haiku", all_pass=True, cost=0.01)
    rec, saving = recommend([picked, sonnet, haiku])
    assert rec is haiku
    assert saving["usd"] == pytest.approx(0.09)
    assert saving["pct"] == pytest.approx(0.9)


def test_recommend_tie_keeps_list_order() -> None:
    picked = _model("claude:opus", all_pass=True, cost=0.10, role="picked")
    a = _model("claude:a", all_pass=True, cost=0.01)
    b = _model("claude:b", all_pass=True, cost=0.01)
    rec, _ = recommend([picked, a, b])
    assert rec is a


# --- integration (spec §4) ---

EXPANDED = Path(__file__).resolve().parent / "fixtures" / "optimize" / "expanded" / "payroll-prep"


def _bar_cfg(tmp_path, **extra):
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


def _all_pass_script(split, runs: int, *, cost: float) -> dict:
    script: dict = {}
    for rec in split.train + split.held_out:
        for i in range(runs):
            script[("*", rec.id, i)] = pass_result(cost=cost)
    return script


def test_cheapest_all_pass_model_recommended_with_saving(tmp_path) -> None:
    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    n_cases = len(split.train) + len(split.held_out)
    script = _all_pass_script(split, 2, cost=0.10)
    model_script = {
        ("claude:claude-opus-5-5", "*", "*"): pass_result(cost=0.10),
        ("claude:claude-haiku-5-5", "*", "*"): pass_result(cost=0.01),
        ("claude-haiku-5-5", "*", 0): pass_result(cost=0.01),
        ("claude-haiku-5-5", "*", 1): fail_result(cost=0.01),
        ("claude-sonnet-5-5", "*", "*"): pass_result(cost=0.05),
    }
    outcome = run_optimize(
        _bar_cfg(
            tmp_path,
            model_ladder="claude:claude-haiku-5-5,claude:claude-sonnet-5-5",
        ),
        runner=FakeRunner(script=script, model_script=model_script),
        agent=FakeOptimizerAgent(),
    )
    report = outcome.report
    assert report is not None
    assert report["recommended_model"] == "claude:claude-haiku-5-5"
    assert report["saving"]["usd"] == pytest.approx(0.18 * n_cases)
    assert report["saving"]["pct"] == pytest.approx(0.18 / (0.10 * 2))


def test_model_failing_any_repeat_not_eligible(tmp_path) -> None:
    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    script = _all_pass_script(split, 2, cost=0.10)
    model_script = {
        ("claude:claude-opus-5-5", "*", "*"): pass_result(cost=0.10),
        ("claude:claude-haiku-5-5", "*", "*"): fail_result(cost=0.01),
        ("claude:claude-sonnet-5-5", "*", "*"): pass_result(cost=0.05),
    }
    outcome = run_optimize(
        _bar_cfg(
            tmp_path,
            model_ladder="claude:claude-haiku-5-5,claude:claude-sonnet-5-5",
        ),
        runner=FakeRunner(script=script, model_script=model_script),
        agent=FakeOptimizerAgent(),
    )
    report = outcome.report
    assert report is not None
    haiku = next(m for m in report["models"] if m["model"] == "claude:claude-haiku-5-5")
    assert haiku["eligible"] is False
    assert report["recommended_model"] == "claude:claude-sonnet-5-5"


def test_cheaper_models_skipped_when_picked_fails(tmp_path) -> None:
    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    fail_id = split.train[0].id
    script = _all_pass_script(split, 2, cost=0.10)
    script[("*", fail_id, 0)] = fail_result()
    script[("*", fail_id, 1)] = fail_result()
    runner = FakeRunner(script=script)
    outcome = run_optimize(
        _bar_cfg(tmp_path, model_ladder="claude:claude-haiku-5-5"),
        runner=runner,
        agent=FakeOptimizerAgent(),
    )
    rep = outcome.report
    assert rep is not None
    skipped = [m for m in rep["models"] if m.get("skipped_reason")]
    assert skipped and all(m["skipped_reason"] == "picked_model_did_not_pass" for m in skipped)
    assert not any((h, m) == ("claude", "claude-haiku-5-5") for h, m in runner.models_seen)


def test_candidate_model_error_is_skipped_not_session_abort(tmp_path) -> None:
    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    script = _all_pass_script(split, 2, cost=0.10)
    model_script = {
        ("claude:claude-opus-5-5", "*", "*"): pass_result(cost=0.10),
        ("claude:claude-haiku-5-5", "*", "*"): 2,
    }
    outcome = run_optimize(
        _bar_cfg(tmp_path, model_ladder="claude:claude-haiku-5-5"),
        runner=FakeRunner(script=script, model_script=model_script),
        agent=FakeOptimizerAgent(),
    )
    report = outcome.report
    assert report is not None
    haiku = next(m for m in report["models"] if m["model"] == "claude:claude-haiku-5-5")
    assert str(haiku.get("skipped_reason", "")).startswith("error:")
    assert report["status"] == "done"
    assert report["result"] == "pass"


def test_suggested_models_used_when_no_ladder(tmp_path) -> None:
    labels = tuple(c.label for c in suggest_cheaper_models("claude", "claude-opus-5-5"))
    assert labels == ("claude-haiku-5-5", "claude-sonnet-5-5")
    outcome = run_optimize(
        _bar_cfg(tmp_path, dry_run=True),
        runner=FakeRunner(),
        agent=FakeOptimizerAgent(),
    )
    plan = outcome.plan
    assert plan is not None
    assert plan["models_source"] == "suggested"


def test_cheaper_model_runs_same_loop(tmp_path) -> None:
    from optimize_fakes import pass_result, skill_sha

    expanded, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(expanded, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    n = len(split.train) + len(split.held_out)
    train_id = split.train[0].id
    original = (expanded / "SKILL.md").read_text(encoding="utf-8")
    candidate = original + "\nState the rule you applied before the final answer.\n"
    haiku_cand = original + "\nHaiku-specific tuning line for cheaper model.\n"
    orig_sha = skill_sha(original)
    cand_sha = skill_sha(candidate)
    haiku_sha = skill_sha(haiku_cand)
    script = {}
    for rec in split.train + split.held_out:
        script[("*", rec.id, 0)] = pass_result()
    script[("*", train_id, 0)] = fail_result()
    script[(orig_sha, train_id, 0)] = fail_result()
    script[(cand_sha, train_id, 0)] = pass_result()
    for rec in split.train + split.held_out:
        for i in range(1, 8):
            script[(cand_sha, rec.id, i)] = pass_result()
    for rec in split.train + split.held_out:
        for i in range(0, 8):
            script[("claude:claude-haiku-5-5", rec.id, i)] = pass_result()
    script[("claude:claude-haiku-5-5", train_id, 0)] = fail_result()
    for i in range(1, 8):
        script[("claude:claude-haiku-5-5", train_id, i)] = pass_result()
        for rec in split.train + split.held_out:
            if rec.id != train_id:
                script[("claude:claude-haiku-5-5", rec.id, i)] = pass_result()
    model_sha = {
        ("claude:claude-haiku-5-5", cand_sha, train_id): fail_result(),
        ("claude:claude-haiku-5-5", haiku_sha, train_id): pass_result(),
    }
    for rec in split.train + split.held_out:
        for _ in range(0, 8):
            model_sha.setdefault(("claude:claude-haiku-5-5", haiku_sha, rec.id), pass_result())
    edit_picked = '```json\n{"files":{"SKILL.md":' + __import__("json").dumps(candidate) + "}}\n```"
    edit_haiku = '```json\n{"files":{"SKILL.md":' + __import__("json").dumps(haiku_cand) + "}}\n```"
    runner = FakeRunner(script=script, model_sha_script=model_sha)
    outcome = run_optimize(
        _bar_cfg(
            tmp_path,
            model_ladder="claude:claude-haiku-5-5",
            cache=False,
            final_runs=1,
        ),
        runner=runner,
        agent=FakeOptimizerAgent([edit_picked, edit_haiku]),
    )
    report = outcome.report
    assert report is not None
    haiku_row = next(m for m in report["models"] if "haiku" in m["model"])
    haiku_calls = [entry for entry in runner.models_seen if entry[1] and "haiku" in str(entry[1])]
    assert len(haiku_calls) >= n
    assert haiku_row["all_pass"] is True
    if haiku_row.get("edited"):
        assert "optimized/models/claude-claude-haiku-5-5/SKILL.md" in report["outputs"]
