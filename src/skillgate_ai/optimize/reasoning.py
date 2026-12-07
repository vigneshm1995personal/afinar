"""Builtin optimizer reasoning questions (excluded from held-out leak scans)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from skillgate_ai.judge_spec.model import RESERVED_IDS
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.pack_schema import ExtraQuestion, JudgeBlock

DEFAULT_REASONING_MARKER = "<!-- skillgate-default-reasoning -->"


def reasoning_1() -> ExtraQuestion:
    return ExtraQuestion(
        id="reasoning_1",
        type="predicate",
        ask=(
            f"{DEFAULT_REASONING_MARKER}\n"
            "Did the agent state the rule or method it applied before giving the final answer?"
        ),
        on_fail="warn",
    )


def reasoning_2() -> ExtraQuestion:
    return ExtraQuestion(
        id="reasoning_2",
        type="predicate",
        ask=(
            f"{DEFAULT_REASONING_MARKER}\n"
            "Is the final answer consistent with the steps or evidence shown in the transcript?"
        ),
        on_fail="warn",
    )


def is_default_reasoning_question(q: object) -> bool:
    """True for Skill Gate builtin scoring questions (not pack-authored extras)."""
    builtin = getattr(q, "builtin", None)
    if builtin is True:
        return True
    qid = str(getattr(q, "id", "") or "").strip()
    if qid in {"reasoning_1", "reasoning_2"}:
        return True
    if not qid:
        return False
    ask = str(getattr(q, "ask", "") or "")
    if DEFAULT_REASONING_MARKER in ask:
        return True
    return qid in RESERVED_IDS


def apply_reasoning_questions(records: Sequence[CaseRecord]) -> None:
    """Attach default reasoning extras to every case judge block (in-place)."""
    extras = (reasoning_1(), reasoning_2())
    for rec in records:
        case = rec.case
        judge = case.judge
        if judge is None:
            judge = JudgeBlock()
        existing = list(judge.extra_questions or [])
        have = {str(q.id) for q in existing}
        for q in extras:
            if q.id not in have:
                existing.append(q)
        case.judge = judge.model_copy(update={"extra_questions": existing})


def clef_reasoning_spec(rec: CaseRecord) -> list[dict[str, Any]]:
    """Reasoning questions to pass into the second judge payload."""
    judge = getattr(rec.case, "judge", None)
    if judge is None:
        return []
    out: list[dict[str, Any]] = []
    for jq in getattr(judge, "extra_questions", ()) or ():
        if not is_default_reasoning_question(jq):
            continue
        out.append(
            {
                "id": str(jq.id),
                "ask": str(jq.ask or "").replace(DEFAULT_REASONING_MARKER, "").strip(),
            }
        )
    return out
