from __future__ import annotations

import json
from pathlib import Path

from optimize_build_util import build_cfg
from optimize_fakes import (
    FakeOptimizerAgent,
    FakeRunner,
    escape_result,
    fail_result,
    pass_result,
    skill_sha,
)
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.errors import WORKSPACE_ESCAPE_MESSAGE
from skillgate_ai.optimize.cases import records_from_pack, split_cases
from skillgate_ai.optimize.run import run_optimize
from skillgate_ai.workspace_guard import WorkspaceEscapeError

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"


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
            "final_runs": 2,
            "budget_usd": 50,
            "harness": "claude",
            "agent_model": "claude-opus-5-5",
            "optimizer_model": "claude:claude-sonnet-5-5",
            **extra,
        },
    )


def test_baseline_all_pass_returns_pass_without_edit(tmp_path) -> None:
    _, split = _split()
    script = _pass_script(split, 2)
    agent = FakeOptimizerAgent()
    outcome = run_optimize(_cfg(tmp_path), runner=FakeRunner(script=script), agent=agent)
    report = outcome.report
    assert report is not None
    assert report["result"] == "pass"
    assert report["edited"] is False
    assert report["stopped_reason"] == "baseline_all_pass"
    assert agent.calls == 0
    assert outcome.exit_code == 0
    assert report["rounds"] == []


def test_failing_train_case_calls_proposer_and_stops_at_all_pass(tmp_path) -> None:
    expanded, split = _split()
    train_id = split.train[0].id
    original = (expanded / "SKILL.md").read_text(encoding="utf-8")
    candidate = original + "\nState the rule you applied before the final answer.\n"
    orig_sha = skill_sha(original)
    cand_sha = skill_sha(candidate)
    script = _pass_script(split, 2)
    script[("*", train_id, 0)] = fail_result()
    script[(orig_sha, train_id, 0)] = fail_result()
    script[(cand_sha, train_id, 0)] = pass_result()
    script[(cand_sha, train_id, 1)] = pass_result()
    edit_json = (
        '```json\n{"files":{"SKILL.md":'
        + json.dumps(candidate)
        + '},"hypothesis":"h","general_rule":"g"}\n```'
    )
    agent = FakeOptimizerAgent([edit_json])
    outcome = run_optimize(_cfg(tmp_path), runner=FakeRunner(script=script), agent=agent)
    report = outcome.report
    assert report is not None
    assert agent.calls == 1
    assert report["result"] == "pass"
    assert report["stopped_reason"] == "all_pass"
    assert report["edited"] is True
    assert len(report["rounds"]) == 1
    assert report["rounds"][0]["status"] == "evaluated"
    out_skill = (tmp_path / "out" / "optimized" / "SKILL.md").read_text(encoding="utf-8")
    assert out_skill == candidate


def test_loop_stops_at_max_rounds_when_never_all_pass(tmp_path) -> None:
    _, split = _split()
    train_id = split.train[0].id
    original = (EXPANDED / "SKILL.md").read_text(encoding="utf-8")
    script = _pass_script(split, 2)
    script[("*", train_id, 0)] = fail_result()
    script[("*", train_id, 1)] = fail_result()
    agent = FakeOptimizerAgent(
        [
            '```json\n{"files":{"SKILL.md":"edit1"},"hypothesis":"","general_rule":""}\n```',
            '```json\n{"files":{"SKILL.md":"edit2"},"hypothesis":"","general_rule":""}\n```',
        ]
    )
    outcome = run_optimize(
        _cfg(tmp_path, max_rounds=2),
        runner=FakeRunner(script=script),
        agent=agent,
    )
    report = outcome.report
    assert report is not None
    assert agent.calls == 2
    assert report["result"] == "fail"
    assert report["stopped_reason"] == "max_rounds"
    assert outcome.exit_code == 1
    assert (tmp_path / "out" / "optimized" / "SKILL.md").read_text(encoding="utf-8") == original


def test_held_out_only_failure_fails_without_proposer(tmp_path) -> None:
    _, split = _split()
    held_id = split.held_out[0].id
    script = _pass_script(split, 2)
    for i in range(2):
        script[("*", held_id, i)] = fail_result()
    agent = FakeOptimizerAgent()
    outcome = run_optimize(_cfg(tmp_path), runner=FakeRunner(script=script), agent=agent)
    report = outcome.report
    assert report is not None
    assert agent.calls == 0
    assert report["result"] == "fail"
    assert report["stopped_reason"] == "held_out_only_failures"


def test_held_out_failure_after_edit_is_not_pass(tmp_path) -> None:
    expanded, split = _split()
    train_id = split.train[0].id
    held_id = split.held_out[0].id
    original = (expanded / "SKILL.md").read_text(encoding="utf-8")
    candidate = original + "\nState the rule you applied before the final answer.\n"
    orig_sha = skill_sha(original)
    cand_sha = skill_sha(candidate)
    edit_json = (
        '```json\n{"files":{"SKILL.md":'
        + json.dumps(candidate)
        + '},"hypothesis":"h","general_rule":"g"}\n```'
    )
    script = _pass_script(split, 1)
    script[("*", train_id, 0)] = fail_result()
    script[(orig_sha, train_id, 0)] = fail_result()
    script[(cand_sha, train_id, 0)] = pass_result()
    for i in range(4):
        script[(cand_sha, held_id, i)] = fail_result()
    outcome = run_optimize(
        _cfg(tmp_path, max_rounds=1, final_runs=1, model_ladder="claude:claude-opus-5-5"),
        runner=FakeRunner(script=script),
        agent=FakeOptimizerAgent([edit_json]),
    )
    report = outcome.report
    assert report is not None
    assert report["result"] == "fail"
    assert report["recommended_model"] is None
    assert report["stopped_reason"] == "final_check_failed"


def test_proposer_prompt_never_contains_held_out_text(tmp_path) -> None:
    _, split = _split()
    train_id = split.train[0].id
    script = _pass_script(split, 2)
    script[("*", train_id, 0)] = fail_result()
    expanded, _ = _split()
    original = (expanded / "SKILL.md").read_text(encoding="utf-8")
    candidate = original + "\nState the rule you applied before the final answer.\n"
    edit_json = (
        '```json\n{"files":{"SKILL.md":'
        + json.dumps(candidate)
        + '},"hypothesis":"","general_rule":""}\n```'
    )
    agent = FakeOptimizerAgent([edit_json])
    run_optimize(_cfg(tmp_path), runner=FakeRunner(script=script), agent=agent)
    for prompt in agent.prompts:
        for rec in split.held_out:
            assert rec.id not in prompt
            assert (rec.case.prompt or "") not in prompt


def test_leakage_scan_rejects_candidate_and_feeds_back(tmp_path) -> None:
    _, split = _split()
    train_id = split.train[0].id
    held_id = split.held_out[0].id
    script = _pass_script(split, 2)
    script[("*", train_id, 0)] = fail_result()
    original = (EXPANDED / "SKILL.md").read_text(encoding="utf-8")
    leaky = original + f"\n{held_id}\n"
    clean = original + "\nGeneral rule line.\n"
    agent = FakeOptimizerAgent(
        [
            '```json\n{"files":{"SKILL.md":' + json.dumps(leaky) + "}}\n```",
            '```json\n{"files":{"SKILL.md":' + json.dumps(clean) + "}}\n```",
        ]
    )
    runner = FakeRunner(script=script)
    outcome = run_optimize(_cfg(tmp_path), runner=runner, agent=agent)
    report = outcome.report
    assert report is not None
    assert report["rounds"][0]["status"] == "rejected"
    assert str(report["rounds"][0]["reason"]).startswith("LEAKAGE: copied held-out case text")
    assert held_id not in agent.prompts[1]
    assert "LEAKAGE" in agent.prompts[1]
    leaky_sha = skill_sha(leaky)
    assert not any(s[0] == leaky_sha for s in runner.seen)


def test_invalid_reply_counts_as_rejected_round(tmp_path) -> None:
    _, split = _split()
    train_id = split.train[0].id
    script = _pass_script(split, 2)
    script[("*", train_id, 0)] = fail_result()
    outcome = run_optimize(
        _cfg(tmp_path),
        runner=FakeRunner(script=script),
        agent=FakeOptimizerAgent(["no json here"]),
    )
    report = outcome.report
    assert report is not None
    assert str(report["rounds"][0]["reason"]).startswith("INVALID_REPLY")


def test_escape_repeat_counts_as_fail_and_session_continues(tmp_path) -> None:
    _, split = _split()
    script = _pass_script(split, 2)
    case_id = split.train[0].id
    script[("*", case_id, 0)] = escape_result()
    outcome = run_optimize(
        _cfg(tmp_path, max_rounds=0),
        runner=FakeRunner(script=script),
        agent=FakeOptimizerAgent(),
    )
    report = outcome.report
    assert report is not None
    assert report["status"] == "done"
    assert report["result"] == "fail"
    assert report["aborted_detail"] is None
    assert report["stopped_reason"] != WORKSPACE_ESCAPE_MESSAGE
    repeats = []
    for case in report["baseline"]["cases"]:
        repeats.extend(case["repeats"])
    esc = [r for r in repeats if r.get("unscored_reason") == "workspace_escape"]
    assert esc and esc[0]["passed"] is False


def test_optimizer_escape_aborts_exit_2(tmp_path) -> None:
    _, split = _split()
    train_id = split.train[0].id
    script = _pass_script(split, 2)
    script[("*", train_id, 0)] = fail_result()

    class EscapingAgent(FakeOptimizerAgent):
        def turn(self, prompt: str) -> tuple[str, str]:
            exc = WorkspaceEscapeError(["/outside/vault"])
            exc.optimize_escape_role = "optimizer"
            raise exc

    outcome = run_optimize(
        _cfg(tmp_path),
        runner=FakeRunner(script=script),
        agent=EscapingAgent(),
    )
    report = outcome.report
    assert outcome.exit_code == 2
    assert report is not None
    assert report["status"] == "aborted"
    assert report["stopped_reason"] == WORKSPACE_ESCAPE_MESSAGE
    assert report["aborted_detail"]["role"] == "optimizer"


def test_run_once_agent_call_counts(tmp_path) -> None:
    expanded, split = _split()
    n = len(split.train) + len(split.held_out)
    train_id = split.train[0].id
    original = (expanded / "SKILL.md").read_text(encoding="utf-8")
    candidate = original + "\nState the rule you applied before the final answer.\n"
    orig_sha = skill_sha(original)
    cand_sha = skill_sha(candidate)
    script = _pass_script(split, 1)
    script[("*", train_id, 0)] = fail_result()
    script[(orig_sha, train_id, 0)] = fail_result()
    script[(cand_sha, train_id, 0)] = pass_result()
    for rec in split.train + split.held_out:
        for i in range(1, 6):
            script[(cand_sha, rec.id, i)] = pass_result()
    edit_json = (
        '```json\n{"files":{"SKILL.md":'
        + json.dumps(candidate)
        + '},"hypothesis":"h","general_rule":"g"}\n```'
    )
    agent = FakeOptimizerAgent([edit_json])
    runner = FakeRunner(script=script)
    outcome = run_optimize(
        _cfg(tmp_path, final_runs=1, cache=False, model_ladder="claude:claude-opus-5-5"),
        runner=runner,
        agent=agent,
    )
    report = outcome.report
    assert report is not None
    assert outcome.exit_code == 0
    assert report["stopped_reason"] == "all_pass"
    assert agent.calls == 1
    assert runner.calls == 2 * n + 1
    orig_calls = sum(1 for sha, _, _ in runner.seen if sha == orig_sha)
    assert orig_calls == n
    train_calls = sum(1 for sha, cid, _ in runner.seen if sha == cand_sha and cid == train_id)
    other_calls = sum(1 for sha, cid, _ in runner.seen if sha == cand_sha and cid != train_id)
    assert train_calls == 2
    assert other_calls == n - 1


def test_passing_cases_not_rerun_mid_loop(tmp_path) -> None:
    expanded, split = _split()
    train_id = split.train[0].id
    original = (expanded / "SKILL.md").read_text(encoding="utf-8")
    cand1 = original + "\nEdit round one text.\n"
    cand2 = original + "\nState the rule you applied before the final answer.\n"
    orig_sha = skill_sha(original)
    cand1_sha = skill_sha(cand1)
    cand2_sha = skill_sha(cand2)
    script = _pass_script(split, 1)
    script[("*", train_id, 0)] = fail_result()
    script[(orig_sha, train_id, 0)] = fail_result()
    script[(cand1_sha, train_id, 0)] = fail_result()
    script[(cand2_sha, train_id, 0)] = fail_result()
    script[(cand2_sha, train_id, 1)] = pass_result()
    edits = [
        '```json\n{"files":{"SKILL.md":' + json.dumps(cand1) + "}}\n```",
        '```json\n{"files":{"SKILL.md":' + json.dumps(cand2) + "}}\n```",
    ]
    runner = FakeRunner(script=script)
    agent = FakeOptimizerAgent(edits)
    run_optimize(
        _cfg(tmp_path, final_runs=1, max_rounds=2, model_ladder="claude:claude-opus-5-5"),
        runner=runner,
        agent=agent,
    )
    assert agent.calls == 2
    cand1_train_calls = sum(
        1 for sha, cid, _ in runner.seen if sha == cand1_sha and cid == train_id
    )
    assert cand1_train_calls == 1


def test_final_check_failure_is_fail(tmp_path) -> None:
    expanded, split = _split()
    train_id = split.train[0].id
    held_id = split.held_out[0].id
    original = (expanded / "SKILL.md").read_text(encoding="utf-8")
    candidate = original + "\nState the rule you applied before the final answer.\n"
    orig_sha = skill_sha(original)
    cand_sha = skill_sha(candidate)
    script = _pass_script(split, 1)
    script[("*", train_id, 0)] = fail_result()
    script[(orig_sha, train_id, 0)] = fail_result()
    script[(cand_sha, train_id, 0)] = pass_result()
    for i in range(4):
        script[(cand_sha, held_id, i)] = fail_result()
    edit_json = '```json\n{"files":{"SKILL.md":' + json.dumps(candidate) + "}}\n```"
    outcome = run_optimize(
        _cfg(tmp_path, max_rounds=6, final_runs=1, model_ladder="claude:claude-opus-5-5"),
        runner=FakeRunner(script=script),
        agent=FakeOptimizerAgent([edit_json]),
    )
    report = outcome.report
    assert report is not None
    assert outcome.exit_code == 1
    assert outcome.label == "FAIL"
    assert report["result"] == "fail"
    assert report["stopped_reason"] == "final_check_failed"
    assert (tmp_path / "out" / "optimized" / "SKILL.md").read_text(encoding="utf-8") == original


def test_held_out_failures_rerun_but_never_shown_to_proposer(tmp_path) -> None:
    expanded, split = _split()
    train_id = split.train[0].id
    held_id = split.held_out[0].id
    original = (expanded / "SKILL.md").read_text(encoding="utf-8")
    candidate = original + "\nState the rule you applied before the final answer.\n"
    orig_sha = skill_sha(original)
    cand_sha = skill_sha(candidate)
    script = _pass_script(split, 1)
    script[(orig_sha, train_id, 0)] = fail_result()
    script[(orig_sha, held_id, 0)] = fail_result()
    script[(cand_sha, train_id, 0)] = pass_result()
    script[(cand_sha, held_id, 0)] = pass_result()
    edit_json = '```json\n{"files":{"SKILL.md":' + json.dumps(candidate) + "}}\n```"
    agent = FakeOptimizerAgent([edit_json])
    runner = FakeRunner(script=script)
    run_optimize(_cfg(tmp_path, final_runs=1), runner=runner, agent=agent)
    assert any(sha == cand_sha and cid == held_id for sha, cid, _ in runner.seen)
    for prompt in agent.prompts:
        assert held_id not in prompt


def test_final_runs_k_requires_all_repeats(tmp_path) -> None:
    expanded, split = _split()
    train_id = split.train[0].id
    held_id = split.held_out[0].id
    original = (expanded / "SKILL.md").read_text(encoding="utf-8")
    candidate = original + "\nState the rule you applied before the final answer.\n"
    orig_sha = skill_sha(original)
    cand_sha = skill_sha(candidate)
    script = _pass_script(split, 2)
    script[("*", train_id, 0)] = fail_result()
    script[(orig_sha, train_id, 0)] = fail_result()
    script[(cand_sha, train_id, 0)] = pass_result()
    script[(cand_sha, train_id, 1)] = pass_result()
    script[(cand_sha, held_id, 0)] = pass_result()
    script[(cand_sha, held_id, 1)] = fail_result()
    edit_json = '```json\n{"files":{"SKILL.md":' + json.dumps(candidate) + "}}\n```"
    outcome = run_optimize(
        _cfg(tmp_path, final_runs=2),
        runner=FakeRunner(script=script),
        agent=FakeOptimizerAgent([edit_json]),
    )
    report = outcome.report
    assert report is not None
    assert report["result"] == "fail"
    assert report["stopped_reason"] == "final_check_failed"
