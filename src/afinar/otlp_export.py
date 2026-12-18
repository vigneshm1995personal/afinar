"""Export check-run history as OTLP GenAI spans (Kubit-compatible JSONL)."""

from __future__ import annotations

import contextlib
import copy
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

import afinar
from afinar.history import load_all_history
from afinar.otlp_export_fit import (
    MAX_FILE_BYTES,
    MAX_LINE_BYTES,
    TRUNCATION_MARKER_PREFIX,
    OtlpExportError,
    encode_line,
    fit_flat_span,
    kubit_line_problems,
    truncate_utf8,
)
from afinar.otlp_export_ids import span_id_for, trace_id_for
from afinar.otlp_export_map import (
    EVAL_EVENT_NAME,
    evaluation_events,
    failure_reason,
    task_to_otlp_spans,
)
from afinar.report.dicts import hydrate_report_spans
from afinar.spans import otlp_attributes

SCOPE_NAME: Final = "afinar"
ExportFormat = Literal["otlp-jsonl", "otlp-json"]
EXPORT_FORMATS: Final = ("otlp-jsonl", "otlp-json")


@dataclass
class ExportResult:
    resource: dict
    scope: dict
    spans: list[dict]
    run_ids: list[str]
    trace_count: int
    truncated_span_count: int
    skipped_rows: int
    skipped_tasks: int


def atomic_write_text(dest: Path, text: str) -> None:
    """Write UTF-8 text atomically via an exclusive temp file in dest's parent."""
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp_path, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def collect_export(
    pack_root: Path,
    *,
    run_id: str | None = None,
    run_ids: Sequence[str] | None = None,
    latest_only: bool = False,
    labels: bool = True,
) -> ExportResult:
    if run_id is not None and run_ids is not None:
        raise OtlpExportError("Pass run_id or run_ids, not both.", exit_code=2)
    if latest_only and (run_id is not None or run_ids is not None):
        raise OtlpExportError("Pass latest_only or run_id/run_ids, not both.", exit_code=2)

    run_id_norm = run_id.strip() if run_id is not None else None
    wanted_ids: list[str] | None = None
    if run_ids is not None:
        wanted_ids = [str(rid).strip() for rid in run_ids if str(rid).strip()]
        if not wanted_ids:
            raise OtlpExportError("run_ids must contain at least one run id.", exit_code=2)

    rows = load_all_history(pack_root, require_readable=True)
    skipped_rows = 0
    skipped_tasks = 0
    run_rows: list[dict] = []
    wanted_set = set(wanted_ids) if wanted_ids is not None else None
    for row in rows:
        if row.get("kind", "run") != "run":
            continue
        rid = str(row.get("run_id") or "")
        if run_id_norm is not None and rid != run_id_norm:
            continue
        if wanted_set is not None and rid not in wanted_set:
            continue
        run_rows.append(row)
    if run_id_norm is not None and not run_rows:
        raise OtlpExportError(
            f"No run {run_id_norm} in this pack's history.",
            hint="Run `afinar history` to list run ids.",
            exit_code=2,
        )
    if wanted_ids is not None:
        found_ids = {str(r.get("run_id") or "") for r in run_rows}
        missing = [rid for rid in wanted_ids if rid not in found_ids]
        if missing:
            raise OtlpExportError(
                f"No run {missing[0]} in this pack's history.",
                hint="Run `afinar history` to list run ids.",
                exit_code=2,
            )
    if latest_only and run_rows:
        exportable = [
            r
            for r in run_rows
            if isinstance(r.get("report"), dict) and isinstance(r["report"].get("tasks"), list)
        ]
        run_rows = exportable[-1:] if exportable else run_rows[-1:]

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

    fitted_spans: list[dict] = []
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
            spans = task_to_otlp_spans(row, task, skill=skill, labels=labels, trace_key=trace_key)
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
    span: Mapping[str, object], resource: Mapping[str, object], scope: Mapping[str, object]
) -> dict:
    out = dict(span)
    out["resource"] = dict(resource)
    out["scope"] = dict(scope)
    return out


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
) -> list[dict]:
    batches: list[dict] = []
    batch_spans: list[dict] = []
    running = 0
    for span in result.spans:
        span_bytes = len(encode_line(span).encode("utf-8"))
        if batch_spans and (len(batch_spans) >= max_spans or running + span_bytes > max_bytes):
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


__all__ = [
    "EVAL_EVENT_NAME",
    "EXPORT_FORMATS",
    "failure_reason",
    "ExportFormat",
    "ExportResult",
    "MAX_FILE_BYTES",
    "MAX_LINE_BYTES",
    "OtlpExportError",
    "SCOPE_NAME",
    "TRUNCATION_MARKER_PREFIX",
    "atomic_write_text",
    "collect_export",
    "encode_line",
    "envelope_batches",
    "evaluation_events",
    "fit_flat_span",
    "flat_span",
    "kubit_line_problems",
    "render_envelope",
    "render_jsonl",
    "span_id_for",
    "task_to_otlp_spans",
    "trace_id_for",
    "truncate_utf8",
]
