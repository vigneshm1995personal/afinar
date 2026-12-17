"""Export check-run history as OTLP GenAI spans (Kubit-compatible JSONL)."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Literal

import afinar
from afinar.errors import AfinarError
from afinar.history import load_all_history
from afinar.redact import redact_harness_text
from afinar.report.dicts import hydrate_report_spans
from afinar.spans import (
    OtlpEvent,
    OtlpKeyValue,
    attr_map,
    make_event,
    otlp_attributes,
)

MAX_LINE_BYTES: Final = 4_194_304
MAX_FILE_BYTES: Final = 314_572_800
FIELD_MAX_BYTES: Final = 1_000_000
MIN_TRUNCATE_BYTES: Final = 256
TRUNCATION_MARKER_PREFIX: Final = "...[afinar: truncated "
EVAL_EVENT_NAME: Final = "gen_ai.evaluation.result"
EVAL_NAME_OVERALL: Final = "afinar.check"
SCOPE_NAME: Final = "afinar"
MAX_CHECKS_IN_EVENT: Final = 50
CHECK_HEADLINE_MAX_BYTES: Final = 500
REASON_STATUS_MAX_BYTES: Final = 1024
ExportFormat = Literal["otlp-jsonl", "otlp-json"]
EXPORT_FORMATS: Final = ("otlp-jsonl", "otlp-json")
HARNESS_SYSTEM: Final[Mapping[str, str]] = {
    "cursor-agent": "cursor",
    "cursor": "cursor",
    "claude": "anthropic",
    "claude-code": "anthropic",
    "codex": "openai",
}
JSON_STRING_KEYS: Final = frozenset(
    {"gen_ai.input.messages", "gen_ai.output.messages", "afinar.evaluation.checks"}
)
PROTECTED_KEYS: Final = frozenset(
    {
        "afinar.run.id",
        "afinar.case.id",
        "afinar.skill.name",
        "gen_ai.operation.name",
        "gen_ai.tool.name",
        "gen_ai.evaluation.name",
        "afinar.dropped_attributes",
    }
)
FLAT_SPAN_KEYS: Final = frozenset(
    {
        "traceId",
        "spanId",
        "parentSpanId",
        "name",
        "kind",
        "startTimeUnixNano",
        "endTimeUnixNano",
        "status",
        "attributes",
        "events",
        "links",
        "traceState",
        "flags",
        "droppedAttributesCount",
        "droppedEventsCount",
        "droppedLinksCount",
        "resource",
        "scope",
    }
)

_SPAN_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_DIGITS_RE = re.compile(r"^[0-9]+$")
_INT_VALUE_RE = re.compile(r"^-?[0-9]+$")

EXPORTER_OWNED_SPAN_KEYS = frozenset(
    {
        "gen_ai.system",
        "gen_ai.provider.name",
        "afinar.skill.name",
        "afinar.case.id",
        "afinar.run.id",
        "gen_ai.operation.name",
        "gen_ai.agent.name",
        "gen_ai.request.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "afinar.harness",
        "afinar.run.tryout",
        "afinar.case.prompt",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "afinar.truncated",
    }
)

REDACT_STRING_ATTRS = frozenset(
    {
        "gen_ai.tool.call.arguments",
        "error.message",
        "gen_ai.assistant.message",
        "file.paths",
    }
)


class OtlpExportError(AfinarError):
    exit_code = 2


@dataclass
class ExportResult:
    resource: dict[str, Any]
    scope: dict[str, Any]
    spans: list[dict[str, Any]]
    run_ids: list[str]
    trace_count: int
    truncated_span_count: int
    skipped_rows: int
    skipped_tasks: int


def trace_id_for(run_id: str, case_id: str) -> str:
    tid = hashlib.sha256(f"afinar:{run_id}:{case_id}".encode()).hexdigest()[:32]
    if tid == "0" * 32:
        tid = tid[:-1] + "1"
    return tid


def span_id_for(run_id: str, case_id: str, index: int) -> str:
    sid = hashlib.sha256(f"afinar:{run_id}:{case_id}:{index}".encode()).hexdigest()[:16]
    if sid == "0" * 16:
        sid = sid[:-1] + "1"
    return sid


def truncate_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text, False
    keep = max(0, max_bytes - 64)
    head = raw[:keep].decode("utf-8", errors="ignore")
    omitted = len(raw) - len(head.encode("utf-8"))
    return head + f"{TRUNCATION_MARKER_PREFIX}{omitted} bytes]", True


def encode_line(obj: Mapping[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _ts_ns(ts: str) -> int:
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.UTC)
    return int(dt.timestamp() * 1_000_000) * 1000


def failure_reason(task: Mapping[str, Any]) -> str:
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


def evaluation_events(task: Mapping[str, Any], *, time_ns: int) -> list[OtlpEvent]:
    case_id = str(task.get("id") or "")
    status = str(task.get("status") or "").strip().lower()
    if status == "not scored":
        overall_label = "not_scored"
    elif status in {"pass", "fail", "unsure"}:
        overall_label = status
    else:
        overall_label = _label_of(task.get("passed"))

    passed = task.get("passed")
    scores = task.get("scores") if isinstance(task.get("scores"), list) else []
    overall_score: float | None
    if passed is None:
        overall_score = None
    elif scores:
        overall_score = round(
            sum(1 for s in scores if isinstance(s, dict) and s.get("passed") is True)
            / len(scores),
            4,
        )
    else:
        overall_score = 1.0 if passed else 0.0

    reason_raw = failure_reason(task)
    reason_redacted, _ = truncate_utf8(
        redact_harness_text(reason_raw), FIELD_MAX_BYTES
    )

    checks_payload = []
    for score in scores[:MAX_CHECKS_IN_EVENT]:
        if not isinstance(score, dict):
            continue
        headline, _ = truncate_utf8(
            str(score.get("headline") or ""), CHECK_HEADLINE_MAX_BYTES
        )
        checks_payload.append(
            {
                "scorer": str(score.get("scorer") or "check"),
                "passed": score.get("passed"),
                "headline": headline,
            }
        )

    overall_attrs: dict[str, Any] = {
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
        attrs: dict[str, Any] = {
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
    stored: list[OtlpKeyValue], exporter: Mapping[str, Any]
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
    row: Mapping[str, Any],
    task: Mapping[str, Any],
    *,
    skill: str,
    labels: bool,
    trace_key: str,
) -> list[dict[str, Any]]:
    run_id = str(row["run_id"])
    case_id = str(task["id"])
    tid = trace_id_for(run_id, trace_key)
    report = row.get("report") if isinstance(row.get("report"), dict) else {}
    harness = (
        str(report.get("harness") or (row.get("config") or {}).get("harness") or "")
        .strip()
        .lower()
    )
    system = HARNESS_SYSTEM.get(harness)
    model = None
    for source in ((row.get("config") or {}), (report.get("config") or {})):
        if isinstance(source, dict):
            m = source.get("model")
            if isinstance(m, str) and m.strip():
                model = m.strip()
                break
    usage = task.get("usage") if isinstance(task.get("usage"), dict) else {}
    in_tok = usage.get("tokens_in")
    out_tok = usage.get("tokens_out")
    if not isinstance(in_tok, int) or isinstance(in_tok, bool):
        in_tok = None
    if not isinstance(out_tok, int) or isinstance(out_tok, bool):
        out_tok = None

    stored = [s for s in (task.get("spans") or []) if isinstance(s, dict)]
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

    spans: list[dict[str, Any]] = []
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
        assistant_text, cut_a = truncate_utf8(
            redact_harness_text(assistant_text), FIELD_MAX_BYTES
        )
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
                new_attrs.append(item)
        span["attributes"] = new_attrs

    common: dict[str, Any] = {}
    if system:
        common["gen_ai.system"] = system
        common["gen_ai.provider.name"] = system
    common["afinar.skill.name"] = skill
    common["afinar.case.id"] = case_id
    common["afinar.run.id"] = run_id

    root_only: dict[str, Any] = {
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
        stored_attrs = span.get("attributes") if isinstance(span.get("attributes"), list) else []
        exporter = dict(common)
        if span is root:
            exporter.update(root_only)
        span["attributes"] = _merge_exporter_attrs(stored_attrs, exporter)
        span.setdefault("kind", 1)
        span.setdefault("name", "eval.check")

    passed = task.get("passed")
    if passed is False:
        msg, _ = truncate_utf8(failure_reason(task), REASON_STATUS_MAX_BYTES)
        status: dict[str, Any] = {"code": 2}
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

    ordered: list[dict[str, Any]] = []
    for span in spans:
        out: dict[str, Any] = {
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


def collect_export(
    pack_root: Path, *, run_id: str | None = None, labels: bool = True
) -> ExportResult:
    rows = load_all_history(pack_root, require_readable=True)
    skipped_rows = 0
    skipped_tasks = 0
    run_rows: list[dict[str, Any]] = []
    for row in rows:
        if row.get("kind", "run") != "run":
            continue
        if run_id is not None and str(row.get("run_id")) != run_id:
            continue
        run_rows.append(row)
    if run_id is not None and not run_rows:
        raise OtlpExportError(
            f"No run {run_id} in this pack's history.",
            hint="Run `afinar history` to list run ids.",
            exit_code=2,
        )

    resource = {
        "attributes": otlp_attributes(
            {
                "service.name": "afinar",
                "service.version": afinar.__version__,
                "telemetry.sdk.name": "afinar",
                "telemetry.sdk.language": "python",
            }
        )
    }
    scope = {"name": SCOPE_NAME, "version": afinar.__version__}

    fitted_spans: list[dict[str, Any]] = []
    truncated_span_count = 0
    trace_ids: set[str] = set()
    run_ids_out: list[str] = []
    seen_cases: dict[tuple[str, str], int] = {}

    for row in run_rows:
        report = row.get("report")
        if not isinstance(report, dict) or not isinstance(report.get("tasks"), list):
            skipped_rows += 1
            continue
        report = hydrate_report_spans(copy.deepcopy(report))
        skill = str(report.get("skill") or "").strip() or pack_root.name
        rid = str(row.get("run_id") or "")
        for task in report["tasks"]:
            if not isinstance(task, dict):
                skipped_tasks += 1
                continue
            if task.get("skipped") is True:
                skipped_tasks += 1
                continue
            case_id = str(task.get("id") or "").strip()
            if not case_id:
                skipped_tasks += 1
                continue
            key = (rid, case_id)
            n = seen_cases.get(key, 0) + 1
            seen_cases[key] = n
            trace_key = case_id if n == 1 else f"{case_id}#{n}"
            spans = task_to_otlp_spans(
                row, task, skill=skill, labels=labels, trace_key=trace_key
            )
            if not spans:
                skipped_tasks += 1
                continue
            if rid and rid not in run_ids_out:
                run_ids_out.append(rid)
            for span in spans:
                flat = flat_span(span, resource, scope)
                fitted, truncated = fit_flat_span(flat)
                if truncated or any(
                    isinstance(a, dict)
                    and a.get("key") == "afinar.truncated"
                    and isinstance(a.get("value"), dict)
                    and a["value"].get("boolValue") is True
                    for a in fitted.get("attributes") or []
                ):
                    truncated_span_count += 1
                trace_ids.add(str(fitted.get("traceId")))
                stripped = {k: v for k, v in fitted.items() if k not in {"resource", "scope"}}
                fitted_spans.append(stripped)

    return ExportResult(
        resource=resource,
        scope=scope,
        spans=fitted_spans,
        run_ids=run_ids_out,
        trace_count=len(trace_ids),
        truncated_span_count=truncated_span_count,
        skipped_rows=skipped_rows,
        skipped_tasks=skipped_tasks,
    )


def flat_span(
    span: Mapping[str, Any],
    resource: Mapping[str, Any],
    scope: Mapping[str, Any],
) -> dict[str, Any]:
    out = dict(span)
    out["resource"] = dict(resource)
    out["scope"] = dict(scope)
    return out


def _string_slots(flat: Mapping[str, Any]) -> list[tuple[list[Any], int, str, str]]:
    slots: list[tuple[list[Any], int, str, str]] = []

    def walk(container: list[Any]) -> None:
        for idx, item in enumerate(container):
            if not isinstance(item, dict):
                continue
            key = item.get("key")
            val = item.get("value")
            if not isinstance(key, str) or not isinstance(val, dict):
                continue
            if "stringValue" in val and key not in PROTECTED_KEYS:
                slots.append((container, idx, key, str(val["stringValue"])))

    attrs = flat.get("attributes")
    if isinstance(attrs, list):
        walk(attrs)
    events = flat.get("events")
    if isinstance(events, list):
        for ev in events:
            if isinstance(ev, dict) and isinstance(ev.get("attributes"), list):
                walk(ev["attributes"])
    return slots


def fit_flat_span(
    flat: Mapping[str, Any], *, limit: int = MAX_LINE_BYTES
) -> tuple[dict[str, Any], bool]:
    out = copy.deepcopy(flat)
    truncated = False
    dropped: list[str] = []
    for _ in range(64):
        size = len(encode_line(out).encode("utf-8"))
        if size <= limit:
            if dropped:
                _set_dropped_attr(out, dropped)
            return out, truncated
        slots = _string_slots(out)
        if not slots:
            raise OtlpExportError(
                "A span is larger than 4 MB and cannot be shrunk.", exit_code=1
            )
        pick_idx = max(
            range(len(slots)),
            key=lambda i: (len(slots[i][3].encode("utf-8")), -i),
        )
        container, index, key, value = slots[pick_idx]
        vbytes = len(value.encode("utf-8"))
        if key in JSON_STRING_KEYS or vbytes <= MIN_TRUNCATE_BYTES:
            del container[index]
            dropped.append(key)
        else:
            budget = max(
                MIN_TRUNCATE_BYTES,
                min(vbytes // 2, vbytes - (size - limit) - 1024),
            )
            new_value, _ = truncate_utf8(value, budget)
            container[index] = {
                "key": key,
                "value": {"stringValue": new_value},
            }
        if not truncated:
            truncated = True
            _set_bool_attr(out, "afinar.truncated", True)
        if dropped:
            _set_dropped_attr(out, dropped)
    raise OtlpExportError(
        "A span is larger than 4 MB and cannot be shrunk.", exit_code=1
    )


def _set_bool_attr(flat: dict[str, Any], key: str, value: bool) -> None:
    attrs = flat.setdefault("attributes", [])
    if not isinstance(attrs, list):
        return
    for item in attrs:
        if isinstance(item, dict) and item.get("key") == key:
            item["value"] = {"boolValue": value}
            return
    attrs.append({"key": key, "value": {"boolValue": value}})


def _set_dropped_attr(flat: dict[str, Any], dropped: list[str]) -> None:
    attrs = flat.setdefault("attributes", [])
    if not isinstance(attrs, list):
        return
    text = ",".join(sorted(set(dropped)))
    for item in attrs:
        if isinstance(item, dict) and item.get("key") == "afinar.dropped_attributes":
            item["value"] = {"stringValue": text}
            return
    attrs.append({"key": "afinar.dropped_attributes", "value": {"stringValue": text}})


def render_jsonl(result: ExportResult) -> str:
    lines = []
    for span in result.spans:
        flat = flat_span(span, result.resource, result.scope)
        lines.append(encode_line(flat) + "\n")
    return "".join(lines)


def render_envelope(result: ExportResult) -> str:
    doc = {
        "resourceSpans": [
            {
                "resource": result.resource,
                "scopeSpans": [{"scope": result.scope, "spans": result.spans}],
            }
        ]
    }
    return encode_line(doc) + "\n"


def envelope_batches(
    result: ExportResult, *, max_spans: int = 512, max_bytes: int = 4_000_000
) -> list[dict[str, Any]]:
    batches: list[dict[str, Any]] = []
    batch_spans: list[dict[str, Any]] = []
    running = 0
    for span in result.spans:
        span_bytes = len(encode_line(span).encode("utf-8"))
        if batch_spans and (
            len(batch_spans) >= max_spans
            or running + span_bytes > max_bytes
        ):
            batches.append(
                {
                    "resourceSpans": [
                        {
                            "resource": result.resource,
                            "scopeSpans": [
                                {"scope": result.scope, "spans": batch_spans}
                            ],
                        }
                    ]
                }
            )
            batch_spans = []
            running = 0
        batch_spans.append(span)
        running += span_bytes
    if batch_spans:
        batches.append(
            {
                "resourceSpans": [
                    {
                        "resource": result.resource,
                        "scopeSpans": [{"scope": result.scope, "spans": batch_spans}],
                    }
                ]
            }
        )
    return batches


def kubit_line_problems(line: str) -> list[str]:
    problems: list[str] = []
    raw = line.rstrip("\n").encode("utf-8")
    if len(raw) > MAX_LINE_BYTES:
        problems.append(f"line exceeds {MAX_LINE_BYTES} bytes")
        return problems
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        problems.append("invalid JSON")
        return problems
    if not isinstance(obj, dict):
        problems.append("root must be an object")
        return problems
    for key in obj:
        if key not in FLAT_SPAN_KEYS:
            problems.append(f"unexpected top-level key {key!r}")
    tid = str(obj.get("traceId") or "")
    if not _TRACE_ID_RE.match(tid) or tid == "0" * 32:
        problems.append("invalid traceId")
    sid = str(obj.get("spanId") or "")
    if not _SPAN_ID_RE.match(sid) or sid == "0" * 16:
        problems.append("invalid spanId")
    parent = obj.get("parentSpanId")
    if parent is not None and parent != "":
        if not _SPAN_ID_RE.match(str(parent)):
            problems.append("invalid parentSpanId")
    start = str(obj.get("startTimeUnixNano") or "")
    end = str(obj.get("endTimeUnixNano") or "")
    if not _DIGITS_RE.match(start) or not _DIGITS_RE.match(end):
        problems.append("timestamps must be digit strings")
    elif int(end) < int(start):
        problems.append("endTimeUnixNano before startTimeUnixNano")
    if not isinstance(obj.get("resource"), dict) or not isinstance(obj.get("scope"), dict):
        problems.append("resource and scope must be objects")
    attrs = obj.get("attributes")
    if not isinstance(attrs, list):
        problems.append("attributes must be a list")
    else:
        problems.extend(_attr_problems(attrs))
    events = obj.get("events")
    if events is not None:
        if not isinstance(events, list):
            problems.append("events must be a list")
        else:
            for ev in events:
                if not isinstance(ev, dict):
                    problems.append("event must be an object")
                    continue
                if not isinstance(ev.get("name"), str):
                    problems.append("event missing name")
                t = str(ev.get("timeUnixNano") or "")
                if not _DIGITS_RE.match(t):
                    problems.append("event timeUnixNano must be digits")
                if isinstance(ev.get("attributes"), list):
                    problems.extend(_attr_problems(ev["attributes"]))
    return problems


def _attr_problems(attrs: list[Any]) -> list[str]:
    out: list[str] = []
    for item in attrs:
        if not isinstance(item, dict):
            out.append("attribute must be an object")
            continue
        if not isinstance(item.get("key"), str):
            out.append("attribute missing key")
            continue
        val = item.get("value")
        if not isinstance(val, dict):
            out.append("attribute value must be an object")
            continue
        keys = [k for k in val if k.endswith("Value")]
        if len(keys) != 1:
            out.append("attribute value must have exactly one *Value key")
            continue
        if keys[0] == "intValue" and not _INT_VALUE_RE.match(str(val["intValue"])):
            out.append("intValue must be a digit string")
    return out