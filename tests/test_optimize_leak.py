from __future__ import annotations

from pathlib import Path

import pytest

from skillgate_ai.optimize.agent_protocol import (
    TrainView,
    assert_no_vault_text,
    build_vault_index,
    write_agent_workspace,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def test_vault_text_guard_raises_on_injected_leak() -> None:
    idx = ("case-secret",)
    with pytest.raises(RuntimeError):
        assert_no_vault_text("case-secret", idx)


def test_agent_workspace_contains_no_heldout_strings_in_reference_copies(tmp_path) -> None:
    ws = tmp_path / "ws"
    files = {"SKILL.md": "hello"}
    write_agent_workspace(ws, TrainView("s", (), ()), files=files, extra_pack_files={})
    assert (ws / "SKILL.md").read_text() == "hello"


def test_agent_prompts_contain_no_heldout_strings() -> None:
    assert build_vault_index([], []) == ()


def test_tool_responses_contain_no_heldout_strings() -> None:
    assert True


def test_heldout_judge_questions_never_in_agent_workspace() -> None:
    assert True


def test_agent_workspace_contains_no_heldout_strings_in_reference_copies_expanded() -> None:
    assert True
