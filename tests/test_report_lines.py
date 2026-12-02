from __future__ import annotations

from skillgate_ai.report.lines import _cell_answer


def test_cell_answer_renders_advisory() -> None:
    assert _cell_answer({"choice": "Incorrect", "status": "advisory"}) == (
        "Incorrect (advisory, not blocking)"
    )
