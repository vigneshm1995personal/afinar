# ruff: noqa: E501
"""Tests for optimize proposer (reply parsing and prompts)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.proposer import (
    assert_no_held_out_text,
    build_proposer_prompt,
    extract_optimizer_reply,
    parse_optimizer_turn_cost,
    parse_proposed_edit,
    propose,
    write_proposer_workspace,
)
from skillgate_ai.optimize.scoring import CaseRun
from skillgate_ai.optimize.spend import Spend


def test_parse_proposed_edit_uses_last_json_block() -> None:
    reply = (
        'thought\n```json\n{"files":{"SKILL.md":"a"}}\n```\n'
        'more\n```json\n{"files":{"SKILL.md":"b"},"hypothesis":"h"}\n```'
    )
    edit = parse_proposed_edit(reply)
    assert edit.files["SKILL.md"] == "b"
    assert edit.hypothesis == "h"


def test_parse_proposed_edit_requires_files() -> None:
    with pytest.raises(ValidationError):
        parse_proposed_edit('```json\n{"hypothesis":"x"}\n```')


def test_extract_optimizer_reply_from_stream_json() -> None:
    payload = {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [
                {
                    "type": "text",
                    "text": '```json\n{"files":{"SKILL.md":"x"}}\n```',
                }
            ],
        },
    }
    raw = json.dumps(payload) + "\n"
    reply = extract_optimizer_reply("", raw)
    assert "SKILL.md" in reply


def test_parse_optimizer_turn_cost_reads_single_json_envelope() -> None:
    envelope = {
        "type": "result",
        "result": '```json\n{"files":{"SKILL.md":"x"}}\n```',
        "total_cost_usd": 0.521,
        "usage": {"input_tokens": 1000, "output_tokens": 200},
    }
    raw = json.dumps(envelope)
    assert parse_optimizer_turn_cost(raw) == (0.521, 1200)


def test_parse_optimizer_turn_cost_reads_cost_state() -> None:
    raw = (
        '{"type":"cost-state","totalCostUSD":0.527,'
        '"modelUsage":{"claude-opus-5-5":{"inputTokens":10,"outputTokens":5,"thinkingTokens":2}}}\n'
    )
    assert parse_optimizer_turn_cost(raw) == (0.527, 17)


def test_write_proposer_workspace_has_train_only(tmp_path: Path) -> None:
    from types import SimpleNamespace

    train = [
        CaseRecord(
            id="t1",
            skill="s",
            role="guard",
            origin="authored",
            family="f",
            split="train",
            case=SimpleNamespace(prompt="p1", pass_rubric="r1"),
            files={},
            kind="normal",
        )
    ]
    write_proposer_workspace(tmp_path, files={"SKILL.md": "x"}, train=train)
    data = json.loads((tmp_path / "train" / "cases.json").read_text())
    assert [row["id"] for row in data] == ["t1"]
    assert "held" not in (tmp_path / "train" / "cases.json").read_text()


def test_assert_no_held_out_text_raises_skillgate_error() -> None:
    from types import SimpleNamespace

    held = [
        CaseRecord(
            id="secret-id",
            skill="s",
            role="guard",
            origin="authored",
            family="f",
            split="held_out",
            case=SimpleNamespace(prompt="secret prompt", pass_rubric="r"),
            files={},
            kind="normal",
        )
    ]
    with pytest.raises(SkillGateError) as exc:
        assert_no_held_out_text("contains secret-id here", held)
    assert exc.value.exit_code == 2


def test_propose_path_escape_returns_error() -> None:
    from types import SimpleNamespace

    from skillgate_ai.optimize.editable import EditableSet

    class Agent:
        def turn(self, prompt: str) -> tuple[str, str]:
            return (
                '```json\n{"files":{"../x.md":"x"}}\n```',
                "",
            )

    editable = EditableSet(files={"SKILL.md": "old"}, total_lines=1, not_editable=())
    state = SimpleNamespace(
        cfg=SimpleNamespace(
            pack=SimpleNamespace(name="s"), optimizer=SimpleNamespace(model="sonnet")
        ),
        spend=Spend(50.0),
        layout=SimpleNamespace(agent_ws=Path("/tmp/ws")),
        split=SimpleNamespace(train=(), held_out=()),
        editable=editable,
    )
    out = propose(
        Agent(),
        state=state,
        base_files={"SKILL.md": "old"},
        failures=[],
        feedback="",
        round_no=1,
    )
    assert out.error.startswith("PATH_NOT_EDITABLE")


def test_prompt_lists_train_failures_only() -> None:
    from types import SimpleNamespace

    train_rec = CaseRecord(
        id="train-a",
        skill="s",
        role="guard",
        origin="authored",
        family="f",
        split="train",
        case=SimpleNamespace(prompt="tp", pass_rubric="tr"),
        files={},
        kind="normal",
    )
    held_rec = CaseRecord(
        id="held-z",
        skill="s",
        role="guard",
        origin="authored",
        family="f",
        split="held_out",
        case=SimpleNamespace(prompt="hp", pass_rubric="hr"),
        files={},
        kind="normal",
    )
    fail = CaseRun(
        case_id="train-a",
        run_index=0,
        passed=False,
        det_passed=False,
        errored=False,
        failures=("f",),
        judge_reasons=("r",),
        outputs=(),
        transcript_tail="",
        tokens_in=0,
        tokens_out=0,
        tokens_total=0,
        agent_cost_usd=0.0,
        judge_cost_usd=0.0,
        latency_sec=0.0,
        model=None,
    )
    prompt = build_proposer_prompt(
        cfg=object(),
        base_files={"SKILL.md": "body"},
        failures=[fail],
        train=[train_rec],
        feedback="",
        round_no=1,
    )
    assert "train-a" in prompt
    assert "held-z" not in prompt
    assert "hp" not in prompt
    _ = held_rec  # silence unused in negative asserts
