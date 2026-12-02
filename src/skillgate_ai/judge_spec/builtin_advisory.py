"""Built-in judge advisory rules (confidence floor and case precedence)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from skillgate_ai.judge_bank import (
    ADVISORY_BELOW_FLOOR,
    ADVISORY_CRITERION,
    CHECK_CELL_LABELS,
    CHECK_CELL_ORDER,
    CRITERION_OVERRIDABLE_CELLS,
    NO_JUDGE_EXPLANATION,
    PASS_LOCK,
    canonical_choice,
    extract_choice,
    extract_confidence,
    judge_reason,
)
from skillgate_ai.judge_spec.model import JudgeQuestion, JudgeSpec


@dataclass(frozen=True)
class BuiltinAdvisory:
    key: str
    kind: Literal["below_floor", "criterion"]
    message: str


def answer_confidence(question: JudgeQuestion, answer: Any) -> float | None:
    conf = extract_confidence(answer)
    if conf is not None:
        return conf
    if question.type == "predicate":
        from skillgate_ai.judge_spec.verdict import _extract_probability

        probability = _extract_probability(answer)
        if probability is not None:
            return max(probability, 1.0 - probability)
    return None


def builtin_advisories(
    spec: JudgeSpec,
    answers: Mapping[str, Any] | None,
    *,
    supports_confidence: bool,
    skipped: Sequence[str] | None = None,
) -> dict[str, BuiltinAdvisory]:
    if not supports_confidence:
        return {}
    blob = answers if isinstance(answers, Mapping) else {}
    skipped_ids = {str(item) for item in (skipped or []) if str(item).strip()}
    advisories: dict[str, BuiltinAdvisory] = {}
    for key in CHECK_CELL_ORDER:
        answer = blob.get(key)
        canonical = canonical_choice(key, extract_choice(answer))
        if canonical is None or canonical.strip().lower() in PASS_LOCK[key]:
            continue
        conf = extract_confidence(answer)
        if conf is None or conf < spec.min_confidence:
            continue
        display = canonical or (extract_choice(answer) or "unclear")
        label = CHECK_CELL_LABELS[key]
        if key in CRITERION_OVERRIDABLE_CELLS:
            case_qs = [
                q
                for q in spec.extras
                if q.scope == "case" and q.on_fail == "block" and q.id not in skipped_ids
            ]
            if case_qs:
                from skillgate_ai.judge_spec.verdict import extra_question_passed

                all_passed = all(extra_question_passed(q, blob.get(q.id))[0] for q in case_qs)
                confidences = [answer_confidence(q, blob.get(q.id)) for q in case_qs]
                if all_passed and confidences and all(item is not None for item in confidences):
                    other = min(c for c in confidences if c is not None)
                    if other > conf:
                        weakest = min(
                            case_qs,
                            key=lambda q: answer_confidence(q, blob.get(q.id)) or 0.0,
                        )
                        qconf = answer_confidence(weakest, blob.get(weakest.id))
                        advisories[key] = BuiltinAdvisory(
                            key=key,
                            kind="criterion",
                            message=ADVISORY_CRITERION.format(
                                label=label,
                                choice=display,
                                conf=conf,
                                qid=weakest.id,
                                other=qconf or other,
                            ),
                        )
                        continue
        if conf < spec.builtin_block_confidence:
            advisories[key] = BuiltinAdvisory(
                key=key,
                kind="below_floor",
                message=ADVISORY_BELOW_FLOOR.format(
                    label=label,
                    choice=display,
                    conf=conf,
                    floor=spec.builtin_block_confidence,
                ),
            )
    return advisories


def _extra_fail_detail(question: JudgeQuestion, verdict: str, answer: Any) -> str:
    base = f"{question.ask} {verdict}"
    reason = judge_reason(answer, ask=question.ask, choice=verdict)
    if reason != NO_JUDGE_EXPLANATION:
        return f"{base} — {reason}"
    return base
