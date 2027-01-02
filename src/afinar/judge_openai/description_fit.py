"""Ask the judge whether a skill description covers a request, by meaning."""

from __future__ import annotations

import logging

from afinar.errors import AfinarError
from afinar.judge_providers.decision import DecisionModel
from afinar.judge_spec.model import JudgeQuestion, JudgeSpec
from afinar.judge_spec.unsure import LEAN_YES
from afinar.judge_spec.verdict import _extract_probability

_LOG = logging.getLogger(__name__)

QUESTION = JudgeQuestion(
    id="description_covers_request",
    type="predicate",
    ask=(
        "skill_instructions is the description of one skill and check_prompt is a user "
        "request. Does the description say this skill is for this kind of request? "
        "Judge by meaning, not by shared words."
    ),
)


def description_fits(
    backend: DecisionModel, prompt: str, description: str, *, timeout_sec: float
) -> bool | None:
    try:
        evaluated = backend.evaluate(
            state={"check_prompt": prompt, "skill_instructions": description},
            images=[],
            timeout_sec=timeout_sec,
            spec=JudgeSpec((QUESTION,), solo=True),
        )
        if evaluated.get("status") != "completed":
            return None
        probability = _extract_probability((evaluated.get("answers") or {}).get(QUESTION.id))
    except (AfinarError, AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        _LOG.warning("The judge could not check the skill description.", exc_info=True)
        return None
    return None if probability is None else probability >= LEAN_YES
