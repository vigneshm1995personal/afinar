"""OTLP JSONL line limits and Kubit validation (§4.4)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_otlp_export import _pack, _row, _task, _write_history

from afinar.otlp_export import (
    MAX_LINE_BYTES,
    OtlpExportError,
    collect_export,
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


def test_kubit_line_problems_rejects_int_intvalue() -> None:
    line = json.dumps(
        {
            "traceId": trace_id_for("r", "c"),
            "spanId": span_id_for("r", "c", 0),
            "name": "n",
            "kind": 1,
            "startTimeUnixNano": "1",
            "endTimeUnixNano": "2",
            "status": {"code": 0},
            "attributes": [{"key": "x", "value": {"intValue": 5}}],
            "resource": {},
            "scope": {},
        }
    )
    assert any("intValue" in p for p in kubit_line_problems(line + "\n"))


def test_fit_flat_span_unshrinkable_raises() -> None:
    flat = _minimal_flat()
    flat["name"] = "n" * (MAX_LINE_BYTES + 500)
    with pytest.raises(OtlpExportError, match="cannot be shrunk"):
        fit_flat_span(flat)


def test_collect_export_five_megabyte_prompt(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    huge = "p" * (5 * 1024 * 1024)
    _write_history(
        pack,
        [
            _row(
                "run-big",
                [
                    _task(
                        "big-prompt",
                        prompt=huge,
                        passed=False,
                        failures=("nope",),
                    )
                ],
            )
        ],
    )
    result = collect_export(pack)
    assert result.spans
    assert result.truncated_span_count >= 1


def test_json_escape_inflation_stays_under_line_limit() -> None:
    text = '"' + "\n" * 2000 + '"'
    fitted, _ = fit_flat_span(
        _minimal_flat(
            attributes=[
                {"key": "gen_ai.input.messages", "value": {"stringValue": text}},
            ]
        )
    )
    assert len(encode_line(fitted).encode("utf-8")) <= MAX_LINE_BYTES
