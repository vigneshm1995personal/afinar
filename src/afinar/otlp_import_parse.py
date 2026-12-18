"""Parse OTLP JSON/JSONL into ParsedSpan rows."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from afinar.errors import AfinarError
from afinar.spans import any_value_to_python

MAX_IMPORT_FILE_BYTES: Final = 314_572_800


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
    attributes: dict
    events: tuple[tuple[str, dict], ...]
    resource: dict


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
            raise OtlpImportError(f"Line {line_no} is not an OTLP span or resourceSpans object.")
    if not spans:
        raise OtlpImportError("No OTLP spans found.")
    return spans, warnings


def _attrs_to_dict(items: Any) -> dict:
    out: dict = {}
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


def _events_tuple(span: Mapping[str, Any]) -> tuple[tuple[str, dict], ...]:
    raw = span.get("events")
    if not isinstance(raw, list):
        return ()
    out: list[tuple[str, dict]] = []
    for ev in raw:
        if not isinstance(ev, dict):
            continue
        name = str(ev.get("name") or "")
        out.append((name, _attrs_to_dict(ev.get("attributes"))))
    return tuple(out)


def _parse_span_dict(
    span: Mapping[str, Any],
    resource_attrs: dict,
    *,
    line_no: int,
    warnings: list[str],
) -> ParsedSpan | None:
    tid = str(span.get("traceId") or "").lower()
    sid = str(span.get("spanId") or "").lower()
    if not _valid_trace(tid) or not _valid_span(sid):
        warnings.append(f"Skipped a span with an invalid traceId/spanId (line {line_no}).")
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
    status_raw = span.get("status")
    status_obj: dict = status_raw if isinstance(status_raw, dict) else {}
    code = status_obj.get("code")
    message = str(status_obj.get("message") or "")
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
