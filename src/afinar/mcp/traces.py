"""MCP trace_import and trace_export tool implementations."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, cast

from typing_extensions import TypedDict

from afinar.case_import import OnConflict, apply_case_rows
from afinar.case_pack import dataset_view
from afinar.errors import AfinarError
from afinar.mcp.context import McpContext, resolve_pack, resolve_workspace_path
from afinar.otlp_export import (
    EXPORT_FORMATS,
    MAX_FILE_BYTES,
    atomic_write_text,
    collect_export,
    render_envelope,
    render_jsonl,
)
from afinar.otlp_import import MAX_IMPORT_FILE_BYTES, case_rows, select_traces
from afinar.path_traversal import PathTraversalError
from afinar.paths import is_skill_pack, require_under, skill_pack_root

_ALLOWED_EXPORT_SUFFIXES = frozenset({".jsonl", ".ndjson", ".json"})


class TraceImportRow(TypedDict):
    row: int
    trace_id: str
    id: str
    action: Literal["add", "replace", "skip"]
    error: str | None
    reasons: list[str]


class TraceImportSkip(TypedDict):
    trace_id: str
    reason: str


class TraceImportResult(TypedDict):
    ok: bool
    dry_run: bool
    format: Literal["otlp"]
    source: str
    traces_total: int
    traces_failed: int
    planned: int
    imported: int
    rows: list[TraceImportRow]
    skipped: list[TraceImportSkip]
    warnings: list[str]
    dataset: dict[str, object] | None


class TraceExportResult(TypedDict):
    ok: bool
    format: Literal["otlp-jsonl", "otlp-json"]
    out: str
    out_path: str
    runs: list[str]
    traces: int
    spans: int
    truncated_spans: int
    labels: bool
    bytes: int
    skipped_rows: int
    skipped_tasks: int
    warnings: list[str]


def trace_import(
    ctx: McpContext,
    *,
    skill: str,
    path: str | None = None,
    content: str | None = None,
    include_all: bool = False,
    on_conflict: Literal["fail", "skip", "replace"] = "fail",
    fail_labels: list[str] | None = None,
    any_skill: bool = False,
    dry_run: bool = False,
) -> TraceImportResult:
    if path is not None and content is not None:
        raise AfinarError("Pass path or content, not both.", exit_code=2)
    if path is None and content is None:
        raise AfinarError("Pass one of path or content.", exit_code=2)

    conflict_raw = str(on_conflict or "").strip().lower()
    if conflict_raw not in {"fail", "skip", "replace"}:
        raise AfinarError("on_conflict must be fail, skip, or replace.", exit_code=2)
    conflict: OnConflict = cast(OnConflict, conflict_raw)

    pack = resolve_pack(ctx, skill)
    src: Path | None = None
    if path is not None:
        src = resolve_workspace_path(ctx, path, label="path")
        if not src.is_file():
            raise AfinarError(f"No such file: {src}", exit_code=2)
        if src.stat().st_size > MAX_IMPORT_FILE_BYTES:
            raise AfinarError("Import file is larger than 300 MB.", exit_code=2)
        raw_bytes = src.read_bytes()
    else:
        try:
            raw_bytes = (content or "").encode("utf-8")
        except UnicodeEncodeError as exc:
            raise AfinarError("Import content must be valid UTF-8.", exit_code=2) from exc
        if len(raw_bytes) > MAX_IMPORT_FILE_BYTES:
            raise AfinarError("Import content is larger than 300 MB.", exit_code=2)

    from afinar.case_pack.pins import _skill_name

    try:
        pack_skill = _skill_name(skill_pack_root(pack))
    except PathTraversalError as exc:
        raise AfinarError(str(exc), exit_code=2) from exc

    selection = select_traces(
        raw_bytes,
        pack_skill=pack_skill,
        include_all=include_all,
        extra_failure_labels=fail_labels or [],
        any_skill=any_skill,
    )
    skipped_payload: list[TraceImportSkip] = [
        {"trace_id": s.trace_id, "reason": s.reason} for s in selection.skipped
    ]
    rows = case_rows(selection)
    if not rows:
        return {
            "ok": True,
            "dry_run": dry_run,
            "format": "otlp",
            "source": str(src) if src is not None else "inline",
            "traces_total": selection.traces_total,
            "traces_failed": selection.traces_failed,
            "planned": 0,
            "imported": 0,
            "rows": [],
            "skipped": skipped_payload,
            "warnings": list(selection.warnings),
            "dataset": dataset_view(pack, include_files=False),
        }

    try:
        plan = apply_case_rows(
            pack,
            rows,
            format_name="otlp",
            on_conflict=conflict,
            dry_run=dry_run,
        )
    except PathTraversalError as exc:
        raise AfinarError(str(exc), exit_code=2) from exc

    planned = len(plan.checks)
    imported = 0 if dry_run else planned
    warnings = list(dict.fromkeys([*selection.warnings, *plan.warnings]))
    row_payloads: list[TraceImportRow] = []
    for i, case in enumerate(selection.cases):
        preview = plan.rows[i] if i < len(plan.rows) else None
        action: Literal["add", "replace", "skip"] = preview.action if preview else "add"
        row_payloads.append(
            {
                "row": i + 1,
                "trace_id": case.trace_id,
                "id": case.case_id,
                "action": action,
                "error": preview.error if preview else None,
                "reasons": list(case.verdict.reasons),
            }
        )
    return {
        "ok": True,
        "dry_run": dry_run,
        "format": "otlp",
        "source": str(src) if src is not None else "inline",
        "traces_total": selection.traces_total,
        "traces_failed": selection.traces_failed,
        "planned": planned,
        "imported": imported,
        "rows": row_payloads,
        "skipped": skipped_payload,
        "warnings": warnings,
        "dataset": dataset_view(pack, include_files=False),
    }


def _inside_any_skill_pack(target: Path, *, root: Path, current_pack: Path) -> bool:
    resolved_target = target.resolve()
    if resolved_target.is_relative_to(current_pack.resolve()):
        return True
    resolved_root = root.resolve()
    for ancestor in (resolved_target, *resolved_target.parents):
        if (ancestor / "SKILL.md").is_file() or is_skill_pack(ancestor):
            return True
        if ancestor == resolved_root:
            break
    return False


def trace_export(
    ctx: McpContext,
    *,
    skill: str,
    out_path: str,
    format: Literal["otlp-jsonl", "otlp-json"] = "otlp-jsonl",
    run_id: str | None = None,
    run_ids: list[str] | None = None,
    latest_only: bool = False,
    no_labels: bool = False,
) -> TraceExportResult:
    fmt_raw = str(format or "").lower().strip()
    if fmt_raw not in EXPORT_FORMATS:
        raise AfinarError("format must be otlp-jsonl or otlp-json.", exit_code=2)
    fmt_norm = cast(Literal["otlp-jsonl", "otlp-json"], fmt_raw)

    pack = resolve_pack(ctx, skill)
    resolved_out = resolve_workspace_path(ctx, out_path, label="out_path")
    if _inside_any_skill_pack(resolved_out, root=ctx.root, current_pack=pack):
        raise AfinarError(
            "out_path must be outside any skill pack (it would change the pack fingerprint).",
            exit_code=2,
        )
    if resolved_out.is_dir():
        raise AfinarError(f"Output path is a directory: {resolved_out}", exit_code=2)
    if resolved_out.suffix.lower() not in _ALLOWED_EXPORT_SUFFIXES:
        raise AfinarError(
            "out_path must end in .jsonl, .ndjson, or .json.",
            hint="Use a .jsonl file for otlp-jsonl or .json for otlp-json.",
            exit_code=2,
        )

    try:
        result = collect_export(
            pack,
            run_id=run_id,
            run_ids=run_ids,
            latest_only=latest_only,
            labels=not no_labels,
        )
    except PathTraversalError as exc:
        raise AfinarError(str(exc), exit_code=2) from exc

    if not result.spans:
        raise AfinarError(
            "No check runs to export in this pack's history.",
            hint="Run check_start first.",
            exit_code=1,
        )

    text = render_jsonl(result) if fmt_norm == "otlp-jsonl" else render_envelope(result)
    nbytes = len(text.encode("utf-8"))

    try:
        resolved_out.parent.mkdir(parents=True, exist_ok=True)
        resolved_out = require_under(ctx.root, resolved_out)
        atomic_write_text(resolved_out, text)
    except PathTraversalError as exc:
        raise AfinarError(
            f"out_path must stay inside the project root ({ctx.root}).",
            exit_code=2,
        ) from exc
    except OSError as exc:
        detail = exc.strerror or str(exc)
        raise AfinarError(f"Could not write {resolved_out}: {detail}", exit_code=1) from exc

    warnings: list[str] = []
    if nbytes > MAX_FILE_BYTES:
        warnings.append(
            "Output is over 300 MB (Kubit sandbox limit). Export fewer runs with run_id or run_ids."
        )

    return {
        "ok": True,
        "format": fmt_norm,
        "out": str(resolved_out),
        "out_path": str(resolved_out),
        "runs": result.run_ids,
        "traces": result.trace_count,
        "spans": len(result.spans),
        "truncated_spans": result.truncated_span_count,
        "labels": not no_labels,
        "bytes": nbytes,
        "skipped_rows": result.skipped_rows,
        "skipped_tasks": result.skipped_tasks,
        "warnings": warnings,
    }
