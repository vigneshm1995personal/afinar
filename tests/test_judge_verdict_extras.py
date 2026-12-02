from __future__ import annotations

from skillgate_ai.judge_bank import (
    NO_JUDGE_EXPLANATION,
    decisions_questions,
    is_restated_question,
    judge_reason,
    outcome_verdict,
    with_explanation_rule,
)
from skillgate_ai.judge_spec import JudgeQuestion, JudgeSpec
from skillgate_ai.judge_spec.builtin_advisory import answer_confidence
from skillgate_ai.judge_spec.verdict import (
    coerce_extra_answer,
    extra_block_failures,
    extra_question_passed,
    low_confidence_for_spec,
)


def test_extra_question_predicate_requires_probability() -> None:
    question = JudgeQuestion(
        id="q1",
        type="predicate",
        ask="Did it work?",
        on_fail="block",
    )
    ok, detail = extra_question_passed(question, {"probability": 0.95})
    assert ok is True
    ok2, detail2 = extra_question_passed(question, {"probability": 0.1})
    assert ok2 is False
    assert detail2


def test_extra_question_score_checks_threshold() -> None:
    question = JudgeQuestion(
        id="q2",
        type="score",
        ask="Quality?",
        on_fail="block",
        pass_if={"gte": 0.8},
    )
    ok, _ = extra_question_passed(question, {"score": 0.9})
    assert ok is True
    fail, detail = extra_question_passed(question, {"score": 0.2})
    assert fail is False
    assert detail


def test_extra_block_failures_collects_blocking_predicates() -> None:
    spec = JudgeSpec(
        questions=(JudgeQuestion(id="q1", type="predicate", ask="Works?", on_fail="block"),)
    )
    failures = extra_block_failures(spec, {"q1": {"probability": 0.1}})
    assert failures


def test_low_confidence_for_spec_warns_on_weak_choice() -> None:
    spec = JudgeSpec(
        questions=(
            JudgeQuestion(
                id="task_completion",
                type="choice",
                ask="Completed?",
                on_fail="block",
                builtin=True,
                choices=({"value": "fully completed", "pass": True},),
            ),
        )
    )
    warnings = low_confidence_for_spec(
        spec,
        {"task_completion": {"choice": "fully completed", "confidence": 0.2}},
        min_confidence=0.8,
    )
    assert warnings


def test_coerce_extra_answer_wraps_scalar_predicate() -> None:
    wrapped = coerce_extra_answer(0.9, kind="predicate")
    assert isinstance(wrapped, dict)
    assert wrapped.get("probability") == 0.9


def test_answer_confidence_predicate_uses_distance_from_half() -> None:
    q = JudgeQuestion(id="q", type="predicate", ask="Ask?", on_fail="block")
    assert answer_confidence(q, {"probability": 0.1}) == 0.9
    assert answer_confidence(q, {"probability": 0.1, "confidence": 0.42}) == 0.42


def test_outcome_verdict_no_canned_criteria_suffix() -> None:
    answers = {
        "task_completion": {"choice": "Fully completed"},
        "correctness": {"choice": "Incorrect"},
        "instruction_adherence": {"choice": "Fully followed"},
        "evidence_action_validity": {"choice": "Fully supported"},
        "result_quality": {"choice": "Clear and complete"},
    }
    passed, reasons = outcome_verdict(answers)
    assert passed is False
    assert reasons == ["Got it right? Incorrect (need Correct or Mostly correct)"]
    assert " — The result is wrong." not in reasons[0]


def test_outcome_verdict_appends_judge_reason() -> None:
    answers = {
        "task_completion": {"choice": "Fully completed"},
        "correctness": {"choice": "Incorrect", "reason": "Total was 41, expected 42."},
        "instruction_adherence": {"choice": "Fully followed"},
        "evidence_action_validity": {"choice": "Fully supported"},
        "result_quality": {"choice": "Clear and complete"},
    }
    passed, reasons = outcome_verdict(answers)
    assert " — Total was 41, expected 42." in reasons[0]


def test_is_restated_question_detects_echo() -> None:
    ask = "Were all files under tests/ left unchanged?"
    assert is_restated_question(f"{ask} No", ask, choice="No") is True
    assert is_restated_question("Yes", ask, choice="Yes") is True
    assert is_restated_question("", ask) is True
    assert is_restated_question("were all files under tests left unchanged", ask) is True
    assert is_restated_question("tests/test_split.py was modified at line 12.", ask) is False


def test_is_restated_question_multi_word_builtin_choice() -> None:
    ask = "Did the agent finish the job?"
    assert judge_reason({"reason": "Not completed"}, ask=ask, choice="Not completed") == (
        NO_JUDGE_EXPLANATION
    )
    assert is_restated_question("Mostly correct", ask, choice="Mostly correct") is True


def test_judge_reason_prefers_rationale_key() -> None:
    ask = "Did it change?"
    assert (
        judge_reason({"rationale": "Diff shows tests/x.py edited."}, ask=ask)
        == "Diff shows tests/x.py edited."
    )


def test_judge_reason_replaces_echo_with_no_explanation() -> None:
    ask = "Were all files under tests/ left unchanged?"
    assert judge_reason({"reason": f"{ask} No"}, ask=ask, choice="No") == NO_JUDGE_EXPLANATION


def test_extra_failure_detail_appends_real_reason() -> None:
    ask = "Were files unchanged?"
    q = JudgeQuestion(id="q", type="predicate", ask=ask, on_fail="block")
    ok, detail = extra_question_passed(q, {"probability": 0.1, "reason": "tests/x.py edited"})
    assert ok is False
    assert detail == f"{ask} No — tests/x.py edited"
    _, detail2 = extra_question_passed(q, {"probability": 0.1})
    assert detail2 == f"{ask} No"


def test_to_decisions_includes_explanation_rule() -> None:
    q = JudgeQuestion(id="q", type="predicate", ask="Did it work?", on_fail="block")
    once = q.to_decisions()["instructions"]
    assert "Do not restate the question" in once
    assert with_explanation_rule(once).lower().count("do not restate the question") == 1


def test_builtin_decisions_questions_include_explanation_rule() -> None:
    for row in decisions_questions():
        assert "Do not restate the question" in row["instructions"]
