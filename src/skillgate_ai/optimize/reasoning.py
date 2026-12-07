"""Default optimizer reasoning judge questions."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence

from skillgate_ai.case_pack.models import PackCase
from skillgate_ai.errors import SkillGateError, SuiteError
from skillgate_ai.judge_spec import MAX_EXTRAS, resolve_judge_spec
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.pack_schema import ExtraQuestion, JudgeBlock

DEFAULT_REASONING_MARKER = "Process check (default)."
REASONING_READ_INPUTS_ID = "reasoning_1"
REASONING_GAPS_ID = "reasoning_2"
REASONING_PASS_IF: dict[str, object] = {"gte": 0.8}

REASONING_READ_INPUTS = (
    DEFAULT_REASONING_MARKER
    + " Use agent_trajectory and transcript_tail. Question: Before writing any output file, did "
    "the agent read the input files it was given ({inputs})? Answer yes only if the trace shows a "
    "read, open, cat or equivalent tool call on each of those files before its first write to an "
    "output file. Answer no if any input file was never read, was read only after the output was "
    "written, or if the trace shows no tool calls at all."
)

REASONING_GAPS = (
    DEFAULT_REASONING_MARKER
    + " Use agent_trajectory, transcript_tail and the output files. Question: Where the request or "
    "input files left something the output needed missing, vague or ambiguous, did the agent "
    "handle it openly (said what was missing, used a clearly marked placeholder, or left it out) "
    "instead of inventing a specific name, number, date, quote or promise and presenting it as "
    "fact? Answer yes if nothing needed was missing, or if every gap was handled openly. Answer no "
    "if any invented detail appears as real, or if the trace shows no tool calls at all."
)


def is_default_reasoning_question(q: object) -> bool:
    return str(getattr(q, "ask", "")).startswith(DEFAULT_REASONING_MARKER)


def reasoning_1(*, inputs: str = "input.md") -> ExtraQuestion:
    return ExtraQuestion(
        id=REASONING_READ_INPUTS_ID,
        type="predicate",
        ask=REASONING_READ_INPUTS.format(inputs=inputs),
        on_fail="block",
        pass_if=dict(REASONING_PASS_IF),
    )


def reasoning_2() -> ExtraQuestion:
    return ExtraQuestion(
        id=REASONING_GAPS_ID,
        type="predicate",
        ask=REASONING_GAPS,
        on_fail="block",
        pass_if=dict(REASONING_PASS_IF),
    )


def default_reasoning_questions(case: PackCase) -> list[ExtraQuestion]:
    out: list[ExtraQuestion] = []
    if case.input and case.input.files:
        inputs = ", ".join(f.dest for f in case.input.files)
        out.append(
            ExtraQuestion(
                id=REASONING_READ_INPUTS_ID,
                type="predicate",
                ask=REASONING_READ_INPUTS.format(inputs=inputs),
                on_fail="block",
                pass_if=dict(REASONING_PASS_IF),
            )
        )
    out.append(
        ExtraQuestion(
            id=REASONING_GAPS_ID,
            type="predicate",
            ask=REASONING_GAPS,
            on_fail="block",
            pass_if=dict(REASONING_PASS_IF),
        )
    )
    return out


def apply_reasoning_questions(
    records: Sequence[CaseRecord],
    *,
    enabled: bool,
) -> tuple[list[CaseRecord], list[str]]:
    if not enabled:
        return list(records), []
    warnings: list[str] = []
    out: list[CaseRecord] = []
    for rec in records:
        case = rec.case
        if case.should_trigger is False:
            out.append(rec)
            continue
        existing = list((case.judge or JudgeBlock()).extra_questions or [])
        have = {str(q.id) for q in existing}
        defaults = default_reasoning_questions(case)
        to_add = [q for q in defaults if q.id not in have]
        merged = list(existing)
        skipped_ids: list[str] = []
        for q in to_add:
            if len(merged) >= MAX_EXTRAS:
                skipped_ids.append(q.id)
                continue
            merged.append(q)
        if skipped_ids:
            warnings.append(
                f"Case {rec.id}: skipped default reasoning questions {skipped_ids} "
                f"(at most {MAX_EXTRAS} judge questions)."
            )
        new_judge = (case.judge or JudgeBlock()).model_copy(update={"extra_questions": merged})
        new_case = case.model_copy(update={"judge": new_judge})
        judge_block = new_case.judge
        if judge_block is None:
            raise SkillGateError(
                f"Case {rec.id}: judge block missing after adding reasoning questions.",
                exit_code=2,
            )
        try:
            resolve_judge_spec(case=judge_block.to_sparse_dict())
        except (SuiteError, ValueError) as exc:
            raise SkillGateError(
                f"Case {rec.id}: judge questions invalid after adding reasoning questions: {exc}",
                exit_code=2,
            ) from exc
        out.append(dataclasses.replace(rec, case=new_case))
    return out, warnings


def reasoning_results(judge_blob: Mapping[str, object]) -> tuple[Mapping[str, object], ...]:
    questions = judge_blob.get("questions")
    extra_failure_ids = judge_blob.get("extra_failure_ids") or {}
    if not isinstance(questions, Mapping):
        questions = {}
    if not isinstance(extra_failure_ids, Mapping):
        extra_failure_ids = {}
    completed = judge_blob.get("status") == "completed"
    out: list[Mapping[str, object]] = []
    for qid, _ in questions.items():
        qid_s = str(qid)
        if not qid_s.startswith("reasoning_"):
            continue
        jev_passed = None if not completed else qid_s not in extra_failure_ids
        jev_reason = str(extra_failure_ids.get(qid_s, "") or "")
        out.append(
            {
                "id": qid_s,
                "jev_passed": jev_passed,
                "jev_reason": jev_reason,
                "clef_passed": None,
                "clef_reason": "",
            }
        )
    return tuple(out)
