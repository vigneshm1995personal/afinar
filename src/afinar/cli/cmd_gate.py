"""CLI commands."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import typer

import afinar.cli.base as base
from afinar.cli.gate_output import _exit_with_error, _finish_gate
from afinar.engine.models import infra_lost_sec
from afinar.errors import AfinarError, timeout_harness_error
from afinar.gate import run_check
from afinar.no_skill_baseline import run_default_baseline
from afinar.path_traversal import PathTraversalError
from afinar.paths import is_skill_pack, project_root, resolve_user_path


def _tryout_checks(target: Path, case_id: str, *, machine: bool) -> list:
    from afinar.pack_edit import tryout_checks
    from afinar.paths import is_skill_pack

    dest = resolve_user_path(target, project_root())
    if not is_skill_pack(dest):
        _exit_with_error(
            AfinarError(
                f"Not a skill pack: {dest}",
                hint="Pass a skill folder with SKILL.md and evals/.",
                exit_code=2,
            ),
            machine=machine,
        )
    try:
        return tryout_checks(dest, case_id)
    except AfinarError as exc:
        _exit_with_error(exc, machine=machine)
    raise AssertionError("unreachable")


def _run_baseline_gate(
    *,
    target: Path,
    baseline_skill: Path | None,
    skill_version: Path | None,
    harness: str | None,
    sandbox: str,
    summary: str,
    json_out: bool,
    model: str | None,
    timeout: int | None,
    key_env: list[str] | None,
    no_judge: bool,
    case_id: str | None = None,
) -> None:
    from afinar.baseline import (
        format_baseline_table,
        merge_baseline_into_report,
        run_baseline_comparison,
    )

    base._bind_key_env(key_env)
    machine = json_out or summary == "json"
    try:
        comp = run_baseline_comparison(
            target,
            baseline_skill=baseline_skill,
            skill_version=skill_version,
            harness=harness,
            sandbox=sandbox,
            model=model,
            timeout=timeout,
            no_judge=no_judge,
            source="cli",
            case_id=case_id,
        )
    except AfinarError as exc:
        _exit_with_error(exc, machine=machine)
    except PathTraversalError as exc:
        _exit_with_error(AfinarError(str(exc), exit_code=2), machine=machine)
    table = format_baseline_table(comp)
    if machine:
        payload = comp.to_dict()
        if comp.exit_code != 2:
            payload["report"] = merge_baseline_into_report({}, comp)
        base._emit_json(payload)
    elif summary == "github":
        import os
        from pathlib import Path as P

        base.console.print(table, markup=False)
        gh = os.environ.get("GITHUB_STEP_SUMMARY")
        if gh:
            path = P(gh)
            prev = path.read_text(encoding="utf-8") if path.exists() else ""
            path.write_text(prev + table + "\n", encoding="utf-8")
    else:
        base.console.print(table, markup=False)
    if comp.message:
        base.console.print(comp.message, markup=False)
    raise typer.Exit(comp.exit_code)


def _run_gate(
    *,
    target: Path,
    skill: Path | None,
    harness: str | None,
    sandbox: str,
    expect_fail: bool,
    summary: str,
    json_out: bool,
    model: str | None,
    timeout: int | None,
    temperature: float | None,
    reasoning_effort: str | None,
    key_env: list[str] | None = None,
    case_id: str | None = None,
    no_judge: bool = False,
    verbose: bool = False,
    allow_root: Path | None = None,
    baseline: bool = False,
    baseline_skill: Path | None = None,
    skill_version: Path | None = None,
    no_baseline: bool = False,
    refresh_baseline: bool = False,
) -> None:
    from afinar.allow_root import set_cli_allow_root

    if allow_root is not None:
        set_cli_allow_root(allow_root.expanduser().resolve())
    machine = json_out or summary == "json"
    if no_baseline and refresh_baseline:
        _exit_with_error(
            AfinarError(
                "Pick one: --no-baseline or --refresh-baseline.",
                exit_code=2,
            ),
            machine=machine,
        )
    if no_baseline and (baseline or baseline_skill is not None):
        _exit_with_error(
            AfinarError(
                "--no-baseline cannot be combined with --baseline or --baseline-skill.",
                exit_code=2,
            ),
            machine=machine,
        )
    if refresh_baseline and (baseline or baseline_skill is not None):
        _exit_with_error(
            AfinarError(
                "--refresh-baseline applies to the default no-skill baseline; "
                "--baseline always reruns it.",
                exit_code=2,
            ),
            machine=machine,
        )
    if baseline or baseline_skill is not None:
        _run_baseline_gate(
            target=target,
            baseline_skill=baseline_skill,
            harness=harness,
            sandbox=sandbox,
            summary=summary,
            json_out=json_out,
            model=model,
            timeout=timeout,
            key_env=key_env,
            no_judge=no_judge,
            skill_version=skill_version,
            case_id=case_id,
        )
    base._bind_key_env(key_env)
    checks = None
    tryout = False
    if case_id:
        checks = _tryout_checks(target, case_id, machine=machine)
        tryout = True
    pack_dir = resolve_user_path(target, project_root())
    default_baseline = (
        not no_baseline
        and not (baseline or baseline_skill is not None)
        and not case_id
        and not expect_fail
        and pack_dir.is_dir()
        and is_skill_pack(pack_dir)
    )
    started = time.monotonic()
    try:
        result = run_check(
            target,
            skill=skill,
            harness=harness,
            sandbox=sandbox,
            expect_fail=expect_fail,
            model=model,
            timeout=timeout,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            source="cli",
            checks=checks,
            tryout=tryout,
            no_judge=no_judge,
        )
    except subprocess.TimeoutExpired as exc:
        blocked = timeout_harness_error(exc)
        if blocked is None:
            raise
        _exit_with_error(blocked, machine=machine)
    except PathTraversalError as exc:
        _exit_with_error(AfinarError(str(exc), exit_code=2), machine=machine)
    lost_sec = infra_lost_sec(result.report.tasks) if result.report else 0.0
    skill_wall = round(time.monotonic() - started - lost_sec, 3)
    no_skill = None
    if default_baseline:
        no_skill = run_default_baseline(
            pack_dir,
            result,
            skill_wall_sec=skill_wall,
            harness=harness,
            sandbox=sandbox,
            model=model,
            timeout=timeout,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            no_judge=no_judge,
            refresh=refresh_baseline,
        )
    _finish_gate(
        result,
        machine=machine,
        summary=summary,
        verbose=verbose,
        no_skill=no_skill,
        no_skill_enabled=machine and not (baseline or baseline_skill is not None),
    )


def check_pack(
    pack: Path = typer.Argument(..., help="Skill pack directory (SKILL.md + evals/)"),
    harness: str | None = typer.Option(None, "--harness", help=base._HARNESS_HELP),
    sandbox: str = typer.Option("local", "--sandbox", help=base._SANDBOX_HELP),
    expect_fail: bool = typer.Option(
        False,
        "--expect-fail",
        help="Exit 0 only if the suite is red (sabotaged / intentional-fail)",
    ),
    summary: str = typer.Option("cli", "--summary", help="cli | github | json"),
    json_out: bool = typer.Option(False, "--json", help="Machine JSON (not the primary UX)"),
    model: str | None = typer.Option(None, "--model", help="Requested model id"),
    timeout: int | None = typer.Option(None, "--timeout", help="Per-task timeout seconds"),
    temperature: float | None = typer.Option(None, "--temperature", help="Temperature (0–2)"),
    reasoning_effort: str | None = typer.Option(
        None, "--reasoning-effort", help="Reasoning effort: low | medium | high | ultra"
    ),
    key_env: list[str] | None = typer.Option(None, "--key-env", help=base._KEY_ENV_HELP),
    case_id: str | None = typer.Option(
        None, "--case", "--id", help="Run this check only (try-out)"
    ),
    no_judge: bool = typer.Option(
        False,
        "--no-judge",
        help="Skip the decision model (quality is not scored). Still needs a signed-in agent.",
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        help="Print the sanitized upstream scoring reason when scoring cannot run.",
    ),
    allow_root: Path | None = typer.Option(
        None,
        "--allow-root",
        help="Absolute directory that may hold a skill pack outside the workspace (user opt-in).",
    ),
    no_baseline: bool = typer.Option(
        False,
        "--no-baseline",
        help="Skip the no-skill comparison (default: on, cached).",
    ),
    refresh_baseline: bool = typer.Option(
        False,
        "--refresh-baseline",
        help="Rerun the no-skill comparison instead of using the cached result.",
    ),
    baseline: bool = typer.Option(
        False,
        "--baseline",
        help=(
            "Legacy strict comparison: rerun no skill live and exit 1 on regression or "
            "0% activation. Plain `check` already includes a cached no-skill baseline."
        ),
    ),
    baseline_skill: Path | None = typer.Option(
        None,
        "--baseline-skill",
        help="Older skill folder to compare (SKILL.md only is fine). Implies --baseline.",
    ),
    skill_version: Path | None = typer.Option(
        None,
        "--skill",
        help="With --baseline, use this folder for the skill arm (defaults to the pack).",
    ),
) -> None:
    """Exit 0 if green, 1 if red, 2 if it cannot run. Runs pack-local evals/cases.yaml."""
    _run_gate(
        target=pack,
        skill=None,
        harness=harness,
        sandbox=sandbox,
        expect_fail=expect_fail,
        summary=summary,
        json_out=json_out,
        model=model,
        timeout=timeout,
        temperature=temperature,
        reasoning_effort=reasoning_effort,
        key_env=key_env,
        case_id=case_id,
        no_judge=no_judge,
        verbose=verbose,
        allow_root=allow_root,
        baseline=baseline or baseline_skill is not None,
        baseline_skill=baseline_skill,
        skill_version=skill_version,
        no_baseline=no_baseline,
        refresh_baseline=refresh_baseline,
    )


def run_suite(
    suite: Path = typer.Argument(..., help="Skill pack directory or eval suite YAML"),
    skill: Path | None = typer.Option(None, "--skill", help="Override the skill folder"),
    harness: str | None = typer.Option(None, "--harness", help=base._HARNESS_HELP),
    sandbox: str = typer.Option("local", "--sandbox", help=base._SANDBOX_HELP),
    expect_fail: bool = typer.Option(
        False,
        "--expect-fail",
        help="Exit 0 only if the suite is red (sabotaged / intentional-fail)",
    ),
    summary: str = typer.Option("cli", "--summary", help="cli | github | json"),
    json_out: bool = typer.Option(False, "--json", help="Machine JSON (not the primary UX)"),
    model: str | None = typer.Option(None, "--model", help="Requested model id"),
    timeout: int | None = typer.Option(None, "--timeout", help="Per-task timeout seconds"),
    temperature: float | None = typer.Option(None, "--temperature", help="Temperature (0–2)"),
    reasoning_effort: str | None = typer.Option(
        None, "--reasoning-effort", help="Reasoning effort: low | medium | high | ultra"
    ),
    key_env: list[str] | None = typer.Option(None, "--key-env", help=base._KEY_ENV_HELP),
    no_baseline: bool = typer.Option(
        False,
        "--no-baseline",
        help="Skip the no-skill comparison (default: on, cached).",
    ),
    refresh_baseline: bool = typer.Option(
        False,
        "--refresh-baseline",
        help="Rerun the no-skill comparison instead of using the cached result.",
    ),
) -> None:
    """Run an eval pack or suite YAML. Prefer `afinar check` for CI."""
    notice = "Prefer `afinar check` for CI."
    if json_out or summary == "json":
        sys.stderr.write(notice + "\n")
    else:
        base.console.print(notice)
    _run_gate(
        target=suite,
        skill=skill,
        harness=harness,
        sandbox=sandbox,
        expect_fail=expect_fail,
        summary=summary,
        json_out=json_out,
        model=model,
        timeout=timeout,
        temperature=temperature,
        reasoning_effort=reasoning_effort,
        key_env=key_env,
        no_baseline=no_baseline,
        refresh_baseline=refresh_baseline,
    )
