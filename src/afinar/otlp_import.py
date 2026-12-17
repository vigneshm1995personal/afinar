"""Import OTLP traces into regression checks."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from afinar.errors import AfinarError
from afinar.otlp_export import TRUNCATION_MARKER_PREFIX
from afinar.pack_schema import case_id_slug
from afinar.spans import any_value_to_python

DEFAULT_FAILURE_LABELS: Final = frozenset(
    {
        "fail",
        "failed",
        "failure",
        "error",
        "incorrect",
        "wrong",
        "bad",
        "negative",
        "unresolved",
        "not_resolved",
        "not-resolved",
        "not resolved",
        "unsuccessful",
        "task_failed",
        "task_failure",
        "abandoned",
    }
)
FAILURE_LABEL_KEYS: Final = frozenset(
    {
        "gen_ai.evaluation.score.label",
        "afinar.evaluation.label",
        "evaluation.label",
        "label",
        "outcome",
        "task.outcome",
        "task.resolution",
        "task_resolution",
        "kubit.label",
        "kubit.task_resolution",
        "kubit.task.resolution",
        "polaris.label",
        "polaris.task_resolution",
        "polaris.task.resolution",
    }
)
FAILURE_LABEL_KEY_SUFFIXES: Final = (".task_resolution", ".task.resolution", ".resolution")
PASSED_KEYS: Final = frozenset(
    {
        "afinar.evaluation.passed",
        "gen_ai.evaluation.passed",
        "passed",
        "pass",
        "success",
        "task.success",
    }
)
SCORE_KEYS: Final = frozenset({"gen_ai.evaluation.score.value", "score"})
STATUS_ERROR_VALUES: Final = frozenset({2, "2", "STATUS_CODE_ERROR"})
STATUS_OK_VALUES: Final = frozenset({1, "1", "STATUS_CODE_OK"})
MAX_IMPORT_FILE_BYTES: Final = 314_572_800
RUBRIC_MAX_CHARS: Final = 2000
REASON_MAX_CHARS: Final = 500
TOOL_ERROR_MAX: Final = 5
TOOL_ERROR_MAX_CHARS: Final = 200
IMPORT_TAG: Final = "otlp-import"


class OtlpImportError(AfinarError):
    exit_code = 2


@dataclass(frozen=True)
class ParsedSpan:
    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    start_ns: int
    status_code: int | str | None
    status_message: str
    attributes: dict[str, Any]
    events: tuple[tuple[str, dict[str, Any]], ...]
    resource: dict[str, Any]


@dataclass(frozen=True)
class TraceVerdict:
    failed: bool
    source: Literal["afinar", "evaluation", "attribute", "status", "none"]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class TraceCase:
    trace_id: str
    case_id: str
    prompt: str
    skill: str | None
    verdict: TraceVerdict
    tool_names: tuple[str, ...]
    tool_errors: tuple[str, ...]
    source_case_id: str | None
    prompt_truncated: bool


@dataclass
class TraceSkip:
    trace_id: str
    reason: str


@dataclass
class TraceSelection:
    traces_total: int
    traces_failed: int
    cases: list[TraceCase] = field(default_factory=list)
    skipped: list[TraceSkip] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def parse_otlp_bytes(content: bytes) -> tuple[list[ParsedSpan], list[str]]:
    if len(content) > MAX_IMPORT_FILE_BYTES:
        raise OtlpImportError("Import file is larger than 300 MB.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise OtlpImportError("Import file must be UTF-8.") from exc
    warnings: list[str] = []
    spans: list[ParsedSpan] = []
    stripped = text.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            pass
        else:
            if isinstance(parsed, dict) and "resourceSpans" in parsed:
                _walk_envelope(parsed, spans, warnings, line_no=1)
            elif isinstance(parsed, dict) and "traceId" in parsed:
                _walk_flat(parsed, spans, warnings, line_no=1)
            elif isinstance(parsed, list):
                for i, item in enumerate(parsed, start=1):
                    if isinstance(item, dict) and "resourceSpans" in item:
                        _walk_envelope(item, spans, warnings, line_no=i)
                    elif isinstance(item, dict) and "traceId" in item:
                        _walk_flat(item, spans, warnings, line_no=i)
                    else:
                        raise OtlpImportError(
                            "Not OTLP JSON: expected resourceSpans or spans with traceId."
                        )
            else:
                raise OtlpImportError(
                    "Not OTLP JSON: expected resourceSpans or spans with traceId."
                )
            if not spans:
                raise OtlpImportError("No OTLP spans found.")
            return spans, warnings
    line_no = 0
    for line in text.splitlines():
        line_no += 1
        row = line.strip()
        if not row:
            continue
        try:
            obj = json.loads(row)
        except json.JSONDecodeError as exc:
            raise OtlpImportError(f"Line {line_no} is not valid JSON.") from exc
        if not isinstance(obj, dict):
            raise OtlpImportError(f"Line {line_no} is not an OTLP span or resourceSpans object.")
        if "resourceSpans" in obj:
            _walk_envelope(obj, spans, warnings, line_no=line_no)
        elif "traceId" in obj and "spanId" in obj:
            _walk_flat(obj, spans, warnings, line_no=line_no)
        else:
            raise OtlpImportError(
                f"Line {line_no} is not an OTLP span or resourceSpans object."
            )
    if not spans:
        raise OtlpImportError("No OTLP spans found.")
    return spans, warnings


def _attrs_to_dict(items: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        if not isinstance(key, str):
            continue
        val = any_value_to_python(item.get("value"))
        if val is not None:
            out[key] = val
    return out


def _events_tuple(span: Mapping[str, Any]) -> tuple[tuple[str, dict[str, Any]], ...]:
    raw = span.get("events")
    if not isinstance(raw, list):
        return ()
    out: list[tuple[str, dict[str, Any]]] = []
    for ev in raw:
        if not isinstance(ev, dict):
            continue
        name = str(ev.get("name") or "")
        out.append((name, _attrs_to_dict(ev.get("attributes"))))
    return tuple(out)


def _parse_span_dict(
    span: Mapping[str, Any],
    resource_attrs: dict[str, Any],
    *,
    line_no: int,
    warnings: list[str],
) -> ParsedSpan | None:
    tid = str(span.get("traceId") or "").lower()
    sid = str(span.get("spanId") or "").lower()
    if not _valid_trace(tid) or not _valid_span(sid):
        warnings.append(
            f"Skipped a span with an invalid traceId/spanId (line {line_no})."
        )
        return None
    parent = span.get("parentSpanId")
    parent_id: str | None
    if isinstance(parent, str) and parent.strip():
        pl = parent.lower()
        parent_id = pl if _valid_span(pl) else None
    else:
        parent_id = None
    start_raw = span.get("startTimeUnixNano", 0)
    try:
        start_ns = int(start_raw)
    except (TypeError, ValueError):
        start_ns = 0
    status = span.get("status") if isinstance(span.get("status"), dict) else {}
    code = status.get("code")
    message = str(status.get("message") or "")
    attrs = _attrs_to_dict(span.get("attributes"))
    res = dict(resource_attrs)
    flat_res = span.get("resource")
    if isinstance(flat_res, dict):
        res.update(_attrs_to_dict(flat_res.get("attributes")))
    return ParsedSpan(
        trace_id=tid,
        span_id=sid,
        parent_span_id=parent_id,
        name=str(span.get("name") or ""),
        start_ns=start_ns,
        status_code=code,
        status_message=message,
        attributes=attrs,
        events=_events_tuple(span),
        resource=res,
    )


def _valid_trace(tid: str) -> bool:
    return len(tid) == 32 and all(c in "0123456789abcdef" for c in tid) and tid != "0" * 32


def _valid_span(sid: str) -> bool:
    return len(sid) == 16 and all(c in "0123456789abcdef" for c in sid) and sid != "0" * 16


def _walk_envelope(
    obj: Mapping[str, Any], spans: list[ParsedSpan], warnings: list[str], *, line_no: int
) -> None:
    for rs in obj.get("resourceSpans") or []:
        if not isinstance(rs, dict):
            continue
        resource = _attrs_to_dict((rs.get("resource") or {}).get("attributes"))
        for ss in rs.get("scopeSpans") or []:
            if not isinstance(ss, dict):
                continue
            for span in ss.get("spans") or []:
                if not isinstance(span, dict):
                    continue
                parsed = _parse_span_dict(span, resource, line_no=line_no, warnings=warnings)
                if parsed:
                    spans.append(parsed)


def _walk_flat(
    obj: Mapping[str, Any], spans: list[ParsedSpan], warnings: list[str], *, line_no: int
) -> None:
    resource = _attrs_to_dict((obj.get("resource") or {}).get("attributes"))
    parsed = _parse_span_dict(obj, resource, line_no=line_no, warnings=warnings)
    if parsed:
        spans.append(parsed)


def group_traces(spans: Iterable[ParsedSpan]) -> dict[str, list[ParsedSpan]]:
    groups: dict[str, list[ParsedSpan]] = {}
    for span in spans:
        groups.setdefault(span.trace_id, []).append(span)
    for tid in groups:
        groups[tid].sort(key=lambda s: (s.start_ns, s.span_id))
    return groups


def _root_span(spans: Sequence[ParsedSpan]) -> ParsedSpan:
    ids = {s.span_id for s in spans}
    for s in spans:
        if s.parent_span_id is None or s.parent_span_id not in ids:
            return s
    return spans[0]


def trace_verdict(
    spans: Sequence[ParsedSpan], *, failure_labels: frozenset[str]
) -> TraceVerdict:
    afinar_events: list[tuple[ParsedSpan, dict[str, Any]]] = []
    for span in spans:
        for name, attrs in span.events:
            if name == "gen_ai.evaluation.result" and attrs.get("gen_ai.evaluation.name") == "afinar.check":
                afinar_events.append((span, attrs))
    if afinar_events:
        _, attrs = afinar_events[-1]
        failed = attrs.get("afinar.evaluation.passed") is False or str(
            attrs.get("gen_ai.evaluation.score.label") or ""
        ).lower() == "fail"
        expl = str(attrs.get("gen_ai.evaluation.explanation") or "").strip()
        reasons = (expl,) if expl else ()
        return TraceVerdict(failed=failed, source="afinar", reasons=reasons)

    reasons: list[str] = []
    source: TraceVerdict["source"] = "none"

    for span in spans:
        for name, attrs in span.events:
            if name != "gen_ai.evaluation.result":
                continue
            if _event_fails(attrs, failure_labels):
                label = _first_label(attrs)
                expl = str(attrs.get("gen_ai.evaluation.explanation") or "").strip()
                bit = f"{name}: {label or 'failed'}"
                if expl:
                    bit += f": {expl}"
                reasons.append(bit)
                if source == "none":
                    source = "evaluation"

    for span in spans:
        merged = {**span.resource, **span.attributes}
        for key, value in merged.items():
            if _attr_fails(key, value, failure_labels):
                reasons.append(f"{key}={value}")
                if source == "none":
                    source = "attribute"

    root = _root_span(spans)
    root_ok = root.status_code in STATUS_OK_VALUES
    if not root_ok:
        for span in spans:
            if span.status_code in STATUS_ERROR_VALUES:
                if span is root:
                    msg = span.status_message or str(span.attributes.get("error.message") or "")
                    if not msg:
                        msg = f"span {span.name} ended with ERROR"
                    reasons.append(msg)
                    if source == "none":
                        source = "status"
                elif span.parent_span_id is not None:
                    msg = span.status_message or str(span.attributes.get("error.message") or "")
                    if not msg:
                        msg = f"span {span.name} ended with ERROR"
                    reasons.append(msg)
                    if source == "none":
                        source = "status"

    return TraceVerdict(failed=bool(reasons), source=source, reasons=tuple(reasons))


def _first_label(attrs: Mapping[str, Any]) -> str:
    for key in FAILURE_LABEL_KEYS:
        if key in attrs:
            return str(attrs[key])
    return ""


def _event_fails(attrs: Mapping[str, Any], failure_labels: frozenset[str]) -> bool:
    for key in FAILURE_LABEL_KEYS:
        if key in attrs:
            if str(attrs[key]).lower() in failure_labels:
                return True
    for key in PASSED_KEYS:
        if key in attrs:
            val = attrs[key]
            if val is False or str(val).lower() == "false":
                return True
    for key in SCORE_KEYS:
        if key in attrs:
            val = attrs[key]
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val == 0:
                return True
    return False


def _attr_fails(key: str, value: Any, failure_labels: frozenset[str]) -> bool:
    kl = key.lower()
    if kl in FAILURE_LABEL_KEYS or any(kl.endswith(sfx) for sfx in FAILURE_LABEL_KEY_SUFFIXES):
        if isinstance(value, str) and value.lower() in failure_labels:
            return True
    if key in PASSED_KEYS:
        if value is False or str(value).lower() == "false":
            return True
    return False


def _prompt_from_trace(spans: Sequence[ParsedSpan]) -> str | None:
    ordered = list(spans)
    root = _root_span(spans)
    ordered.sort(key=lambda s: (0 if s is root else 1, s.start_ns))

    for span in ordered:
        p = span.attributes.get("afinar.case.prompt")
        if isinstance(p, str) and p.strip():
            return p

    for span in ordered:
        raw = span.attributes.get("gen_ai.input.messages")
        if isinstance(raw, str) and raw.strip():
            try:
                messages = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(messages, list):
                user_texts = []
                for msg in messages:
                    if not isinstance(msg, dict) or msg.get("role") != "user":
                        continue
                    parts = msg.get("parts") or []
                    chunks = []
                    for part in parts:
                        if not isinstance(part, dict):
                            continue
                        if part.get("type") == "text":
                            chunks.append(str(part.get("content") or part.get("text") or ""))
                    user_texts.append("\n".join(chunks))
                if user_texts:
                    return user_texts[-1]

    for span in ordered:
        for key in ("gen_ai.prompt", "input.value"):
            val = span.attributes.get(key)
            if isinstance(val, str) and val.strip():
                return val

    for span in ordered:
        for name, attrs in span.events:
            if name == "gen_ai.user.message":
                content = attrs.get("content")
                if isinstance(content, str) and content.strip():
                    return content
    return None


def extract_trace_case(
    trace_id: str, spans: Sequence[ParsedSpan], verdict: TraceVerdict
) -> TraceCase | None:
    prompt_raw = _prompt_from_trace(spans)
    if not prompt_raw:
        return None
    prompt = prompt_raw.strip()
    prompt_truncated = TRUNCATION_MARKER_PREFIX in prompt

    skill: str | None = None
    source_case_id: str | None = None
    for span in spans:
        sname = span.attributes.get("afinar.skill.name") or span.resource.get(
            "afinar.skill.name"
        )
        if isinstance(sname, str) and sname.strip():
            skill = sname.strip()
        cid = span.attributes.get("afinar.case.id")
        if isinstance(cid, str) and cid.strip():
            source_case_id = cid.strip()
        if skill and source_case_id:
            break

    tools: list[str] = []
    seen_tools: set[str] = set()
    for span in spans:
        t = span.attributes.get("gen_ai.tool.name")
        if isinstance(t, str) and t not in seen_tools:
            seen_tools.add(t)
            tools.append(t)

    root = _root_span(spans)
    tool_errors: list[str] = []
    for span in spans:
        if span is root:
            continue
        if span.status_code in STATUS_ERROR_VALUES:
            msg = span.status_message or str(span.attributes.get("error.message") or "")
            if msg:
                tool_errors.append(msg[:TOOL_ERROR_MAX_CHARS])
        if len(tool_errors) >= TOOL_ERROR_MAX:
            break

    if source_case_id:
        slug = case_id_slug(f"otlp-{source_case_id}-{trace_id[:8]}")[:64].rstrip("-")
        case_id = slug
    else:
        case_id = f"otlp-{trace_id[:12]}"

    return TraceCase(
        trace_id=trace_id,
        case_id=case_id,
        prompt=prompt,
        skill=skill,
        verdict=verdict,
        tool_names=tuple(tools),
        tool_errors=tuple(tool_errors),
        source_case_id=source_case_id,
        prompt_truncated=prompt_truncated,
    )


def select_traces(
    content: bytes,
    *,
    pack_skill: str,
    include_all: bool = False,
    extra_failure_labels: Iterable[str] = (),
    any_skill: bool = False,
) -> TraceSelection:
    spans, warnings = parse_otlp_bytes(content)
    groups = group_traces(spans)
    failure_labels = DEFAULT_FAILURE_LABELS | {
        label.strip().lower() for label in extra_failure_labels if label.strip()
    }
    traces_failed = 0
    cases: list[TraceCase] = []
    skipped: list[TraceSkip] = []
    used_ids: set[str] = set()

    for trace_id, trace_spans in groups.items():
        verdict = trace_verdict(trace_spans, failure_labels=failure_labels)
        if verdict.failed:
            traces_failed += 1
        if not include_all and not verdict.failed:
            continue
        case = extract_trace_case(trace_id, trace_spans, verdict)
        if case is None:
            skipped.append(TraceSkip(trace_id=trace_id, reason="no user prompt in trace"))
            continue
        if (
            not any_skill
            and case.skill
            and case_id_slug(case.skill) != case_id_slug(pack_skill)
        ):
            skipped.append(
                TraceSkip(
                    trace_id=trace_id,
                    reason=f"recorded for skill {case.skill}, not {pack_skill}",
                )
            )
            continue
        cid = case.case_id
        if cid in used_ids:
            cid = f"otlp-{trace_id}"
            case = TraceCase(
                trace_id=case.trace_id,
                case_id=cid,
                prompt=case.prompt,
                skill=case.skill,
                verdict=case.verdict,
                tool_names=case.tool_names,
                tool_errors=case.tool_errors,
                source_case_id=case.source_case_id,
                prompt_truncated=case.prompt_truncated,
            )
        used_ids.add(cid)
        if case.prompt_truncated:
            warnings.append(
                f"Trace {trace_id}: the prompt was truncated on export; review check {cid}."
            )
        cases.append(case)

    return TraceSelection(
        traces_total=len(groups),
        traces_failed=traces_failed,
        cases=cases,
        skipped=skipped,
        warnings=warnings,
    )


def case_rows(selection: TraceSelection) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for case in selection.cases:
        reasons = case.verdict.reasons
        if case.verdict.failed:
            lines = [f"Regression imported from OTLP trace {case.trace_id}."]
            if reasons:
                lines.append(
                    f"Previous failure: {'; '.join(reasons)[:REASON_MAX_CHARS]}"
                )
            if case.tool_errors:
                lines.append(f"Tool errors: {'; '.join(case.tool_errors)}")
            lines.append(
                "Pass only if the agent completes the request without repeating that failure."
            )
            rubric = "\n".join(lines)[:RUBRIC_MAX_CHARS]
        else:
            rubric = (
                f"Regression guard imported from OTLP trace {case.trace_id}.\n"
                "Pass only if the agent completes the request as it did in that trace."
            )[:RUBRIC_MAX_CHARS]
        rows.append(
            {
                "id": case.case_id,
                "prompt": case.prompt,
                "should_trigger": True,
                "tags": [IMPORT_TAG],
                "pass_rubric": rubric,
            }
        )
    return rows