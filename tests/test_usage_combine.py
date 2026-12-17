from __future__ import annotations

import json

import pytest

from afinar.harness import _jsonl_transcript
from afinar.usage import combine_task_usage, parse_usage_line, render_stream_line


def test_combine_task_usage_uses_normalized_judge_usage() -> None:
    from afinar.usage import normalize_judge_api_usage

    judge_usage = normalize_judge_api_usage(
        {"usage": {"input_tokens": 500}, "completion_tokens": 25, "cost_usd": 0.01}
    )
    merged = combine_task_usage({"tokens_total": 1000, "cost_usd": 0.12}, {"usage": judge_usage})
    assert merged is not None
    assert merged["judge_cost_usd"] == 0.01
    assert merged["tokens_out"] == 25


def test_unknown_agent_cost_is_not_zero_when_judge_cost_known() -> None:
    out = combine_task_usage(
        {"tokens_in": 100, "tokens_out": 10},
        {"status": "completed", "usage": {"input_tokens": 5, "output_tokens": 1, "cost_usd": 0.0}},
        agent_model=None,
    )
    assert out is not None
    assert out.get("cost_usd") is None
    assert out["cost_unknown"] is True
    assert out["cost_unknown_parts"] == ["agent"]
    assert out["judge_cost_usd"] == 0.0


def test_judge_completed_without_usage_marks_judge_unknown() -> None:
    out = combine_task_usage(
        {"tokens_total": 10, "cost_usd": 0.1},
        {"status": "completed", "usage": None},
    )
    assert out is not None
    assert out["cost_unknown_parts"] == ["judge"]
    assert out.get("cost_usd") is None
    assert out["agent_cost_usd"] == 0.1


def test_skip_judge_does_not_mark_unknown() -> None:
    out = combine_task_usage(
        {"tokens_total": 10, "cost_usd": 0.05},
        {"status": "skip", "provider": "skip"},
    )
    assert out is not None
    assert out["cost_usd"] == 0.05
    assert "cost_unknown" not in out


def test_sum_judge_usage_unknown_round_cost_is_none() -> None:
    from afinar.judge_openai.judge_usage import _sum_judge_usage

    partial = _sum_judge_usage(
        [
            {"usage": {"input_tokens": 1, "cost_usd": 0.01}},
            {"usage": {"input_tokens": 2}},
        ]
    )
    assert partial is not None
    assert partial["cost_usd"] is None
    assert partial["tokens_in"] == 3
    full = _sum_judge_usage(
        [
            {"usage": {"input_tokens": 1, "cost_usd": 0.01}},
            {"usage": {"input_tokens": 2, "cost_usd": 0.01}},
        ]
    )
    assert full is not None
    assert full["cost_usd"] == pytest.approx(0.02)


def test_reported_zero_cost_stays_zero() -> None:
    out = combine_task_usage(
        {"tokens_total": 5, "cost_usd": 0.0},
        {"status": "completed", "usage": {"input_tokens": 1, "cost_usd": 0.0}},
    )
    assert out is not None
    assert out["cost_usd"] == 0.0
    assert "cost_unknown" not in out


def test_combine_task_usage_adds_agent_and_judge_cost() -> None:
    merged = combine_task_usage(
        {"tokens_total": 1000, "cost_usd": 0.12},
        {"usage": {"input_tokens": 200, "output_tokens": 50, "cost_usd": 0.03}},
    )
    assert merged is not None
    assert merged["cost_usd"] == 0.15
    assert merged["agent_cost_usd"] == 0.12
    assert merged["judge_cost_usd"] == 0.03
    assert merged["tokens_total"] == 1250


_RATE_LIMIT = json.dumps(
    {
        "type": "rate_limit_event",
        "rate_limit_info": {"status": "allowed", "utilization": 0.38},
    }
)
_SYSTEM_INIT = json.dumps(
    {
        "type": "system",
        "subtype": "init",
        "cwd": "/tmp/skillgate-ws",
        "model": "claude-sonnet-5-5",
    }
)


def _tool_pair() -> str:
    return "\n".join(
        [
            _SYSTEM_INIT,
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "toolu_bash",
                                "name": "Bash",
                                "input": {"command": "pytest -q output/test_slugify.py"},
                            }
                        ]
                    },
                }
            ),
            _RATE_LIMIT,
            json.dumps(
                {
                    "type": "user",
                    "message": {
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "toolu_bash",
                                "content": "1 passed in 0.12s",
                            }
                        ]
                    },
                }
            ),
            _RATE_LIMIT,
        ]
    )


def test_render_drops_claude_rate_limit_and_system_events() -> None:
    assert render_stream_line(_RATE_LIMIT) is None
    assert render_stream_line(_SYSTEM_INIT) is None
    rendered = _jsonl_transcript(_tool_pair(), "")
    assert "rate_limit_event" not in rendered
    assert "utilization" not in rendered
    assert "subtype" not in rendered
    assert "pytest -q output/test_slugify.py" in rendered
    assert "1 passed in 0.12s" in rendered


def test_parse_claude_result_total_cost_usd() -> None:
    line = (
        '{"type":"result","subtype":"success","total_cost_usd":0.0421,'
        '"usage":{"inputTokens":100,"outputTokens":50}}'
    )
    usage = parse_usage_line(line)
    assert usage is not None
    assert usage.cost_usd == 0.0421
    assert usage.tokens_in == 100
    assert usage.tokens_out == 50
