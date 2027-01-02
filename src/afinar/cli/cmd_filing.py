"""CLI: afinar filing-ready — is the before/after evidence good enough to file upstream?"""

from __future__ import annotations

import json
from pathlib import Path

import typer

import afinar.cli.base as base
from afinar.allow_root import set_cli_allow_root
from afinar.cli.gate_output import _exit_with_error
from afinar.errors import AfinarError
from afinar.filing_gate import RUN_BUCKET, FilingReport, evaluate_filing_readiness
from afinar.pack_io import is_pack_file
from afinar.path_traversal import PathTraversalError
from afinar.paths import project_root, resolve_user_path


def _print_text_report(report: FilingReport) -> None:
    base.console.print(f"Filing ready: {'yes' if report.ready else 'no'}", markup=False)
    if report.reasons:
        base.console.print("Reasons:", markup=False)
        for reason in report.reasons:
            base.console.print(f"  - {reason}", markup=False)
    if report.warnings:
        base.console.print("Warnings:", markup=False)
        for warning in report.warnings:
            base.console.print(f"  - {warning}", markup=False)
    rows: list[tuple[str, str, int, int, int, int, int, int]] = []
    for arm in ("before", "after"):
        for case_id in sorted(report.arms.get(arm, {})):
            counts = report.arms[arm][case_id]
            if case_id == RUN_BUCKET:
                ex = counts.excluded
                if ex.empty == ex.escaped == ex.error == 0 and counts.counted == 0:
                    continue
            rows.append(
                (
                    case_id,
                    arm,
                    counts.counted,
                    counts.passed,
                    counts.failed,
                    counts.excluded.empty,
                    counts.excluded.escaped,
                    counts.excluded.error,
                )
            )
    if rows:
        base.console.print(
            "case                arm     counted  pass  fail  empty  escaped  error",
            markup=False,
        )
        for case_id, arm, counted, passed, failed, empty, escaped, error in rows:
            base.console.print(
                f"{case_id:<19} {arm:<7} {counted:<8} {passed:<5} {failed:<5} "
                f"{empty:<6} {escaped:<8} {error}",
                markup=False,
            )
    if report.unassigned_runs:
        base.console.print(
            f"Unassigned runs: {len(report.unassigned_runs)} "
            "(pass --before-run/--after-run or set the arm with `afinar verdict set --arm`)",
            markup=False,
        )
    base.console.print(f"Human verdicts used: {report.human_verdicts_used}", markup=False)


def _optimize_original(pack: Path) -> Path | None:
    """`<out>/pack/<name>` from optimize keeps the old skill in `<out>/original/<name>`."""
    out = pack.parent.parent
    original = out / "original" / pack.name
    if pack.parent.name != "pack" or not (original / "SKILL.md").is_file():
        return None
    # A link would run some other folder's scripts as the original.
    if any(p.is_symlink() for p in (original.parent, original, original / "SKILL.md")):
        return None
    try:
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    schema = report.get("schema") if isinstance(report, dict) else None
    return original if str(schema).startswith("afinar.optimize/") else None


def _skill_folder(path: Path, root: Path) -> Path:
    folder = resolve_user_path(path, root)
    if not is_pack_file(folder, "SKILL.md"):
        hint = "Pass --allow-root if the folder is outside the project."
        raise AfinarError(f"No readable SKILL.md in {folder}", hint=hint, exit_code=2)
    return folder


def filing_ready_cmd(
    pack: Path = typer.Argument(..., help="Skill pack with evals/history"),
    ref: str | None = typer.Option(
        None, "--ref", help="Upstream target, owner/repo#N (echoed in the report)"
    ),
    min_runs: int = typer.Option(
        3, "--min-runs", help="Counted runs needed per arm for each guard and trap case"
    ),
    guard_case: list[str] | None = typer.Option(
        None, "--guard-case", help="Treat this case id as a guard (repeatable)"
    ),
    trap_case: list[str] | None = typer.Option(
        None, "--trap-case", help="Treat this case id as a trap (repeatable)"
    ),
    before_run: list[str] | None = typer.Option(
        None, "--before-run", help="Run id tested the old skill (repeatable)"
    ),
    after_run: list[str] | None = typer.Option(
        None, "--after-run", help="Run id tested the new skill (repeatable)"
    ),
    original: Path | None = typer.Option(
        None, "--original", help="Old skill folder, whose scripts the new ones are probed against"
    ),
    candidate: Path | None = typer.Option(
        None, "--candidate", help="New skill folder (default: the pack)"
    ),
    allow_root: Path | None = typer.Option(
        None,
        "--allow-root",
        help="Absolute directory that may hold a skill pack outside the workspace (user opt-in).",
    ),
    json_out: bool = typer.Option(False, "--json", help="Machine JSON"),
) -> None:
    """Exit 0 when filing-ready, 1 when not ready, 2 on bad input. Read-only."""
    if allow_root is not None:
        set_cli_allow_root(allow_root.expanduser().resolve())
    dest = resolve_user_path(pack, project_root())
    try:
        root = project_root()
        # A folder found automatically may be unreadable; the probes then say so.
        old = _skill_folder(original, root) if original else _optimize_original(dest)
        report = evaluate_filing_readiness(
            dest,
            ref=ref,
            min_runs=min_runs,
            guard_cases=guard_case or [],
            trap_cases=trap_case or [],
            before_runs=before_run or [],
            after_runs=after_run or [],
            original_skill=old,
            candidate_skill=_skill_folder(candidate, root) if candidate else None,
        )
    except AfinarError as exc:
        _exit_with_error(exc, machine=json_out)
    except PathTraversalError as exc:
        _exit_with_error(AfinarError(str(exc), exit_code=2), machine=json_out)
    if json_out:
        base._emit_json(report.to_dict())
    else:
        _print_text_report(report)
    raise typer.Exit(0 if report.ready else 1)
