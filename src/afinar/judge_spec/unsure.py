"""A Yes/No answer that leans yes but misses the bar is "not sure", not "No"."""

from __future__ import annotations

import math

from afinar.judge_spec.model import JudgeQuestion

DEFAULT_YES_BAR = 0.8
LEAN_YES = 0.5


def is_unsure(question: JudgeQuestion, probability: float, bar: float) -> bool:
    """Only at Afinar's default bar; a pack that sets its own bar keeps a strict No."""
    return (
        question.type == "predicate"
        and bar == DEFAULT_YES_BAR
        and LEAN_YES <= probability < DEFAULT_YES_BAR
    )


def fail_word(question: JudgeQuestion, probability: float, bar: float) -> str:
    if not is_unsure(question, probability, bar):
        return "No"
    percent = math.floor(probability * 100 + 1e-9)
    return f"Unsure ({percent}% yes, needs {bar:.0%})"
