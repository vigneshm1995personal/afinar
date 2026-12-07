# ruff: noqa: E501
from __future__ import annotations

import json
from pathlib import Path

from optimize_build_util import build_cfg
from optimize_fakes import (
    FakeClefGrader,
    FakeOptimizerAgent,
    FakeRunner,
    fail_result,
    pass_result,
    reasoning_question_fail_result,
)
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.optimize.cases import records_from_pack, split_cases
from skillgate_ai.optimize.report import render_report_md
from skillgate_ai.optimize.run import run_optimize

EXPANDED = Path(__file__).resolve().parent / "fixtures" / "optimize" / "expanded" / "payroll-prep"

REPORT_KEYS = {
    "schema",
    "skillgate_version",
    "skill",
    "status",
    "result",
    "label",
    "exit_code",
    "edited",
    "stopped_reason",
    "aborted_detail",
    "final_runs",
    "parallel",
    "isolate_mcp",
    "final_check",
    "case_history",
    "runs_executed",
    "picked_model",
    "judge",
    "optimizer",
    "second_judge",
    "split",
    "baseline",
    "rounds",
    "models",
    "recommended_model",
    "saving",
    "spend",
    "cache",
    "warnings",
    "outputs",
}


def _script():
    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    script = {}
    for rec in list(split.train) + list(split.held_out):
        for i in range(2):
            script[("*", rec.id, i)] = pass_result()
    return script


def test_report_json_schema_keys(tmp_path) -> None:
    outcome = run_optimize(
        build_cfg(
            EXPANDED, {"out": str(tmp_path / "o"), "runs": 2, "budget_usd": 50, "cache": False}
        ),
        runner=FakeRunner(script=_script()),
        agent=FakeOptimizerAgent(),
    )
    report = outcome.report
    assert report is not None
    assert set(report.keys()) == REPORT_KEYS


def test_report_per_model_per_case_per_repeat(tmp_path) -> None:
    outcome = run_optimize(
        build_cfg(
            EXPANDED, {"out": str(tmp_path / "o2"), "runs": 2, "budget_usd": 50, "cache": False}
        ),
        runner=FakeRunner(script=_script()),
        agent=FakeOptimizerAgent(),
    )
    report = outcome.report
    assert report is not None
    repeat_keys = {
        "run_index",
        "phase",
        "passed",
        "errored",
        "unscored_reason",
        "jev_reasons",
        "clef_reason",
        "reasoning",
        "cost_usd",
        "tokens_in",
        "tokens_out",
        "tokens_total",
        "latency_sec",
        "jev_passed",
        "clef_passed",
        "clef_cost_usd",
    }
    for m in report["models"]:
        if m.get("skipped_reason"):
            continue
        for case in m["cases"]:
            assert len(case["repeats"]) == 2
            assert set(case["repeats"][0].keys()) == repeat_keys


def test_report_tokens_and_latency_present(tmp_path) -> None:
    outcome = run_optimize(
        build_cfg(
            EXPANDED, {"out": str(tmp_path / "o3"), "runs": 2, "budget_usd": 50, "cache": False}
        ),
        runner=FakeRunner(script=_script()),
        agent=FakeOptimizerAgent(),
    )
    picked = outcome.report["models"][0]
    assert picked["tokens_total"] > 0
    assert picked["latency_sec_total"] >= 0


def test_report_md_sections(tmp_path) -> None:
    outcome = run_optimize(
        build_cfg(
            EXPANDED, {"out": str(tmp_path / "o4"), "runs": 2, "budget_usd": 50, "cache": False}
        ),
        runner=FakeRunner(script=_script()),
        agent=FakeOptimizerAgent(),
    )
    md = render_report_md(outcome.report)
    assert (
        "## Models" in md and "## Cases:" in md and "## Rounds" in md and "Recommended model:" in md
    )


def test_report_marks_escape_repeat(tmp_path) -> None:
    from optimize_fakes import escape_result

    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    script = _script()
    script[("*", split.train[0].id, 0)] = escape_result()
    outcome = run_optimize(
        build_cfg(
            EXPANDED,
            {
                "out": str(tmp_path / "o5"),
                "runs": 2,
                "budget_usd": 50,
                "cache": False,
                "max_rounds": 0,
            },
        ),
        runner=FakeRunner(script=script),
        agent=FakeOptimizerAgent(),
    )
    blob = json.dumps(outcome.report)
    assert "workspace_escape" in blob
    assert "ESC" in render_report_md(outcome.report)


def test_report_has_no_confidence_machinery(tmp_path) -> None:
    outcome = run_optimize(
        build_cfg(
            EXPANDED, {"out": str(tmp_path / "o6"), "runs": 2, "budget_usd": 50, "cache": False}
        ),
        runner=FakeRunner(script=_script()),
        agent=FakeOptimizerAgent(),
    )
    blob = json.dumps(outcome.report)
    for word in ("confidence", "ladder", "noise", "judge2", "held_out_judge"):
        assert word not in blob


def test_report_marks_clef_fail(tmp_path) -> None:
    from optimize_fakes import FakeClefGrader
    from optimize_fixtures_util import _expanded_sidecar

    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    train_id = split.train[0].id
    script = _script()
    grader = FakeClefGrader(script={(train_id, 0): False})
    outcome = run_optimize(
        build_cfg(
            EXPANDED, {"out": str(tmp_path / "clef"), "runs": 2, "budget_usd": 50, "cache": False}
        ),
        runner=FakeRunner(script=script),
        agent=FakeOptimizerAgent(),
        grader=grader,
    )
    assert "CLEF" in render_report_md(outcome.report)


def test_report_baseline_is_original_files_runs(tmp_path) -> None:
    import json

    from optimize_fakes import skill_sha

    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    train_id = split.train[0].id
    original = (exp / "SKILL.md").read_text(encoding="utf-8")
    candidate = original + "\nDouble-check each figure against its source line before replying.\n"
    orig_sha = skill_sha(original)
    cand_sha = skill_sha(candidate)
    script = {}
    for rec in list(split.train) + list(split.held_out):
        for i in range(2):
            script[("*", rec.id, i)] = pass_result()
    script[("*", train_id, 0)] = fail_result()
    script[(orig_sha, train_id, 0)] = fail_result()
    script[(cand_sha, train_id, 0)] = pass_result()
    script[(cand_sha, train_id, 1)] = pass_result()
    edit_json = (
        '```json\n{"files":{"SKILL.md":'
        + json.dumps(candidate)
        + '},"hypothesis":"h","general_rule":"g"}\n```'
    )
    outcome = run_optimize(
        build_cfg(
            EXPANDED,
            {
                "out": str(tmp_path / "bf"),
                "runs": 2,
                "budget_usd": 50,
                "cache": False,
                "harness": "claude",
                "agent_model": "claude-opus-5-5",
            },
        ),
        runner=FakeRunner(script=script),
        agent=FakeOptimizerAgent([edit_json]),
    )
    report = outcome.report
    assert report is not None
    assert report["baseline"]["all_pass"] is False
    assert report["models"][0]["all_pass"] is True


def test_report_round_failing_ids_history_final_and_judges(tmp_path) -> None:
    import json

    from optimize_fakes import skill_sha

    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    train_id = split.train[0].id
    original = (exp / "SKILL.md").read_text(encoding="utf-8")
    candidate = original + "\nDouble-check each figure against its source line before replying.\n"
    orig_sha = skill_sha(original)
    cand_sha = skill_sha(candidate)
    script = {}
    for rec in list(split.train) + list(split.held_out):
        script[("*", rec.id, 0)] = pass_result()
    script[("*", train_id, 0)] = fail_result()
    script[(orig_sha, train_id, 0)] = fail_result()
    script[(cand_sha, train_id, 0)] = pass_result()
    edit_json = (
        '```json\n{"files":{"SKILL.md":'
        + json.dumps(candidate)
        + '},"hypothesis":"h","general_rule":"g"}\n```'
    )
    outcome = run_optimize(
        build_cfg(
            EXPANDED,
            {
                "out": str(tmp_path / "round"),
                "runs": 1,
                "final_runs": 1,
                "budget_usd": 50,
                "cache": False,
                "max_rounds": 1,
            },
        ),
        runner=FakeRunner(script=script),
        agent=FakeOptimizerAgent([edit_json]),
    )
    report = outcome.report
    assert report is not None
    rnd0 = report["rounds"][0]
    assert rnd0["failing_case_ids"] == [train_id]
    assert rnd0["rerun_case_ids"] == [train_id]
    hist = report["case_history"]
    picked = report["picked_model"]
    entries = hist[picked][train_id]
    iters = [e for e in entries if e["phase"] == "iter"]
    finals = [e for e in entries if e["phase"] == "final"]
    assert len(iters) == 2
    assert len(finals) == 1
    fail_iter = next(e for e in iters if not e["passed"])
    pass_iter = iters[-1]
    assert fail_iter["jev_reasons"]
    assert fail_iter["round"] == 0
    assert "clef_reason" in fail_iter
    assert pass_iter["passed"] and pass_iter["round"] == 1
    assert pass_iter["clef_reason"] == "ok"
    assert finals[0]["passed"]
    assert finals[0]["clef_reason"] == "ok"
    rex = report["runs_executed"]
    assert rex["total"] == rex["iteration"] + rex["final"]
    assert report["final_check"] == {
        "ran": True,
        "runs": 1,
        "passed": True,
        "failing_case_ids": [],
    }
    assert rex["old_design_estimate"] == 3 * (len(split.train) + len(split.held_out)) * (1 + 1 + 1)
    md = render_report_md(report)
    for heading in ("## Final check", "## Case history", "## Judge reasons", "## Runs"):
        assert heading in md
    assert f"old_design_estimate={rex['old_design_estimate']}" in md


def test_report_reasoning_results_both_judges(tmp_path) -> None:
    from optimize_fixtures_util import _expanded_sidecar

    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    train_id = split.train[0].id
    script = _script()
    script[("*", train_id, 0)] = reasoning_question_fail_result()
    grader = FakeClefGrader(
        reasoning=({"id": "reasoning_1", "clef_passed": False, "clef_reason": "no read in trace"},)
    )
    outcome = run_optimize(
        build_cfg(
            EXPANDED,
            {
                "out": str(tmp_path / "reason"),
                "runs": 1,
                "budget_usd": 50,
                "cache": False,
                "max_rounds": 0,
            },
        ),
        runner=FakeRunner(script=script),
        agent=FakeOptimizerAgent(),
        grader=grader,
    )
    report = outcome.report
    assert report is not None
    blob = json.dumps(report)
    assert "confidence" not in blob
    row = next(
        rq
        for m in report["models"]
        for case in m.get("cases") or ()
        if case.get("case_id") == train_id
        for rep in case.get("repeats") or ()
        for rq in rep.get("reasoning") or ()
        if rq.get("id") == "reasoning_1"
    )
    assert row["jev_passed"] is False
    assert row["clef_passed"] is False
    md = render_report_md(report)
    assert "reasoning_1 jev=fail clef=fail" in md


def test_failed_final_check_picked_row_is_final_check_runs(tmp_path) -> None:
    from optimize_fakes import fail_result, skill_sha

    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    train_id = split.train[0].id
    held_id = split.held_out[0].id
    original = (exp / "SKILL.md").read_text(encoding="utf-8")
    cand = original + "\nDouble-check each figure against its source line before replying.\n"
    orig_sha = skill_sha(original)
    cand_sha = skill_sha(cand)
    script = {}
    for rec in list(split.train) + list(split.held_out):
        for i in range(2):
            script[("*", rec.id, i)] = pass_result()
    script[("*", train_id, 0)] = fail_result()
    script[("*", train_id, 1)] = fail_result()
    script[(orig_sha, train_id, 0)] = fail_result()
    script[(cand_sha, train_id, 0)] = pass_result()
    script[(cand_sha, held_id, 0)] = fail_result()
    edit_json = (
        '```json\n{"files":{"SKILL.md":'
        + __import__("json").dumps(cand)
        + '},"hypothesis":"","general_rule":""}\n```'
    )
    outcome = run_optimize(
        build_cfg(
            EXPANDED,
            {
                "out": str(tmp_path / "fp"),
                "runs": 2,
                "budget_usd": 50,
                "cache": False,
                "max_rounds": 1,
                "harness": "claude",
                "agent_model": "claude-opus-5-5",
            },
        ),
        runner=FakeRunner(script=script),
        agent=FakeOptimizerAgent([edit_json]),
    )
    report = outcome.report
    assert report is not None
    assert report["result"] == "fail"
    assert report["stopped_reason"] == "final_check_failed"
    assert report["models"][0]["all_pass"] is False
    assert report["models"][0]["cases"] != report["baseline"]["cases"]
