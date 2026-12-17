"""OTLP JSONL line limits and Kubit validation (§4.4)."""

from __future__ import annotations

from afinar.otlp_export import (
    MAX_LINE_BYTES,
    encode_line,
    fit_flat_span,
    flat_span,
    kubit_line_problems,
    span_id_for,
    trace_id_for,
    truncate_utf8,
)


def _minimal_flat(**extra: object) -> dict:
    resource = {
        "attributes": [
            {"key": "service.name", "value": {"stringValue": "afinar"}},
        ]
    }
    scope = {"name": "afinar", "version": "0.0.0"}
    base = {
        "traceId": trace_id_for("run", "case"),
        "spanId": span_id_for("run", "case", 0),
        "name": "eval.check",
        "kind": 1,
        "startTimeUnixNano": "100",
        "endTimeUnixNano": "200",
        "status": {"code": 1},
        "attributes": [
            {"key": "afinar.case.prompt", "value": {"stringValue": "hello"}},
        ],
    }
    base.update(extra)
    return flat_span(base, resource, scope)


def test_kubit_line_problems_accepts_valid_line() -> None:
    line = encode_line(_minimal_flat()) + "\n"
    assert kubit_line_problems(line) == []


def test_kubit_line_problems_rejects_line_over_limit() -> None:
    fat = "x" * (MAX_LINE_BYTES + 10)
    line = fat + "\n"
    problems = kubit_line_problems(line)
    assert any("exceeds" in p for p in problems)


def test_truncate_utf8_respects_byte_budget() -> None:
    text, _ = truncate_utf8("é" * 1000, 100)
    assert len(text.encode("utf-8")) <= 100


def test_fit_flat_span_stays_under_limit() -> None:
    big = "w" * (MAX_LINE_BYTES // 2)
    fitted, truncated = fit_flat_span(
        _minimal_flat(
            attributes=[
                {"key": "gen_ai.input.messages", "value": {"stringValue": big}},
                {"key": "gen_ai.output.messages", "value": {"stringValue": big}},
                {"key": "afinar.case.prompt", "value": {"stringValue": "short"}},
            ]
        )
    )
    size = len(encode_line(fitted).encode("utf-8"))
    assert size <= MAX_LINE_BYTES
    assert truncated or any(
        a.get("key") == "afinar.dropped_attributes"
        for a in fitted.get("attributes", [])
        if isinstance(a, dict)
    )


def test_kubit_line_problems_invalid_timestamps() -> None:
    bad = _minimal_flat()
    bad["startTimeUnixNano"] = "abc"
    assert any("timestamp" in p for p in kubit_line_problems(encode_line(bad)))
