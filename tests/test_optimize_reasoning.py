from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from optimize_build_util import build_cfg

from skillgate_ai.judge_spec.model import CHECK_CELL_ORDER
from skillgate_ai.optimize.reasoning import (
    DEFAULT_REASONING_MARKER,
    is_default_reasoning_question,
    reasoning_1,
)
from skillgate_ai.optimize.run import preflight

EXPANDED = Path(__file__).resolve().parent / "fixtures" / "optimize" / "expanded" / "payroll-prep"


def test_builtin_question_ids_are_default_reasoning() -> None:
    for qid in CHECK_CELL_ORDER:
        assert is_default_reasoning_question(SimpleNamespace(id=qid, builtin=False))


def test_authored_extra_is_not_default() -> None:
    q = SimpleNamespace(id="payroll_net_match", ask="Does net pay match?", builtin=False)
    assert not is_default_reasoning_question(q)


def test_reasoning_marker_present() -> None:
    assert DEFAULT_REASONING_MARKER in reasoning_1().ask


def test_apply_reasoning_questions_in_preflight(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {"out": str(tmp_path / "out"), "dry_run": True, "budget_usd": 50},
    )
    state = preflight(cfg)
    for rec in state.cases:
        judge = rec.case.judge
        assert judge is not None
        assert any(q.id == "reasoning_1" for q in judge.extra_questions)
