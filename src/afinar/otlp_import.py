"""Import OTLP traces into regression checks."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from afinar.otlp_export import TRUNCATION_MARKER_PREFIX
from afinar.otlp_import_parse import (
    MAX_IMPORT_FILE_BYTES,
    OtlpImportError,
    ParsedSpan,
    parse_otlp_bytes,
)
from afinar.pack_schema import case_id_slug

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
RUBRIC_MAX_CHARS: Final = 2000
REASON_MAX_CHARS: Final = 500
TOOL_ERROR_MAX: Final = 5
TOOL_ERROR_MAX_CHARS: Final = 200
IMPORT_TAG: Final = "otlp-import"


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


def trace_verdict(spans: Sequence[ParsedSpan], *, failure_labels: frozenset[str]) -> TraceVerdict:
    afinar_events: list[tuple[ParsedSpan, dict]] = []
    for span in spans:
        for name, attrs in span.events:
            if (
                name == "gen_ai.evaluation.result"
                and attrs.get("gen_ai.evaluation.name") == "afinar.check"
            ):
                afinar_events.append((span, attrs))
    if afinar_events:
        _, attrs = afinar_events[-1]
        failed = (
            attrs.get("afinar.evaluation.passed") is False
            or str(attrs.get("gen_ai.evaluation.score.label") or "").lower() == "fail"
        )
        expl = str(attrs.get("gen_ai.evaluation.explanation") or "").strip()
        tier_reasons = (expl,) if expl else ()
        return TraceVerdict(failed=failed, source="afinar", reasons=tier_reasons)

    reasons: list[str] = []
    verdict_source: Literal["afinar", "evaluation", "attribute", "status", "none"] = "none"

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
                if verdict_source == "none":
                    verdict_source = "evaluation"

    for span in spans:
        merged = {**span.resource, **span.attributes}
        for key, value in merged.items():
            if _attr_fails(key, value, failure_labels):
                reasons.append(f"{key}={value}")
                if verdict_source == "none":
                    verdict_source = "attribute"

    root = _root_span(spans)
    root_ok = root.status_code in STATUS_OK_VALUES
    if not root_ok:
        for span in spans:
            if span.status_code in STATUS_ERROR_VALUES and (
                span is root or span.parent_span_id is not None
            ):
                msg = span.status_message or str(span.attributes.get("error.message") or "")
                if not msg:
                    msg = f"span {span.name} ended with ERROR"
                reasons.append(msg)
                if verdict_source == "none":
                    verdict_source = "status"

    return TraceVerdict(failed=bool(reasons), source=verdict_source, reasons=tuple(reasons))


def _first_label(attrs: Mapping[str, Any]) -> str:
    for key in FAILURE_LABEL_KEYS:
        if key in attrs:
            return str(attrs[key])
    return ""


def _event_fails(attrs: Mapping[str, Any], failure_labels: frozenset[str]) -> bool:
    for key in FAILURE_LABEL_KEYS:
        if key in attrs and str(attrs[key]).lower() in failure_labels:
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
    if (
        (kl in FAILURE_LABEL_KEYS or any(kl.endswith(sfx) for sfx in FAILURE_LABEL_KEY_SUFFIXES))
        and isinstance(value, str)
        and value.lower() in failure_labels
    ):
        return True
    return bool(key in PASSED_KEYS and (value is False or str(value).lower() == "false"))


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
        sname = span.attributes.get("afinar.skill.name") or span.resource.get("afinar.skill.name")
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
        if not any_skill and case.skill and case_id_slug(case.skill) != case_id_slug(pack_skill):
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


def case_rows(selection: TraceSelection) -> list[dict]:
    rows: list[dict] = []
    for case in selection.cases:
        reasons = case.verdict.reasons
        if case.verdict.failed:
            lines = [f"Regression imported from OTLP trace {case.trace_id}."]
            if reasons:
                lines.append(f"Previous failure: {'; '.join(reasons)[:REASON_MAX_CHARS]}")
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


__all__ = [
    "IMPORT_TAG",
    "MAX_IMPORT_FILE_BYTES",
    "OtlpImportError",
    "ParsedSpan",
    "TraceCase",
    "TraceSelection",
    "TraceSkip",
    "TraceVerdict",
    "case_rows",
    "group_traces",
    "parse_otlp_bytes",
    "select_traces",
    "trace_verdict",
]
