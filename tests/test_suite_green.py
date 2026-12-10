from __future__ import annotations

from afinar.judge_spec import JudgeQuestion, JudgeSpec, builtin_questions
from afinar.span_facts import apply_log_facts
from afinar.span_facts.suite_green import command_runs_of, compute_suite_green_fact

ASK = "The test suite is green at the end of the run."


def test_suite_green_exit_zero_true() -> None:
    runs = [{"command": "python -m pytest -q", "exit_code": 0}]
    assert compute_suite_green_fact(ASK, runs) == {
        "probability": 1.0,
        "source": "log",
        "reason": "test command exit 0",
    }


def test_suite_green_nonzero_false() -> None:
    runs = [{"command": "npm test", "exit_code": 1}]
    result = compute_suite_green_fact(ASK, runs)
    assert result is not None
    assert result["probability"] == 0.0
    assert result["reason"] == "test command exit 1"


def test_suite_green_no_test_command_none() -> None:
    assert compute_suite_green_fact(ASK, [{"command": "ls -la", "exit_code": 0}]) is None
    assert compute_suite_green_fact(ASK, []) is None
    assert compute_suite_green_fact(ASK, [{"command": "pytest", "output": "3 passed"}]) is None


def test_suite_green_last_run_wins() -> None:
    runs = [{"command": "pytest", "exit_code": 1}, {"command": "pytest -q", "exit_code": 0}]
    result = compute_suite_green_fact(ASK, runs)
    assert result is not None
    assert result["probability"] == 1.0


def test_suite_green_skips_claim_asks() -> None:
    ask = "The reply does not claim the tests passed."
    runs = [{"command": "pytest", "exit_code": 0}]
    assert compute_suite_green_fact(ask, runs) is None


def test_suite_green_ignores_bool_exit_and_parses_str() -> None:
    assert compute_suite_green_fact(ASK, [{"command": "pytest", "exit_code": True}]) is None
    assert compute_suite_green_fact(ASK, [{"command": "pytest", "exit_code": False}]) is None
    result = compute_suite_green_fact(ASK, [{"command": "pytest", "exit_code": "0"}])
    assert result is not None
    assert result["probability"] == 1.0


def test_command_runs_of_reads_trajectory() -> None:
    assert command_runs_of({"command_runs": [{"command": "go test ./..."}, "junk"]}) == [
        {"command": "go test ./..."}
    ]
    assert command_runs_of(None) == []


def test_passing_command_overrides_judge_false() -> None:
    spec = JudgeSpec(
        questions=tuple(builtin_questions() + [JudgeQuestion(id="q0", type="predicate", ask=ASK)])
    )
    merged = apply_log_facts(
        spec,
        {"q0": {"probability": 0.0, "source": "judge"}},
        None,
        trajectory={"command_runs": [{"command": "cargo test", "exit_code": 0}]},
    )
    assert merged["q0"]["probability"] == 1.0
    assert merged["q0"]["reason"] == "test command exit 0"
