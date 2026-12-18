"""OTLP export: line fitting and Kubit validation."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from typing import Any, Final

from afinar.errors import AfinarError

MAX_LINE_BYTES: Final = 4_194_304
MAX_FILE_BYTES: Final = 314_572_800
MIN_TRUNCATE_BYTES: Final = 256
FIELD_MAX_BYTES: Final = 1_000_000
REASON_STATUS_MAX_BYTES: Final = 1024
CHECK_HEADLINE_MAX_BYTES: Final = 500
TRUNCATION_MARKER_PREFIX: Final = "...[afinar: truncated "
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


class OtlpExportError(AfinarError):
    exit_code = 2


def truncate_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text, False
    keep = max(0, max_bytes - 64)
    head = raw[:keep].decode("utf-8", errors="ignore")
    omitted = len(raw) - len(head.encode("utf-8"))
    return head + f"{TRUNCATION_MARKER_PREFIX}{omitted} bytes]", True


def encode_line(obj: Mapping[str, object]) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _string_slots(flat: Mapping[str, object]) -> list[tuple[list[Any], int, str, str]]:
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


def fit_flat_span(flat: Mapping[str, object], *, limit: int = MAX_LINE_BYTES) -> tuple[dict, bool]:
    out: dict = copy.deepcopy(dict(flat))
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
            raise OtlpExportError("A span is larger than 4 MB and cannot be shrunk.", exit_code=1)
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
    raise OtlpExportError("A span is larger than 4 MB and cannot be shrunk.", exit_code=1)


def _set_bool_attr(flat: dict, key: str, value: bool) -> None:
    attrs = flat.setdefault("attributes", [])
    if not isinstance(attrs, list):
        return
    for item in attrs:
        if isinstance(item, dict) and item.get("key") == key:
            item["value"] = {"boolValue": value}
            return
    attrs.append({"key": key, "value": {"boolValue": value}})


def _set_dropped_attr(flat: dict, dropped: list[str]) -> None:
    attrs = flat.setdefault("attributes", [])
    if not isinstance(attrs, list):
        return
    text = ",".join(sorted(set(dropped)))
    for item in attrs:
        if isinstance(item, dict) and item.get("key") == "afinar.dropped_attributes":
            item["value"] = {"stringValue": text}
            return
    attrs.append({"key": "afinar.dropped_attributes", "value": {"stringValue": text}})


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
    if parent is not None and parent != "" and not _SPAN_ID_RE.match(str(parent)):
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
        if keys[0] == "intValue":
            iv = val.get("intValue")
            if not isinstance(iv, str) or not _INT_VALUE_RE.match(iv):
                out.append("intValue must be a digit string")
    return out
