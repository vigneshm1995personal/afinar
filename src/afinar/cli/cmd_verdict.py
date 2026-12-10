"""CLI: afinar verdict — record your own pass or fail for a past run."""

from __future__ import annotations

from pathlib import Path

import typer

import afinar.cli.base as base
from afinar.cli.gate_output import _exit_with_error
from afinar.errors import AfinarError
from afinar.history import (
    append_human_verdict,
    latest_human_verdicts,
    load_history,
    make_human_verdict,
)
from afinar.paths import is_skill_pack, project_root, resolve_user_path

verdict_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Record your own pass or fail for a past run. The judge's result is kept.",
)


def _pack_and_runs(pack: Path, *, machine: bool) -> tuple[Path, dict[str, dict]]:
    dest = resolve_user_path(pack, project_root())
    if not is_skill_pack(dest):
        _exit_with_error(
            AfinarError(
                f"Not a skill pack: {dest}",
                hint="Pass the folder that holds evals/ and SKILL.md.",
                exit_code=2,
            ),
            machine=machine,
        )
    runs = {row["run_id"]: row for row in load_history(dest, limit=0)}
    return dest, runs


def _require_run(runs: dict[str, dict], run_id: str, *, machine: bool) -> None:
    if run_id not in runs:
        _exit_with_error(
            AfinarError(
                f"No run named {run_id} in this pack's history.",
                hint="Run `afinar history --pack <pack>` to list run ids.",
                exit_code=2,
            ),
            machine=machine,
        )


def verdict_set(
    pack: Path = typer.Argument(..., help="Skill pack"),
    run: str = typer.Option(..., "--run", help="Run id from afinar history"),
    pass_: bool = typer.Option(False, "--pass"),
    fail: bool = typer.Option(False, "--fail"),
    case: str | None = typer.Option(None, "--case"),
    arm: str | None = typer.Option(None, "--arm", help="before | after"),
    by: str | None = typer.Option(None, "--by"),
    note: str | None = typer.Option(None, "--note"),
) -> None:
    if pass_ == fail:
        _exit_with_error(
            AfinarError("Pass exactly one of --pass or --fail.", exit_code=2),
            machine=False,
        )
    dest, runs = _pack_and_runs(pack, machine=False)
    _require_run(runs, run, machine=False)
    try:
        hv = make_human_verdict(
            "pass" if pass_ else "fail",
            by=by,
            note=note,
            case_id=case,
            arm=arm,
        )
    except ValueError as exc:
        _exit_with_error(AfinarError(str(exc), exit_code=2), machine=False)
    written = append_human_verdict(dest, run, hv)
    if written is None:
        _exit_with_error(
            AfinarError("Could not write evals/history (read-only pack?).", exit_code=1),
            machine=False,
        )
    label = "pass" if pass_ else "fail"
    case_suffix = f" case {case}" if case else ""
    judge_passed = runs[run].get("passed")
    base.console.print(
        f"Recorded human verdict {label} for run {run}{case_suffix}. "
        f"Judge result unchanged (passed={judge_passed}).",
        markup=False,
    )


def verdict_clear(
    pack: Path = typer.Argument(..., help="Skill pack"),
    run: str = typer.Option(..., "--run", help="Run id from afinar history"),
    case: str | None = typer.Option(None, "--case"),
) -> None:
    dest, runs = _pack_and_runs(pack, machine=False)
    _require_run(runs, run, machine=False)
    try:
        hv = make_human_verdict(None, case_id=case)
    except ValueError as exc:
        _exit_with_error(AfinarError(str(exc), exit_code=2), machine=False)
    written = append_human_verdict(dest, run, hv)
    if written is None:
        _exit_with_error(
            AfinarError("Could not write evals/history (read-only pack?).", exit_code=1),
            machine=False,
        )
    case_suffix = f" case {case}" if case else ""
    base.console.print(
        f"Cleared human verdict for run {run}{case_suffix}.",
        markup=False,
    )


def verdict_list(
    pack: Path = typer.Argument(..., help="Skill pack"),
    run: str | None = typer.Option(None, "--run"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    dest, runs = _pack_and_runs(pack, machine=json_out)
    if run is not None:
        _require_run(runs, run, machine=json_out)
    entries = latest_human_verdicts(dest)
    if run is not None:
        entries = {key: val for key, val in entries.items() if key[0] == run}
    records: list[dict[str, object]] = []
    for (run_id, case_id), hv in sorted(
        entries.items(), key=lambda item: (item[0][0], item[0][1] or "")
    ):
        judge_passed = runs.get(run_id, {}).get("passed")
        records.append(
            {
                "run_id": run_id,
                "case_id": case_id,
                "verdict": hv.get("verdict"),
                "arm": hv.get("arm"),
                "by": hv.get("by"),
                "at": hv.get("at"),
                "note": hv.get("note"),
                "judge_passed": judge_passed,
            }
        )
    if json_out:
        base._emit_json(records)
        return
    if not records:
        base.console.print("No human verdicts yet.", markup=False)
        return
    for rec in records:
        jp = rec["judge_passed"]
        if jp is True:
            judge_label = "pass"
        elif jp is False:
            judge_label = "fail"
        else:
            judge_label = "-"
        human = rec["verdict"] or "cleared"
        base.console.print(
            f"{rec['run_id']}  case={rec['case_id'] or '-'}  "
            f"human={human}  judge={judge_label}  by={rec['by'] or '-'}  {rec['at']}",
            markup=False,
        )


def register_verdict_commands(root: typer.Typer) -> None:
    verdict_app.command("set")(verdict_set)
    verdict_app.command("clear")(verdict_clear)
    verdict_app.command("list")(verdict_list)
    root.add_typer(verdict_app, name="verdict")
