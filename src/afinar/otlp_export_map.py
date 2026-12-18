"""Map check-run tasks to OTLP spans."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final

from afinar.otlp_export_fit import (
    CHECK_HEADLINE_MAX_BYTES,
    FIELD_MAX_BYTES,
    REASON_STATUS_MAX_BYTES,
    truncate_utf8,
)
from afinar.otlp_export_ids import span_id_for, trace_id_for
from afinar.redact import redact_harness_text
from afinar.spans import OtlpEvent, OtlpKeyValue, attr_map, make_event, otlp_attributes

EVAL_EVENT_NAME: Final = "gen_ai.evaluation.result"
EVAL_NAME_OVERALL: Final = "afinar.check"
MAX_CHECKS_IN_EVENT: Final = 50
HARNESS_SYSTEM: Final = {
    "cursor-agent": "cursor",
    "cursor": "cursor",
    "claude": "anthropic",
    "claude-code": "anthropic",
    "codex": "openai",
}
REDACT_STRING_ATTRS = frozenset(
    {
        "gen_ai.tool.call.arguments",
        "error.message",
        "gen_ai.assistant.message",
        "file.paths",
    }
)
_SPAN_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_DIGITS_RE = re.compile(r"^[0-9]+$")


def _ts_ns(ts: str) -> int:
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp() * 1_000_000) * 1000


def failure_reason(task: Mapping[str, object]) -> str:
    failures = task.get("failures")
    if isinstance(failures, list) and failures:
        parts = [str(x).strip() for x in failures if str(x).strip()]
        if parts:
            return "; ".join(parts)
    scores = task.get("scores")
    if isinstance(scores, list):
        for score in scores:
            if not isinstance(score, dict):
                continue
            if score.get("passed") is False:
                headline = str(score.get("headline") or "").strip()
                detail = str(score.get("detail") or "").strip()
                return headline or detail
    return ""


def _label_of(passed: object) -> str:
    if passed is True:
        return "pass"
    if passed is False:
        return "fail"
    return "not_scored"


def evaluation_events(task: Mapping[str, object], *, time_ns: int) -> list[OtlpEvent]:
    case_id = str(task.get("id") or "")
    status = str(task.get("status") or "").strip().lower()
    if status == "not scored":
        overall_label = "not_scored"
    elif status in {"pass", "fail", "unsure"}:
        overall_label = status
    else:
        overall_label = _label_of(task.get("passed"))

    passed = task.get("passed")
    raw_scores = task.get("scores")
    scores: list[Any] = raw_scores if isinstance(raw_scores, list) else []
    overall_score: float | None
    if passed is None:
        overall_score = None
    elif scores:
        overall_score = round(
            sum(1 for s in scores if isinstance(s, dict) and s.get("passed") is True) / len(scores),
            4,
        )
    else:
        overall_score = 1.0 if passed else 0.0

    reason_raw = failure_reason(task)
    reason_redacted, _ = truncate_utf8(redact_harness_text(reason_raw), FIELD_MAX_BYTES)

    checks_payload = []
    for score in scores[:MAX_CHECKS_IN_EVENT]:
        if not isinstance(score, dict):
            continue
        headline, _ = truncate_utf8(str(score.get("headline") or ""), CHECK_HEADLINE_MAX_BYTES)
        checks_payload.append(
            {
                "scorer": str(score.get("scorer") or "check"),
                "passed": score.get("passed"),
                "headline": headline,
            }
        )

    overall_attrs: dict = {
        "gen_ai.evaluation.name": EVAL_NAME_OVERALL,
        "gen_ai.evaluation.score.label": overall_label,
        "afinar.case.id": case_id,
    }
    if overall_score is not None:
        overall_attrs["gen_ai.evaluation.score.value"] = overall_score
    if reason_redacted:
        overall_attrs["gen_ai.evaluation.explanation"] = reason_redacted
    if isinstance(passed, bool):
        overall_attrs["afinar.evaluation.passed"] = passed
    if checks_payload:
        overall_attrs["afinar.evaluation.checks"] = json.dumps(
            checks_payload, ensure_ascii=False, separators=(",", ":")
        )

    events: list[OtlpEvent] = [
        make_event(EVAL_EVENT_NAME, time_ns=time_ns, attributes=overall_attrs)
    ]

    for score in scores:
        if not isinstance(score, dict):
            continue
        scorer = str(score.get("scorer") or "check")
        sp = score.get("passed")
        expl_raw = str(score.get("headline") or score.get("detail") or "")
        expl, _ = truncate_utf8(redact_harness_text(expl_raw), FIELD_MAX_BYTES)
        attrs: dict = {
            "gen_ai.evaluation.name": f"afinar.check.{scorer}",
            "gen_ai.evaluation.score.label": _label_of(sp),
        }
        if sp is not None:
            attrs["gen_ai.evaluation.score.value"] = 1.0 if sp else 0.0
        if expl:
            attrs["gen_ai.evaluation.explanation"] = expl
        events.append(make_event(EVAL_EVENT_NAME, time_ns=time_ns, attributes=attrs))
    return events


def _attr_list_from_dict(attrs: dict[str, OtlpKeyValue]) -> list[OtlpKeyValue]:
    return list(attrs.values())


def _set_attr(attrs: dict[str, OtlpKeyValue], key: str, value: Any) -> None:
    if value is None:
        attrs.pop(key, None)
        return
    if isinstance(value, bool):
        attrs[key] = {"key": key, "value": {"boolValue": value}}
    elif isinstance(value, int) and not isinstance(value, bool):
        attrs[key] = {"key": key, "value": {"intValue": str(value)}}
    elif isinstance(value, float):
        attrs[key] = {"key": key, "value": {"doubleValue": value}}
    else:
        attrs[key] = {"key": key, "value": {"stringValue": str(value)}}


def _merge_exporter_attrs(
    stored: list[OtlpKeyValue], exporter: Mapping[str, object]
) -> list[OtlpKeyValue]:
    order: list[str] = []
    by_key: dict[str, OtlpKeyValue] = {}
    for item in stored:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        if not isinstance(key, str):
            continue
        order.append(key)
        by_key[key] = item
    present = set(by_key)
    for key, value in exporter.items():
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        if key in by_key:
            _set_attr(by_key, key, value)
        else:
            order.append(key)
            _set_attr(by_key, key, value)
            present.add(key)
    return [by_key[k] for k in order if k in by_key]


def task_to_otlp_spans(
    row: Mapping[str, object],
    task: Mapping[str, object],
    *,
    skill: str,
    labels: bool,
    trace_key: str,
) -> list[dict]:
    run_id = str(row["run_id"])
    case_id = str(task["id"])
    tid = trace_id_for(run_id, trace_key)
    report_raw = row.get("report")
    report: dict = report_raw if isinstance(report_raw, dict) else {}
    config_raw = row.get("config")
    row_config: dict = config_raw if isinstance(config_raw, dict) else {}
    harness = str(report.get("harness") or row_config.get("harness") or "").strip().lower()
    system = HARNESS_SYSTEM.get(harness)
    model = None
    report_config_raw = report.get("config")
    report_config: dict = report_config_raw if isinstance(report_config_raw, dict) else {}
    for source in (row_config, report_config):
        if isinstance(source, dict):
            m = source.get("model")
            if isinstance(m, str) and m.strip():
                model = m.strip()
                break
    usage_raw = task.get("usage")
    usage: dict = usage_raw if isinstance(usage_raw, dict) else {}
    in_tok = usage.get("tokens_in")
    out_tok = usage.get("tokens_out")
    if not isinstance(in_tok, int) or isinstance(in_tok, bool):
        in_tok = None
    if not isinstance(out_tok, int) or isinstance(out_tok, bool):
        out_tok = None

    spans_raw = task.get("spans")
    stored = [s for s in (spans_raw if isinstance(spans_raw, list) else []) if isinstance(s, dict)]
    root_ts_ns: int | None = None
    try:
        root_ts_ns = _ts_ns(str(row["ts"]))
    except (ValueError, TypeError, KeyError):
        root_ts_ns = None

    if not stored:
        if root_ts_ns is None:
            return []
        stored = [
            {
                "traceId": tid,
                "spanId": span_id_for(run_id, trace_key, 0),
                "name": "eval.check",
                "kind": 1,
                "startTimeUnixNano": str(root_ts_ns),
                "endTimeUnixNano": str(root_ts_ns),
                "status": {"code": 0},
                "attributes": otlp_attributes({"gen_ai.operation.name": "invoke_agent"}),
            }
        ]

    id_map: dict[str, str] = {}
    seen_ids: set[str] = set()

    def remap_id(old: str, index: int) -> str:
        if _SPAN_ID_RE.match(old) and old != "0" * 16 and old not in seen_ids:
            seen_ids.add(old)
            return old
        new = span_id_for(run_id, trace_key, index)
        id_map[old] = new
        seen_ids.add(new)
        return new

    spans: list[dict] = []
    for i, raw in enumerate(stored):
        span = copy.deepcopy(raw)
        old_sid = str(span.get("spanId") or "")
        new_sid = remap_id(old_sid, i) if old_sid else span_id_for(run_id, trace_key, i)
        if old_sid and new_sid != old_sid:
            id_map[old_sid] = new_sid
        span["spanId"] = new_sid
        span["traceId"] = tid
        spans.append(span)

    for span in spans:
        parent = span.get("parentSpanId")
        if isinstance(parent, str) and parent.strip():
            mapped = id_map.get(parent, parent)
            if mapped in {s["spanId"] for s in spans}:
                span["parentSpanId"] = mapped
            else:
                span.pop("parentSpanId", None)

    root_start = str(spans[0].get("startTimeUnixNano") or "")
    if not _DIGITS_RE.match(root_start):
        root_start = str(root_ts_ns or 0)
        spans[0]["startTimeUnixNano"] = root_start

    for span in spans:
        start = str(span.get("startTimeUnixNano") or "")
        end = str(span.get("endTimeUnixNano") or "")
        if not _DIGITS_RE.match(start):
            start = root_start
            span["startTimeUnixNano"] = start
        if not _DIGITS_RE.match(end):
            end = start
            span["endTimeUnixNano"] = end
        if int(end) < int(start):
            span["endTimeUnixNano"] = start

    root = next(
        (s for s in spans if "parentSpanId" not in s),
        spans[0],
    )

    stage_truncated = False
    prompt = str(task.get("prompt") or "")
    prompt_capped, cut_p = truncate_utf8(prompt, FIELD_MAX_BYTES)
    stage_truncated = stage_truncated or cut_p

    assistant_text = ""
    if spans:
        last = spans[-1]
        assistant_text = str(attr_map(last).get("gen_ai.assistant.message") or "")
    if assistant_text:
        assistant_text, cut_a = truncate_utf8(redact_harness_text(assistant_text), FIELD_MAX_BYTES)
        stage_truncated = stage_truncated or cut_a

    for span in spans:
        attrs_list = span.get("attributes")
        if not isinstance(attrs_list, list):
            attrs_list = []
        new_attrs: list[OtlpKeyValue] = []
        for item in attrs_list:
            if not isinstance(item, dict):
                continue
            key = item.get("key")
            if not isinstance(key, str):
                continue
            val = item.get("value")
            if isinstance(val, dict) and "stringValue" in val and key in REDACT_STRING_ATTRS:
                text = val["stringValue"]
                text = redact_harness_text(text)
                text, cut = truncate_utf8(text, FIELD_MAX_BYTES)
                stage_truncated = stage_truncated or cut
                new_attrs.append({"key": key, "value": {"stringValue": text}})
            else:
                new_attrs.append(item)  # type: ignore[arg-type]  # OTLP attr row shape
        span["attributes"] = new_attrs

    common: dict = {}
    if system:
        common["gen_ai.system"] = system
        common["gen_ai.provider.name"] = system
    common["afinar.skill.name"] = skill
    common["afinar.case.id"] = case_id
    common["afinar.run.id"] = run_id

    root_only: dict = {
        "gen_ai.operation.name": "invoke_agent",
        "gen_ai.agent.name": harness or None,
        "gen_ai.request.model": model,
        "gen_ai.usage.input_tokens": in_tok,
        "gen_ai.usage.output_tokens": out_tok,
        "afinar.harness": harness or None,
        "afinar.case.prompt": prompt_capped,
        "gen_ai.input.messages": json.dumps(
            [
                {
                    "role": "user",
                    "parts": [{"type": "text", "content": prompt_capped}],
                }
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    }
    if row.get("tryout") is True:
        root_only["afinar.run.tryout"] = True
    if assistant_text:
        root_only["gen_ai.output.messages"] = json.dumps(
            [
                {
                    "role": "assistant",
                    "parts": [{"type": "text", "content": assistant_text}],
                    "finish_reason": "stop",
                }
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
    if stage_truncated:
        root_only["afinar.truncated"] = True

    for span in spans:
        stored_raw = span.get("attributes")
        stored_attrs: list[OtlpKeyValue] = stored_raw if isinstance(stored_raw, list) else []
        exporter = dict(common)
        if span is root:
            exporter.update(root_only)
        span["attributes"] = _merge_exporter_attrs(stored_attrs, exporter)
        span.setdefault("kind", 1)
        span.setdefault("name", "eval.check")

    passed = task.get("passed")
    if passed is False:
        msg, _ = truncate_utf8(failure_reason(task), REASON_STATUS_MAX_BYTES)
        status: dict = {"code": 2}
        if msg:
            status["message"] = msg
        root["status"] = status
    elif passed is True:
        root["status"] = {"code": 1}
    else:
        root["status"] = {"code": 0}

    if labels:
        end_ns = int(str(root.get("endTimeUnixNano") or "0"))
        root["events"] = evaluation_events(task, time_ns=end_ns)
    else:
        root.pop("events", None)
        for span in spans:
            span.pop("events", None)

    ordered: list[dict] = []
    for span in spans:
        out: dict = {
            "traceId": span["traceId"],
            "spanId": span["spanId"],
            "name": span.get("name", "eval.check"),
            "kind": span.get("kind", 1),
            "startTimeUnixNano": span["startTimeUnixNano"],
            "endTimeUnixNano": span["endTimeUnixNano"],
            "status": span.get("status", {"code": 0}),
            "attributes": span.get("attributes") or [],
        }
        if "parentSpanId" in span:
            out["parentSpanId"] = span["parentSpanId"]
        if "events" in span:
            out["events"] = span["events"]
        ordered.append(out)
    return ordered
