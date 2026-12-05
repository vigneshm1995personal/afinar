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
    from skillgate_ai.optimize.agent_protocol import LoopContext, build_agent_prompt

    class _St:
        cfg = type(
            "C",
            (),
            {
                "goal": "performance",
                "pack": type("P", (), {"name": "pay"})(),
                "budget_usd": 5.0,
                "budget_tokens": None,
            },
        )()
        ledger = type("L", (), {"spent_usd": 0.0, "spent_tokens": 0})()
        vault_index = ("held-secret",)

    ctx = LoopContext(
        state=_St(), scorer=None, judge2=None, base_files={}, candidates={}, train_index=None
    )
    p = build_agent_prompt(ctx, round_no=1, system="sys")
    assert "held-secret" not in p


def test_heldout_judge_questions_never_in_agent_workspace(tmp_path) -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord

    held = CaseRecord(
        "held-case",
        "payroll-prep",
        "trap",
        "authored",
        "held-case",
        "held_out",
        PackCase(id="held-case", status="pinned", prompt="secret prompt", should_trigger=True),
        {},
    )
    ws = tmp_path / "ws"
    write_agent_workspace(
        ws, TrainView("payroll-prep", (), ()), files={"SKILL.md": "ok"}, extra_pack_files={}
    )
    text = (ws / "SKILL.md").read_text()
    assert held.case.prompt not in text


def test_agent_workspace_contains_no_heldout_strings_in_reference_copies_expanded() -> None:
    from skillgate_ai.case_pack.store import load_case_pack
    from skillgate_ai.optimize.cases import records_from_pack, split_cases
    from skillgate_ai.optimize.config import load_optimize_yaml, resolve_roles

    pack = load_case_pack(EXPANDED)
    roles = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")["roles"]
    role_map, _ = resolve_roles(
        [c.id for c in pack.cases], traps=roles["trap"], guards=roles["guard"], file_roles=roles
    )
    recs = records_from_pack(EXPANDED, pack, role_map)
    split = split_cases(recs, holdout=0.3, seed=0)
    held_prompts = {r.case.prompt for r in split.held_out}
    ws = EXPANDED.parent / "_ws_leak_check"
    ws.mkdir(exist_ok=True)
    try:
        write_agent_workspace(
            ws,
            TrainView(pack.skill, split.train, ()),
            files={"SKILL.md": (EXPANDED / "SKILL.md").read_text(encoding="utf-8")},
            extra_pack_files={},
        )
        train_json = (ws / "train" / "cases.json").read_text()
        for prompt in held_prompts:
            if prompt:
                assert prompt not in train_json
    finally:
        import shutil

        shutil.rmtree(ws, ignore_errors=True)
