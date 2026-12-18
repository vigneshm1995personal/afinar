"""OTLP trace import (§4.6)."""

from __future__ import annotations

import json

import pytest
from test_otlp_export import _pack, _row, _stored_span, _task, _write_history

from afinar.otlp_export import collect_export, render_jsonl
from afinar.otlp_import import (
    IMPORT_TAG,
    OtlpImportError,
    case_rows,
    group_traces,
    parse_otlp_bytes,
    select_traces,
    trace_verdict,
)


def _export_bytes(tmp_path) -> bytes:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [
            _row(
                "run-imp",
                [
                    _task(
                        "extract-hello",
                        passed=False,
                        failures=("missing hello",),
                        spans=[_stored_span()],
                    )
                ],
            )
        ],
    )
    result = collect_export(pack)
    return render_jsonl(result).encode("utf-8")


def test_parse_otlp_jsonl_flat(tmp_path) -> None:
    data = _export_bytes(tmp_path)
    spans, warnings = parse_otlp_bytes(data)
    assert spans
    assert isinstance(warnings, list)


def test_parse_otlp_envelope() -> None:
    inner = {
        "traceId": "a" * 32,
        "spanId": "b" * 16,
        "name": "eval.check",
        "kind": 1,
        "startTimeUnixNano": "1",
        "endTimeUnixNano": "2",
        "status": {"code": 2, "message": "fail"},
        "attributes": [
            {"key": "afinar.case.prompt", "value": {"stringValue": "do it"}},
            {"key": "afinar.skill.name", "value": {"stringValue": "pdf"}},
        ],
    }
    doc = {
        "resourceSpans": [
            {
                "resource": {"attributes": []},
                "scopeSpans": [{"scope": {"name": "afinar"}, "spans": [inner]}],
            }
        ]
    }
    spans, _ = parse_otlp_bytes(json.dumps(doc).encode("utf-8"))
    assert len(spans) == 1


def test_parse_otlp_rejects_garbage() -> None:
    with pytest.raises(OtlpImportError, match="Not OTLP"):
        parse_otlp_bytes(b"{}")


def test_select_traces_failed_only(tmp_path) -> None:
    fail_bytes = _export_bytes(tmp_path)
    selection = select_traces(fail_bytes, pack_skill="pdf", include_all=False)
    assert selection.traces_total >= 1
    assert selection.traces_failed >= 1
    assert selection.cases
    assert selection.cases[0].prompt


def test_select_traces_skips_passing_by_default(tmp_path) -> None:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [_row("run-a", [_task("c1", passed=True, spans=[_stored_span()])])],
    )
    passing = render_jsonl(collect_export(pack)).encode("utf-8")
    selection = select_traces(passing, pack_skill="pdf", include_all=False)
    assert selection.cases == []


def test_select_traces_wrong_skill_skipped(tmp_path) -> None:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [
            _row(
                "run-a",
                [_task("c1", passed=False, spans=[_stored_span()])],
                skill="other",
            )
        ],
    )
    blob = render_jsonl(collect_export(pack)).encode("utf-8")
    selection = select_traces(blob, pack_skill="pdf", include_all=False)
    assert selection.cases == []
    assert selection.skipped


def test_case_rows_builds_rubric_and_tags(tmp_path) -> None:
    fail_bytes = _export_bytes(tmp_path)
    selection = select_traces(fail_bytes, pack_skill="pdf")
    rows = case_rows(selection)
    assert rows[0]["should_trigger"] is True
    assert IMPORT_TAG in rows[0]["tags"]
    assert "OTLP trace" in rows[0]["pass_rubric"]


def test_group_traces_orders_by_start() -> None:
    from afinar.otlp_import import ParsedSpan

    s1 = ParsedSpan(
        trace_id="a" * 32,
        span_id="1" * 16,
        parent_span_id=None,
        name="root",
        start_ns=2,
        status_code=0,
        status_message="",
        attributes={},
        events=(),
        resource={},
    )
    s2 = ParsedSpan(
        trace_id="a" * 32,
        span_id="2" * 16,
        parent_span_id="1" * 16,
        name="child",
        start_ns=1,
        status_code=0,
        status_message="",
        attributes={},
        events=(),
        resource={},
    )
    groups = group_traces([s1, s2])
    ordered = groups["a" * 32]
    assert ordered[0].start_ns <= ordered[1].start_ns


def test_trace_verdict_evaluation_tier_a() -> None:
    from afinar.otlp_import import DEFAULT_FAILURE_LABELS, ParsedSpan

    root = ParsedSpan(
        trace_id="a" * 32,
        span_id="1" * 16,
        parent_span_id=None,
        name="eval.check",
        start_ns=0,
        status_code=1,
        status_message="",
        attributes={"afinar.case.prompt": "p"},
        events=(
            (
                "gen_ai.evaluation.result",
                {
                    "gen_ai.evaluation.name": "afinar.check",
                    "gen_ai.evaluation.score.label": "fail",
                },
            ),
        ),
        resource={},
    )
    verdict = trace_verdict([root], failure_labels=DEFAULT_FAILURE_LABELS)
    assert verdict.failed
    assert verdict.source in {"afinar", "evaluation"}


def test_trace_verdict_polaris_label_tier_b() -> None:
    from afinar.otlp_import import DEFAULT_FAILURE_LABELS, ParsedSpan

    root = ParsedSpan(
        trace_id="a" * 32,
        span_id="1" * 16,
        parent_span_id=None,
        name="eval.check",
        start_ns=0,
        status_code=1,
        status_message="",
        attributes={
            "afinar.case.prompt": "p",
            "gen_ai.evaluation.score.label": "abandoned",
        },
        events=(),
        resource={},
    )
    labels = DEFAULT_FAILURE_LABELS | {"abandoned"}
    verdict = trace_verdict([root], failure_labels=labels)
    assert verdict.failed
    assert verdict.source == "attribute"


def test_trace_verdict_root_ok_ignores_child_error_only() -> None:
    from afinar.otlp_import import DEFAULT_FAILURE_LABELS, ParsedSpan

    root = ParsedSpan(
        trace_id="a" * 32,
        span_id="1" * 16,
        parent_span_id=None,
        name="eval.check",
        start_ns=0,
        status_code=1,
        status_message="",
        attributes={"afinar.case.prompt": "p"},
        events=(),
        resource={},
    )
    child = ParsedSpan(
        trace_id="a" * 32,
        span_id="2" * 16,
        parent_span_id="1" * 16,
        name="tool",
        start_ns=1,
        status_code=2,
        status_message="tool broke",
        attributes={},
        events=(),
        resource={},
    )
    verdict = trace_verdict([root, child], failure_labels=DEFAULT_FAILURE_LABELS)
    assert not verdict.failed


def test_select_traces_case_id_collision_renames(tmp_path) -> None:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [
            _row(
                "run-a",
                [
                    _task("same-id", passed=False, spans=[_stored_span()]),
                    _task(
                        "same-id",
                        passed=False,
                        spans=[_stored_span(span_id="dddddddddddddddd")],
                    ),
                ],
            )
        ],
    )
    blob = render_jsonl(collect_export(pack)).encode("utf-8")
    selection = select_traces(blob, pack_skill="pdf", include_all=True)
    ids = [c.case_id for c in selection.cases]
    assert len(ids) == len(set(ids))


def test_trace_verdict_status_error() -> None:
    from afinar.otlp_import import DEFAULT_FAILURE_LABELS, ParsedSpan

    root = ParsedSpan(
        trace_id="a" * 32,
        span_id="1" * 16,
        parent_span_id=None,
        name="eval.check",
        start_ns=0,
        status_code=2,
        status_message="boom",
        attributes={"afinar.case.prompt": "p"},
        events=(),
        resource={},
    )
    verdict = trace_verdict([root], failure_labels=DEFAULT_FAILURE_LABELS)
    assert verdict.failed
    assert verdict.source == "status"


def test_select_traces_imports_updated_and_historical_rubric_failures(tmp_path) -> None:
    """Both updated (score.value=0.0) and historical (score.value=1.0) failed exports import."""
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [
            _row(
                "run-rubric",
                [
                    _task(
                        "rubric-fail",
                        passed=False,
                        failures=("Judge rubric failed",),
                        scores=[{"scorer": "contains", "passed": True, "headline": "ok"}],
                        spans=[_stored_span()],
                    )
                ],
            )
        ],
    )
    updated_jsonl = render_jsonl(collect_export(pack))
    updated_sel = select_traces(updated_jsonl.encode("utf-8"), pack_skill="pdf", include_all=False)
    assert updated_sel.traces_failed == 1
    assert len(updated_sel.cases) == 1
    assert updated_sel.cases[0].verdict.failed is True
    assert updated_sel.cases[0].verdict.source == "afinar"

    # Simulate a historical OTLP export where afinar.check emitted score.value=1.0 on fail.
    span = json.loads(updated_jsonl.strip())
    rewritten = 0
    for attr in span["events"][0]["attributes"]:
        if attr["key"] == "gen_ai.evaluation.score.value":
            assert attr["value"] == {"doubleValue": 0.0}
            attr["value"] = {"doubleValue": 1.0}
            rewritten += 1
    assert rewritten == 1
    historical_jsonl = json.dumps(span) + "\n"
    historical_sel = select_traces(
        historical_jsonl.encode("utf-8"), pack_skill="pdf", include_all=False
    )
    assert historical_sel.traces_failed == 1
    assert len(historical_sel.cases) == 1
    assert historical_sel.cases[0].verdict.failed is True
    assert historical_sel.cases[0].verdict.source == "afinar"
