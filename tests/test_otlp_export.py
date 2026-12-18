"""OTLP export from check history (§4.3)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from afinar.allow_root import set_cli_allow_root
from afinar.otlp_export import (
    EVAL_EVENT_NAME,
    MAX_LINE_BYTES,
    OtlpExportError,
    collect_export,
    encode_line,
    envelope_batches,
    evaluation_events,
    failure_reason,
    fit_flat_span,
    flat_span,
    kubit_line_problems,
    render_envelope,
    render_jsonl,
    span_id_for,
    trace_id_for,
    truncate_utf8,
)

ROOT = Path(__file__).resolve().parents[1]


def _pack(tmp_path: Path) -> Path:
    dest = tmp_path / "pdf"
    shutil.copytree(ROOT / "skills" / "pdf", dest, dirs_exist_ok=True)
    set_cli_allow_root(tmp_path)
    return dest


def _task(
    case_id: str,
    *,
    prompt: str = "Extract text from the PDF",
    passed: bool | None = False,
    status: str | None = None,
    failures: tuple[str, ...] = (),
    scores: list[dict[str, Any]] | None = None,
    spans: list[dict[str, Any]] | None = None,
    skipped: bool = False,
) -> dict[str, Any]:
    if status is None:
        if passed is True:
            st = "pass"
        elif passed is False:
            st = "fail"
        else:
            st = "not scored"
    else:
        st = status
    task: dict[str, Any] = {
        "id": case_id,
        "prompt": prompt,
        "passed": passed,
        "status": st,
        "skipped": skipped,
        "failures": list(failures),
        "scores": scores or [],
    }
    if spans is not None:
        task["spans"] = spans
    return task


def _row(
    run_id: str,
    tasks: list[dict[str, Any]],
    *,
    ts: str = "2026-01-02T12:00:00+00:00",
    harness: str = "cursor-agent",
    skill: str = "pdf",
) -> dict[str, Any]:
    return {
        "ts": ts,
        "kind": "run",
        "run_id": run_id,
        "passed": all(t.get("passed") is not False for t in tasks),
        "report": {"skill": skill, "harness": harness, "tasks": tasks},
        "config": {"harness": harness},
    }


def _write_history(pack: Path, rows: list[dict[str, Any]], name: str = "runs.jsonl") -> None:
    hist = pack / "evals" / "history"
    hist.mkdir(parents=True, exist_ok=True)
    with (hist / name).open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


def _stored_span(
    *,
    trace_id: str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    span_id: str = "bbbbbbbbbbbbbbbb",
) -> dict[str, Any]:
    return {
        "traceId": trace_id,
        "spanId": span_id,
        "name": "eval.check",
        "kind": 1,
        "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000001000000000",
        "status": {"code": 0},
        "attributes": [
            {
                "key": "gen_ai.assistant.message",
                "value": {"stringValue": "done"},
            }
        ],
    }


def test_trace_id_for_stable() -> None:
    assert trace_id_for("run1", "case-a") == trace_id_for("run1", "case-a")
    assert trace_id_for("run1", "case-a") != trace_id_for("run1", "case-b")


def test_trace_id_for_nonzero() -> None:
    tid = trace_id_for("x", "y")
    assert len(tid) == 32
    assert tid != "0" * 32


def test_span_id_for_stable() -> None:
    assert span_id_for("r", "c", 0) == span_id_for("r", "c", 0)
    assert span_id_for("r", "c", 0) != span_id_for("r", "c", 1)


def test_truncate_utf8_no_cut() -> None:
    text, cut = truncate_utf8("hello", 100)
    assert text == "hello"
    assert cut is False


def test_truncate_utf8_adds_marker() -> None:
    blob = "x" * 200
    text, cut = truncate_utf8(blob, 50)
    assert cut is True
    assert "...[afinar: truncated " in text


def test_encode_line_compact() -> None:
    assert encode_line({"a": 1, "b": "x"}) == '{"a":1,"b":"x"}'


def test_failure_reason_prefers_failures_list() -> None:
    task = {"failures": ["one", "two"], "scores": [{"passed": False, "headline": "nope"}]}
    assert failure_reason(task) == "one; two"


def test_failure_reason_from_scores() -> None:
    task = {"scores": [{"passed": False, "headline": "bad output"}]}
    assert failure_reason(task) == "bad output"


def test_evaluation_events_overall_and_scorers() -> None:
    task = _task(
        "c1",
        passed=False,
        scores=[
            {"scorer": "contains", "passed": False, "headline": "missing token"},
            {"scorer": "judge", "passed": True, "headline": "ok"},
        ],
    )
    events = evaluation_events(task, time_ns=99)
    assert events[0]["name"] == EVAL_EVENT_NAME
    overall = {a["key"]: a["value"] for a in events[0]["attributes"]}
    assert overall["gen_ai.evaluation.score.label"]["stringValue"] == "fail"
    assert overall["gen_ai.evaluation.score.value"]["doubleValue"] == 0.0
    assert overall["afinar.case.id"]["stringValue"] == "c1"
    assert len(events) == 3

    sub_contains = {a["key"]: a["value"] for a in events[1]["attributes"]}
    assert sub_contains["gen_ai.evaluation.name"]["stringValue"] == "afinar.check.contains"
    assert sub_contains["gen_ai.evaluation.score.label"]["stringValue"] == "fail"
    assert sub_contains["gen_ai.evaluation.score.value"]["doubleValue"] == 0.0

    sub_judge = {a["key"]: a["value"] for a in events[2]["attributes"]}
    assert sub_judge["gen_ai.evaluation.name"]["stringValue"] == "afinar.check.judge"
    assert sub_judge["gen_ai.evaluation.score.label"]["stringValue"] == "pass"
    assert sub_judge["gen_ai.evaluation.score.value"]["doubleValue"] == 1.0


def test_evaluation_events_passing_check() -> None:
    task = _task(
        "c-pass",
        passed=True,
        scores=[
            {"scorer": "contains", "passed": True, "headline": "found token"},
            {"scorer": "regex", "passed": True, "headline": "matched"},
        ],
    )
    events = evaluation_events(task, time_ns=100)
    overall = {a["key"]: a["value"] for a in events[0]["attributes"]}
    assert overall["gen_ai.evaluation.score.label"]["stringValue"] == "pass"
    assert overall["gen_ai.evaluation.score.value"]["doubleValue"] == 1.0
    assert overall["afinar.evaluation.passed"]["boolValue"] is True
    for ev in events[1:]:
        attrs = {a["key"]: a["value"] for a in ev["attributes"]}
        assert attrs["gen_ai.evaluation.score.label"]["stringValue"] == "pass"
        assert attrs["gen_ai.evaluation.score.value"]["doubleValue"] == 1.0


def test_evaluation_events_rubric_judge_failure_emits_zero(tmp_path: Path) -> None:
    """When programmatic checks pass but the rubric/judge fails, overall score.value is 0.0."""
    task = _task(
        "c-rubric-fail",
        passed=False,
        status="fail",
        failures=("Rubric failed: missing required disclaimer",),
        scores=[
            {"scorer": "contains", "passed": True, "headline": "contains passed"},
            {"scorer": "file_exists", "passed": True, "headline": "file created"},
        ],
        spans=[_stored_span()],
    )
    events = evaluation_events(task, time_ns=101)
    overall = {a["key"]: a["value"] for a in events[0]["attributes"]}
    assert overall["gen_ai.evaluation.name"]["stringValue"] == "afinar.check"
    assert overall["gen_ai.evaluation.score.label"]["stringValue"] == "fail"
    assert overall["gen_ai.evaluation.score.value"]["doubleValue"] == 0.0
    assert overall["afinar.evaluation.passed"]["boolValue"] is False
    for ev in events[1:]:
        attrs = {a["key"]: a["value"] for a in ev["attributes"]}
        assert attrs["gen_ai.evaluation.score.label"]["stringValue"] == "pass"
        assert attrs["gen_ai.evaluation.score.value"]["doubleValue"] == 1.0

    # Also verify end-to-end export emits 0.0 on the serialized span event.
    pack = _pack(tmp_path)
    _write_history(pack, [_row("run-rubric", [task])])
    result = collect_export(pack)
    assert len(result.spans) == 1
    ev0 = result.spans[0]["events"][0]
    ev0_attrs = {a["key"]: a["value"] for a in ev0["attributes"]}
    assert ev0_attrs["gen_ai.evaluation.score.label"]["stringValue"] == "fail"
    assert ev0_attrs["gen_ai.evaluation.score.value"]["doubleValue"] == 0.0


def test_evaluation_events_not_scored_and_unsure_omit_score_value() -> None:
    not_scored = _task(
        "c-ns",
        passed=None,
        status="not scored",
        scores=[
            {"scorer": "custom", "passed": None, "headline": "skipped"},
            {"scorer": "bad_type", "passed": "false", "headline": "non-bool"},
        ],
    )
    ns_events = evaluation_events(not_scored, time_ns=102)
    ns_overall = {a["key"]: a["value"] for a in ns_events[0]["attributes"]}
    assert ns_overall["gen_ai.evaluation.score.label"]["stringValue"] == "not_scored"
    assert "gen_ai.evaluation.score.value" not in ns_overall
    for ev in ns_events[1:]:
        attrs = {a["key"]: a["value"] for a in ev["attributes"]}
        assert attrs["gen_ai.evaluation.score.label"]["stringValue"] == "not_scored"
        assert "gen_ai.evaluation.score.value" not in attrs

    unsure = _task("c-unsure", passed=True, status="unsure")
    unsure_events = evaluation_events(unsure, time_ns=103)
    unsure_overall = {a["key"]: a["value"] for a in unsure_events[0]["attributes"]}
    assert unsure_overall["gen_ai.evaluation.score.label"]["stringValue"] == "unsure"
    assert "gen_ai.evaluation.score.value" not in unsure_overall


@pytest.mark.parametrize("status", ["pass", "unsure", "not scored", ""])
def test_evaluation_events_passed_false_overrides_status(status: str) -> None:
    task = _task(
        "c-override",
        passed=False,
        status=status,
        scores=[{"scorer": "contains", "passed": True, "headline": "ok"}],
    )
    events = evaluation_events(task, time_ns=104)
    overall = {a["key"]: a["value"] for a in events[0]["attributes"]}
    assert overall["gen_ai.evaluation.score.label"]["stringValue"] == "fail"
    assert overall["gen_ai.evaluation.score.value"]["doubleValue"] == 0.0


def test_evaluation_events_passed_true_emits_one_even_with_failing_subcheck() -> None:
    task = _task(
        "c-pass-advisory",
        passed=True,
        status="pass",
        scores=[
            {"scorer": "contains", "passed": True, "headline": "ok"},
            {"scorer": "advisory", "passed": False, "headline": "note"},
        ],
    )
    events = evaluation_events(task, time_ns=105)
    overall = {a["key"]: a["value"] for a in events[0]["attributes"]}
    assert overall["gen_ai.evaluation.score.label"]["stringValue"] == "pass"
    assert overall["gen_ai.evaluation.score.value"]["doubleValue"] == 1.0


def test_collect_export_empty_history_exit(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    result = collect_export(pack)
    assert result.spans == []
    assert result.run_ids == []


def test_collect_export_missing_run_id(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [_row("run-a", [_task("c1", passed=True, spans=[_stored_span()])])],
    )
    with pytest.raises(OtlpExportError, match="No run missing"):
        collect_export(pack, run_id="missing")


def test_collect_export_skips_task_without_id(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [
            _row(
                "run-a",
                [_task("", passed=True, spans=[_stored_span()])],
            )
        ],
    )
    result = collect_export(pack)
    assert result.spans == []
    assert result.skipped_tasks == 1


def test_collect_export_jsonl_kubit_clean(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [
            _row(
                "run-export-1",
                [
                    _task(
                        "extract-hello",
                        passed=False,
                        failures=("expected hello",),
                        spans=[_stored_span()],
                    )
                ],
            )
        ],
    )
    result = collect_export(pack)
    assert len(result.spans) == 1
    assert result.run_ids == ["run-export-1"]
    text = render_jsonl(result)
    for line in text.strip().splitlines():
        assert not kubit_line_problems(line)
        assert len(line.encode("utf-8")) <= MAX_LINE_BYTES


def test_collect_export_no_labels_omits_events(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [_row("run-a", [_task("c1", passed=False, spans=[_stored_span()])])],
    )
    result = collect_export(pack, labels=False)
    assert result.spans
    assert "events" not in result.spans[0]


def test_render_envelope_wraps_spans(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [_row("run-a", [_task("c1", passed=True, spans=[_stored_span()])])],
    )
    result = collect_export(pack)
    doc = json.loads(render_envelope(result))
    assert "resourceSpans" in doc
    spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert len(spans) == 1


def test_envelope_batches_respects_span_cap(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    tasks = [
        _task(f"c{i}", passed=True, spans=[_stored_span(span_id=f"{i:016x}")]) for i in range(3)
    ]
    _write_history(pack, [_row("run-a", tasks)])
    result = collect_export(pack)
    batches = envelope_batches(result, max_spans=2, max_bytes=10_000_000)
    assert len(batches) == 2
    total = sum(len(b["resourceSpans"][0]["scopeSpans"][0]["spans"]) for b in batches)
    assert total == len(result.spans)


def test_fit_flat_span_drops_oversized_json_attr() -> None:
    resource = {"attributes": []}
    scope = {"name": "afinar", "version": "0"}
    huge = "z" * (MAX_LINE_BYTES // 2)
    flat = flat_span(
        {
            "traceId": trace_id_for("r", "c"),
            "spanId": span_id_for("r", "c", 0),
            "name": "eval.check",
            "kind": 1,
            "startTimeUnixNano": "1",
            "endTimeUnixNano": "2",
            "status": {"code": 0},
            "attributes": [
                {"key": "gen_ai.input.messages", "value": {"stringValue": huge}},
                {"key": "gen_ai.output.messages", "value": {"stringValue": huge}},
                {"key": "afinar.case.prompt", "value": {"stringValue": "ok"}},
            ],
        },
        resource,
        scope,
    )
    fitted, truncated = fit_flat_span(flat)
    assert truncated or "afinar.dropped_attributes" in {
        a["key"] for a in fitted["attributes"] if isinstance(a, dict)
    }
    keys = {a["key"] for a in fitted["attributes"] if isinstance(a, dict)}
    assert "gen_ai.input.messages" not in keys
    assert "afinar.dropped_attributes" in keys
    assert len(encode_line(fitted).encode("utf-8")) <= MAX_LINE_BYTES


def test_collect_export_root_span_attributes(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [
            _row(
                "run-root",
                [
                    _task(
                        "extract-hello",
                        passed=False,
                        spans=[_stored_span()],
                    )
                ],
            )
        ],
    )
    result = collect_export(pack)
    from afinar.spans import attr_map

    root = next(s for s in result.spans if not s.get("parentSpanId"))
    attrs = attr_map(root)
    assert attrs.get("afinar.case.id") == "extract-hello"
    assert attrs.get("afinar.skill.name") == "pdf"
    assert attrs.get("afinar.case.prompt")


def test_root_status_error_when_task_failed(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [_row("run-a", [_task("c1", passed=False, spans=[_stored_span()])])],
    )
    result = collect_export(pack)
    root = result.spans[0]
    assert root["status"]["code"] == 2


def test_export_rewrites_trace_id_deterministic(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    old_trace = "cccccccccccccccccccccccccccccccc"
    _write_history(
        pack,
        [
            _row(
                "run-rew",
                [_task("c1", passed=True, spans=[_stored_span(trace_id=old_trace)])],
            )
        ],
    )
    result = collect_export(pack)
    expected = trace_id_for("run-rew", "c1")
    for span in result.spans:
        assert span["traceId"] == expected
        assert span["traceId"] != old_trace


def test_redacts_tool_arguments_not_case_prompt(tmp_path: Path) -> None:
    secret = "sk-test-secret-do-not-log"
    pack = _pack(tmp_path)
    secret_arg = f"token={secret}"
    stored = {
        "traceId": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "spanId": "cccccccccccccccc",
        "name": "tool.call",
        "kind": 1,
        "startTimeUnixNano": "1",
        "endTimeUnixNano": "2",
        "status": {"code": 0},
        "attributes": [
            {
                "key": "gen_ai.tool.call.arguments",
                "value": {"stringValue": secret_arg},
            }
        ],
    }
    prompt = f"Use key {secret} in the task"
    _write_history(
        pack,
        [
            _row(
                "run-red",
                [_task("c1", prompt=prompt, passed=False, spans=[stored])],
            )
        ],
    )
    result = collect_export(pack)
    from afinar.spans import attr_map

    root = next(s for s in result.spans if not s.get("parentSpanId"))
    root_attrs = attr_map(root)
    assert secret in str(root_attrs.get("afinar.case.prompt") or "")
    tool_args = str(root_attrs.get("gen_ai.tool.call.arguments") or "")
    if tool_args:
        assert secret not in tool_args
    else:
        assert secret not in json.dumps(result.spans)


def test_jsonl_matches_flattened_envelope(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    _write_history(
        pack,
        [_row("run-a", [_task("c1", passed=False, spans=[_stored_span()])])],
    )
    result = collect_export(pack)
    jsonl_ids = {s["traceId"] for s in result.spans}
    env = json.loads(render_envelope(result))
    env_spans = env["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert {s["traceId"] for s in env_spans} == jsonl_ids
    assert len(env_spans) == len(result.spans)


def test_kubit_line_problems_rejects_bad_trace_id() -> None:
    line = json.dumps(
        {
            "traceId": "not-hex",
            "spanId": "bbbbbbbbbbbbbbbb",
            "name": "n",
            "kind": 1,
            "startTimeUnixNano": "1",
            "endTimeUnixNano": "2",
            "status": {"code": 0},
            "attributes": [],
            "resource": {},
            "scope": {},
        }
    )
    assert "invalid traceId" in kubit_line_problems(line)
