"""CLI: afinar traces — export/import OTLP spans."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import cast

import typer

import afinar.cli.base as base
from afinar.allow_root import set_cli_allow_root
from afinar.case_import import CaseImportError, OnConflict, apply_case_rows
from afinar.cli.gate_output import _exit_with_error
from afinar.errors import AfinarError
from afinar.otlp_export import (
    EXPORT_FORMATS,
    MAX_FILE_BYTES,
    OtlpExportError,
    atomic_write_text,
    collect_export,
    envelope_batches,
    render_envelope,
    render_jsonl,
)
from afinar.otlp_import import (
    MAX_IMPORT_FILE_BYTES,
    OtlpImportError,
    case_rows,
    select_traces,
)
from afinar.otlp_push import OtlpPushError, push_batches, resolve_headers, validate_endpoint
from afinar.path_traversal import PathTraversalError
from afinar.paths import is_skill_pack, project_root, resolve_user_path

traces_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Export check runs as OpenTelemetry traces, or turn failed traces into checks.",
)

_ALLOW_ROOT_HELP = (
    "Absolute directory that may hold a skill pack outside the workspace (user opt-in)."
)


def traces_export_cmd(
    pack: Path = typer.Argument(..., help="Skill pack with evals/history"),
    out: Path | None = typer.Option(
        None, "--out", help="Write spans to this file (default: stdout)"
    ),
    fmt: str = typer.Option(
        "otlp-jsonl",
        "--format",
        help="otlp-jsonl (one span per line) | otlp-json (one resourceSpans document)",
    ),
    otlp_endpoint: str | None = typer.Option(
        None,
        "--otlp-endpoint",
        help="POST OTLP/HTTP JSON to this full URL, e.g. http://localhost:4318/v1/traces",
    ),
    otlp_header: list[str] | None = typer.Option(
        None, "--otlp-header", help="KEY=VALUE header for --otlp-endpoint (repeatable)"
    ),
    no_labels: bool = typer.Option(
        False,
        "--no-labels",
        help="Omit gen_ai.evaluation.result events so Kubit Polaris labels the traces",
    ),
    run_id: str | None = typer.Option(
        None, "--run-id", help="Export this run only (default: every run in history)"
    ),
    allow_root: Path | None = typer.Option(None, "--allow-root", help=_ALLOW_ROOT_HELP),
    json_out: bool = typer.Option(
        False,
        "--json",
        help="Machine JSON summary (needs --out or --otlp-endpoint)",
    ),
) -> None:
    """Export check runs as OTLP GenAI spans (exit 0 ok, 1 no export/push fail, 2 input)."""
    if allow_root is not None:
        set_cli_allow_root(allow_root.expanduser().resolve())
    machine = json_out
    fmt_norm = fmt.lower().strip()
    if fmt_norm not in EXPORT_FORMATS:
        _exit_with_error(
            AfinarError("--format must be otlp-jsonl or otlp-json.", exit_code=2),
            machine=machine,
        )
    if json_out and out is None and otlp_endpoint is None:
        _exit_with_error(
            AfinarError(
                "--json needs --out or --otlp-endpoint (stdout carries the spans).",
                exit_code=2,
            ),
            machine=machine,
        )
    endpoint: str | None = None
    headers: dict[str, str] = {}
    if otlp_endpoint:
        try:
            endpoint = validate_endpoint(otlp_endpoint)
            headers = resolve_headers(otlp_header)
        except AfinarError as exc:
            _exit_with_error(exc, machine=machine)

    try:
        dest = resolve_user_path(pack, project_root())
    except PathTraversalError as exc:
        _exit_with_error(AfinarError(str(exc), exit_code=2), machine=machine)
    if not is_skill_pack(dest):
        _exit_with_error(
            AfinarError(
                f"Not a skill pack: {dest}",
                hint="Pass the folder that holds evals/ and SKILL.md.",
                exit_code=2,
            ),
            machine=machine,
        )

    out_path: Path | None = None
    if out is not None:
        try:
            out_path = resolve_user_path(out, project_root())
        except PathTraversalError as exc:
            _exit_with_error(AfinarError(str(exc), exit_code=2), machine=machine)
        if out_path.resolve().is_relative_to(dest.resolve()):
            _exit_with_error(
                AfinarError(
                    "--out must be outside the skill pack (it would change the pack fingerprint).",
                    exit_code=2,
                ),
                machine=machine,
            )
        if not out_path.parent.is_dir():
            _exit_with_error(
                AfinarError(f"Folder does not exist: {out_path.parent}", exit_code=2),
                machine=machine,
            )

    try:
        result = collect_export(dest, run_id=run_id, labels=not no_labels)
    except (AfinarError, OtlpExportError) as exc:
        _exit_with_error(exc, machine=machine)
    except PathTraversalError as exc:
        _exit_with_error(AfinarError(str(exc), exit_code=2), machine=machine)

    if not result.spans:
        _exit_with_error(
            AfinarError(
                "No check runs to export in this pack's history.",
                hint="Run `afinar check` first.",
                exit_code=1,
            ),
            machine=machine,
        )

    text = render_jsonl(result) if fmt_norm == "otlp-jsonl" else render_envelope(result)
    nbytes = len(text.encode("utf-8"))
    if nbytes > MAX_FILE_BYTES:
        typer.echo(
            "Output is over 300 MB (Kubit sandbox limit). Export fewer runs with --run-id.",
            err=True,
        )

    if out_path is not None:
        atomic_write_text(out_path, text)
    elif endpoint is None:
        sys.stdout.write(text)
        sys.stdout.flush()

    push_summary = None
    if endpoint is not None:
        try:
            push = push_batches(endpoint, envelope_batches(result), headers)
            push_summary = {
                "endpoint": push.endpoint,
                "requests": push.requests,
                "status_codes": push.status_codes,
                "rejected_spans": push.rejected_spans,
            }
        except OtlpPushError as exc:
            _exit_with_error(exc, machine=machine)

    data_on_stdout = out_path is None and endpoint is None
    if machine:
        base._emit_json(
            {
                "ok": True,
                "format": fmt_norm,
                "out": str(out_path.resolve()) if out_path else None,
                "runs": result.run_ids,
                "traces": result.trace_count,
                "spans": len(result.spans),
                "truncated_spans": result.truncated_span_count,
                "labels": not no_labels,
                "bytes": nbytes,
                "skipped_rows": result.skipped_rows,
                "skipped_tasks": result.skipped_tasks,
                "push": push_summary,
            }
        )
    else:
        line = (
            f"Exported {len(result.spans)} span(s) in {result.trace_count} trace(s) "
            f"from {len(result.run_ids)} run(s)"
        )
        if out_path:
            line += f" to {out_path}"
        if no_labels:
            line += "; labels omitted"
        if push_summary:
            line += f"; pushed to {push_summary['endpoint']}"
        typer.echo(line, err=data_on_stdout)
        if result.truncated_span_count:
            typer.echo(
                f"{result.truncated_span_count} span(s) were shortened to fit 4 MB.",
                err=data_on_stdout,
            )
    raise typer.Exit(0)


def traces_import_cmd(
    pack: Path = typer.Argument(..., help="Skill pack to add checks to"),
    file: Path = typer.Argument(
        ..., help="OTLP JSON or JSONL (resourceSpans or one span per line)"
    ),
    include_all: bool = typer.Option(
        False, "--include-all", help="Import passing traces too (default: failed traces only)"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview without writing"),
    on_conflict: str = typer.Option(
        "fail", "--on-conflict", help="When a check id already exists: fail, skip, or replace"
    ),
    fail_label: list[str] | None = typer.Option(
        None, "--fail-label", help="Extra evaluation label that marks a trace failed (repeatable)"
    ),
    any_skill: bool = typer.Option(
        False, "--any-skill", help="Also import traces recorded for a different skill"
    ),
    allow_root: Path | None = typer.Option(None, "--allow-root", help=_ALLOW_ROOT_HELP),
    json_out: bool = typer.Option(False, "--json", help="Machine JSON"),
) -> None:
    """Turn failed OTLP traces into evals/cases.yaml checks (0 ok, 1 import err, 2 input)."""
    if allow_root is not None:
        set_cli_allow_root(allow_root.expanduser().resolve())
    machine = json_out
    conflict_raw = on_conflict.strip().lower()
    if conflict_raw not in {"fail", "skip", "replace"}:
        _exit_with_error(
            AfinarError("--on-conflict must be fail, skip, or replace.", exit_code=2),
            machine=machine,
        )
    conflict: OnConflict = cast(OnConflict, conflict_raw)

    try:
        dest = resolve_user_path(pack, project_root())
    except PathTraversalError as exc:
        _exit_with_error(AfinarError(str(exc), exit_code=2), machine=machine)
    if not is_skill_pack(dest):
        _exit_with_error(
            AfinarError(
                f"Not a skill pack: {dest}",
                hint="Pass the folder that holds evals/ and SKILL.md.",
                exit_code=2,
            ),
            machine=machine,
        )

    src = file.expanduser()
    if not src.is_file():
        _exit_with_error(AfinarError(f"No such file: {src}", exit_code=2), machine=machine)
    if src.stat().st_size > MAX_IMPORT_FILE_BYTES:
        _exit_with_error(
            AfinarError("Import file is larger than 300 MB.", exit_code=2), machine=machine
        )
    content = src.read_bytes()

    from afinar.case_pack.pins import _skill_name
    from afinar.paths import skill_pack_root

    try:
        pack_skill = _skill_name(skill_pack_root(dest))
    except PathTraversalError as exc:
        _exit_with_error(AfinarError(str(exc), exit_code=2), machine=machine)

    try:
        selection = select_traces(
            content,
            pack_skill=pack_skill,
            include_all=include_all,
            extra_failure_labels=fail_label or [],
            any_skill=any_skill,
        )
    except OtlpImportError as exc:
        _exit_with_error(exc, machine=machine)

    rows = case_rows(selection)
    if not rows:
        if machine:
            base._emit_json(
                {
                    "ok": True,
                    "dry_run": dry_run,
                    "file": str(src.resolve()),
                    "format": "otlp",
                    "traces_total": selection.traces_total,
                    "traces_failed": selection.traces_failed,
                    "planned": 0,
                    "imported": 0,
                    "rows": [],
                    "skipped": [
                        {"trace_id": s.trace_id, "reason": s.reason} for s in selection.skipped
                    ],
                    "warnings": selection.warnings,
                }
            )
        else:
            if not include_all:
                typer.echo("No failed traces to import (use --include-all for passing traces).")
            else:
                typer.echo("No traces with a user prompt to import.")
        raise typer.Exit(0)

    try:
        plan = apply_case_rows(
            dest,
            rows,
            format_name="otlp",
            on_conflict=conflict,
            dry_run=dry_run,
        )
    except CaseImportError as exc:
        if machine:
            base._emit_json(
                {
                    "ok": False,
                    "error": exc.message,
                    "rows": [
                        {
                            "row": r.row,
                            "id": r.id,
                            "action": r.action,
                            "error": r.error,
                        }
                        for r in exc.rows
                    ],
                }
            )
        else:
            typer.echo(exc.message, err=True)
            for row in exc.rows:
                if row.error:
                    typer.echo(f"row {row.row}: {row.error}", err=True)
        raise typer.Exit(exc.exit_code) from exc
    except AfinarError as exc:
        _exit_with_error(exc, machine=machine)
    except PathTraversalError as exc:
        _exit_with_error(AfinarError(str(exc), exit_code=2), machine=machine)

    planned = len(plan.checks)
    imported = 0 if dry_run else planned
    warnings = list(dict.fromkeys([*selection.warnings, *plan.warnings]))
    row_payloads = []
    for i, case in enumerate(selection.cases):
        preview = plan.rows[i] if i < len(plan.rows) else None
        row_payloads.append(
            {
                "row": i + 1,
                "trace_id": case.trace_id,
                "id": case.case_id,
                "action": preview.action if preview else "add",
                "error": preview.error if preview else None,
                "reasons": list(case.verdict.reasons),
            }
        )

    if machine:
        base._emit_json(
            {
                "ok": True,
                "dry_run": dry_run,
                "file": str(src.resolve()),
                "format": "otlp",
                "traces_total": selection.traces_total,
                "traces_failed": selection.traces_failed,
                "planned": planned,
                "imported": imported,
                "rows": row_payloads,
                "skipped": [
                    {"trace_id": s.trace_id, "reason": s.reason} for s in selection.skipped
                ],
                "warnings": warnings,
            }
        )
    else:
        for i, case in enumerate(selection.cases):
            preview = plan.rows[i] if i < len(plan.rows) else None
            action = preview.action if preview else "add"
            prompt = case.prompt[:48]
            typer.echo(f"row {i + 1:<3}  id:{case.case_id:<24}  {action:<8}  {prompt}")
        for warn in warnings:
            typer.echo(warn, err=True)
        if dry_run:
            typer.echo(f"Would import {planned} check(s) from otlp.")
        else:
            typer.echo(f"Imported {imported} check(s) from otlp.")
        if selection.skipped:
            typer.echo(f"Skipped {len(selection.skipped)} trace(s).")
    raise typer.Exit(0)


def register_traces_commands(root: typer.Typer) -> None:
    traces_app.command("export")(traces_export_cmd)
    traces_app.command("import")(traces_import_cmd)
    root.add_typer(traces_app, name="traces")
