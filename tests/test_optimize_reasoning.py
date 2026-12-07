from __future__ import annotations

from types import SimpleNamespace

from skillgate_ai.judge_spec.model import CHECK_CELL_ORDER
from skillgate_ai.optimize.reasoning import is_default_reasoning_question


def test_builtin_question_ids_are_default_reasoning() -> None:
    for qid in CHECK_CELL_ORDER:
        assert is_default_reasoning_question(SimpleNamespace(id=qid, builtin=False))


def test_authored_extra_is_not_default() -> None:
    q = SimpleNamespace(id="payroll_net_match", ask="Does net pay match?", builtin=False)
    assert not is_default_reasoning_question(q)
