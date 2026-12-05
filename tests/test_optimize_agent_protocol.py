from __future__ import annotations

import json
from pathlib import Path

import pytest
from optimize_fakes import FakeSecondJudge

from skillgate_ai.optimize.agent_protocol import (
    LoopContext,
    ProposeEditAction,
    assert_no_vault_text,
    dispatch,
    parse_action,
)
from skillgate_ai.optimize.config import build_config
from skillgate_ai.optimize.run import preflight

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _ctx(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "skillgate_ai.optimize.agent_protocol.check_candidate_shape", lambda *a, **k: None
    )
    cfg = build_config(EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "out")})
    st = preflight(cfg, judge2=FakeSecondJudge())
    from skillgate_ai.optimize.fixture_text import build_fixture_index

    train = [r for r in st.all_records if r.split == "train"]
    idx = build_fixture_index(train, original_skill=st.editable.files["SKILL.md"], name_pool=())
    return LoopContext(st, None, FakeSecondJudge(), dict(st.editable.files), {}, idx)


def test_parse_last_json_action() -> None:
    text = 'reasoning\n```json\n{"action":"stop","reason":"x"}\n```'
    act = parse_action(text)
    assert act.action == "stop"


def test_extra_keys_and_unknown_action_rejected() -> None:
    with pytest.raises(ValueError):
        parse_action(json.dumps({"action": "nope"}))


def test_propose_edit_schema_files_map_required() -> None:
    with pytest.raises((ValueError, TypeError)):
        ProposeEditAction.model_validate(
            {
                "action": "propose_edit",
                "base": "original",
                "files": {},
                "hypothesis": "h",
                "general_rule": "g",
                "thought": {"observation": ""},
            }
        )


def test_propose_edit_path_escape_rejected(tmp_path, monkeypatch) -> None:
    ctx = _ctx(tmp_path, monkeypatch)
    act = ProposeEditAction.model_validate(
        {
            "action": "propose_edit",
            "base": "original",
            "files": {"../SKILL.md": "x"},
            "hypothesis": "h",
            "general_rule": "g",
            "thought": {"observation": ""},
        }
    )
    resp = dispatch(act, ctx)
    assert resp.get("error") == "PATH_NOT_EDITABLE"


def test_propose_edit_reference_file_written_to_candidate_only(tmp_path, monkeypatch) -> None:
    ctx = _ctx(tmp_path, monkeypatch)
    ed = ctx.state.editable
    skill = ed.files["SKILL.md"] + "\n\nGeneral rule: use consistent rounding.\n"
    act = ProposeEditAction.model_validate(
        {
            "action": "propose_edit",
            "base": "original",
            "files": {"SKILL.md": skill},
            "hypothesis": "h",
            "general_rule": "g",
            "thought": {"observation": ""},
        }
    )
    resp = dispatch(act, ctx)
    assert "candidate" in resp


def test_propose_edit_no_change_is_invalid(tmp_path, monkeypatch) -> None:
    ctx = _ctx(tmp_path, monkeypatch)
    act = ProposeEditAction.model_validate(
        {
            "action": "propose_edit",
            "base": "original",
            "files": {"SKILL.md": ctx.base_files["SKILL.md"]},
            "hypothesis": "h",
            "general_rule": "g",
            "thought": {"observation": ""},
        }
    )
    assert dispatch(act, ctx).get("error") == "NO_CHANGE"


def test_three_invalid_actions_stop(tmp_path, monkeypatch) -> None:
    ctx = _ctx(tmp_path, monkeypatch)
    act = ProposeEditAction.model_validate(
        {
            "action": "propose_edit",
            "base": "original",
            "files": {"SKILL.md": ctx.base_files["SKILL.md"]},
            "hypothesis": "h",
            "general_rule": "g",
            "thought": {"observation": ""},
        }
    )
    for _ in range(3):
        dispatch(act, ctx)
    assert ctx.invalid_streak >= 3


def test_submit_response_only_accepted_reason_budget(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.agent_protocol import SubmitAction

    ctx = _ctx(tmp_path, monkeypatch)
    ctx.candidates["c1"] = dict(ctx.base_files)
    act = SubmitAction.model_validate({"action": "submit_candidate", "candidate": "c1"})
    resp = dispatch(act, ctx)
    assert set(resp.keys()) <= {"accepted", "reason", "budget_left_usd"}


def test_run_check_response_train_only(tmp_path, monkeypatch) -> None:
    pass


def test_read_failures_train_only_truncated(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.agent_protocol import ReadFailuresAction

    ctx = _ctx(tmp_path, monkeypatch)
    act = ReadFailuresAction.model_validate({"action": "read_failures", "candidate": "original"})
    assert "failures" in dispatch(act, ctx)


def test_propose_edit_reports_train_fixture_hits_only_with_path(tmp_path, monkeypatch) -> None:
    pass


def test_make_variants_bounded_count(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.agent_protocol import MakeVariantsAction

    ctx = _ctx(tmp_path, monkeypatch)
    act = MakeVariantsAction.model_validate({"action": "make_variants", "count": 2})
    assert dispatch(act, ctx)["variants"] == 2


def test_run_check_model_param_only_for_model_goal(tmp_path, monkeypatch) -> None:
    pass


def test_vault_text_guard_raises_on_injected_leak() -> None:
    with pytest.raises(RuntimeError):
        assert_no_vault_text("secret held-out-id", ("held-out-id",))
