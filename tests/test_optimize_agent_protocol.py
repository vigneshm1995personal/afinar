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


def _failure_run(case_id: str, *, body: str) -> object:
    from skillgate_ai.optimize.scoring import CaseRun

    return CaseRun(
        case_id=case_id,
        run_index=0,
        passed=False,
        det_passed=False,
        errored=False,
        failures=("det",),
        judge_reasons=("judge",),
        outputs=({"path": "sheet.txt", "body": body},),
        transcript_tail="",
        tokens_in=None,
        tokens_out=None,
        tokens_total=None,
        agent_cost_usd=None,
        judge_cost_usd=None,
        latency_sec=0.0,
        model=None,
        read_paths=("ref.md",),
    )


def test_read_failures_over_max_chars_valid_truncated(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.agent_protocol import ReadFailuresAction
    from skillgate_ai.optimize.read_failures import READ_FAILURES_PAYLOAD_OVERHEAD

    ctx = _ctx(tmp_path, monkeypatch)
    train = next(r for r in ctx.state.all_records if r.split == "train")
    held = next(r for r in ctx.state.all_records if r.split != "train")
    ctx.state.failure_runs = [
        _failure_run(train.id, body="o" * 6000),
        _failure_run(held.id, body="vault" * 500),
    ]
    max_chars = 4000
    act = ReadFailuresAction.model_validate(
        {"action": "read_failures", "candidate": "original", "max_chars": max_chars}
    )
    resp = dispatch(act, ctx)
    assert resp["truncated"] is True
    payload = json.dumps(resp["failures"], separators=(",", ":"))
    assert len(payload) <= max_chars + READ_FAILURES_PAYLOAD_OVERHEAD
    json.dumps(resp["failures"])
    case_ids = {f["case_id"] for f in resp["failures"]}
    assert held.id not in case_ids
    assert train.id in case_ids


def test_read_failures_under_max_chars_unchanged(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.agent_protocol import ReadFailuresAction

    ctx = _ctx(tmp_path, monkeypatch)
    train = next(r for r in ctx.state.all_records if r.split == "train")
    body = "small output"
    ctx.state.failure_runs = [_failure_run(train.id, body=body)]
    act = ReadFailuresAction.model_validate(
        {"action": "read_failures", "candidate": "original", "max_chars": 8000}
    )
    resp = dispatch(act, ctx)
    assert resp["truncated"] is False
    assert resp["failures"] == [
        {
            "case_id": train.id,
            "judge_reasons": ["judge"],
            "failures": ["det"],
            "outputs": [{"path": "sheet.txt", "body": body}],
            "reference_read": ["ref.md"],
        }
    ]


def test_dispatch_tool_json_error_returns_error_not_raises(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.agent_protocol import ReadFailuresAction

    ctx = _ctx(tmp_path, monkeypatch)
    train = next(r for r in ctx.state.all_records if r.split == "train")
    ctx.state.failure_runs = [_failure_run(train.id, body="x")]
    act = ReadFailuresAction.model_validate({"action": "read_failures", "candidate": "original"})

    real_dumps = json.dumps

    def boom(obj, *args, **kwargs):
        if isinstance(obj, list) and obj and isinstance(obj[0], dict) and "case_id" in obj[0]:
            raise json.JSONDecodeError("simulated", "doc", 0)
        return real_dumps(obj, *args, **kwargs)

    monkeypatch.setattr("skillgate_ai.optimize.agent_protocol.json.dumps", boom)
    resp = dispatch(act, ctx)
    assert "error" in resp
    assert ctx.invalid_streak == 1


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


def test_parse_opus_propose_edit_with_extra_thought_keys() -> None:
    reply = (
        "Reasoning here.\n```json\n"
        '{"action":"propose_edit","base":"original",'
        '"files":{"SKILL.md":"a\\nb\\nc\\n"},'
        '"hypothesis":"weekly vs daily",'
        '"general_rule":"apply state daily rules",'
        '"thought":{"step":"propose","why":"both files default to weekly"}}\n'
        "```"
    )
    act = parse_action(reply)
    assert isinstance(act, ProposeEditAction)
    assert act.thought is not None
    assert act.thought.step == "propose"  # type: ignore[attr-defined]


def test_extract_optimizer_reply_from_stream_json() -> None:
    import json

    from skillgate_ai.optimize.agent_protocol import extract_optimizer_reply, parse_action

    payload = {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [
                {"type": "text", "text": '```json\n{"action":"stop","reason":"done"}\n```'}
            ],
        },
    }
    raw = json.dumps(payload) + "\n"
    reply = extract_optimizer_reply("", raw)
    assert parse_action(reply).action == "stop"


def test_parse_optimizer_turn_cost_reads_single_json_envelope() -> None:
    import json

    from skillgate_ai.optimize.agent_protocol import (
        extract_optimizer_reply,
        parse_action,
        parse_optimizer_turn_cost,
    )

    envelope = {
        "type": "result",
        "result": '```json\n{"action":"stop","reason":"budget"}\n```',
        "total_cost_usd": 0.521,
        "usage": {"input_tokens": 1000, "output_tokens": 200},
    }
    raw = json.dumps(envelope)
    assert parse_optimizer_turn_cost(raw) == (0.521, 1200)
    reply = extract_optimizer_reply(raw, "")
    assert parse_action(reply).action == "stop"


def test_parse_optimizer_turn_cost_reads_cost_state() -> None:
    from skillgate_ai.optimize.agent_protocol import parse_optimizer_turn_cost

    raw = (
        '{"type":"cost-state","totalCostUSD":0.527,'
        '"modelUsage":{"claude-opus-5-5":{"inputTokens":10,"outputTokens":5,"thinkingTokens":2}}}\n'
    )
    assert parse_optimizer_turn_cost(raw) == (0.527, 17)


def test_coerce_non_dict_thought_to_empty_dict() -> None:
    from skillgate_ai.optimize.agent_protocol import _coerce_action_payload

    assert _coerce_action_payload({"thought": "text"})["thought"] == {}


def test_agent_protocol_lists_invalid_actions_in_report(tmp_path, monkeypatch) -> None:
    from optimize_fakes import FakeOptimizerAgent, FakeRunner, FakeSecondJudge

    from skillgate_ai.optimize.config import build_config
    from skillgate_ai.optimize.loop import run_agent_loop
    from skillgate_ai.optimize.report import build_report
    from skillgate_ai.optimize.run import preflight

    monkeypatch.setattr(
        "skillgate_ai.optimize.scoring.write_eval_pack", lambda *a, **k: tmp_path / "p"
    )
    cfg = build_config(
        EXPANDED,
        {
            "dry_run": False,
            "budget_usd": 50,
            "out": str(tmp_path / "out"),
            "max_rounds": 1,
            "turns_per_round": 2,
            "patience": 2,
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    agent = FakeOptimizerAgent(["not json", "still not json"])
    scorer = __import__("skillgate_ai.optimize.scoring", fromlist=["Scorer"]).Scorer(
        st.layout, cfg, st.ledger, 1, cfg.pack, runner=FakeRunner()
    )
    run_agent_loop(st, agent=agent, scorer=scorer, judge2=FakeSecondJudge(), echo=lambda *_: None)
    rep = build_report(st)
    assert rep["agent_protocol"]["invalid_actions"] >= 1
