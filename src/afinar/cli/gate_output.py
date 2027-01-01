"""CLI gate output helpers."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import NoReturn

import typer

import afinar.cli.base as base
from afinar.errors import AfinarError, error_payload
from afinar.no_skill_baseline import NoSkillBaselineDict, format_no_skill_block
from afinar.report import format_cli, format_github, report_to_dict
from afinar.scrub import scrub_browser_payload


def _present_check(result, *, verbose: bool = False) -> None:
    if result.error:
        base.console.print(result.error["message"], markup=False)
        hint = result.error.get("hint")
        if hint:
            base.console.print(hint, markup=False)
        if verbose:
            diag = result.error.get("auth_diagnostics")
            if isinstance(diag, dict):
                _print_auth_diagnostics(diag)
    elif result.report is not None:
        base.console.print(format_cli(result.report))
        if verbose:
            for line in _verbose_scoring_lines(result.report):
                base.console.print(line)


def _print_auth_diagnostics(diag: dict) -> None:
    base.console.print("Auth diagnostics:", markup=False)
    for key in (
        "harness",
        "exit_code",
        "auth_status_before",
        "auth_status_after_runner_env",
        "auth_status_after_host_env",
        "auth_flipped",
    ):
        if key in diag:
            base.console.print(f"  {key}: {diag[key]}", markup=False)
    summary = diag.get("command_summary")
    if summary:
        base.console.print(f"  command: {' '.join(str(x) for x in summary)}", markup=False)
    env_flags = diag.get("env_presence")
    if isinstance(env_flags, dict):
        present = [name for name, ok in env_flags.items() if ok]
        if present:
            base.console.print(f"  env present: {', '.join(present)}", markup=False)
    tail = (diag.get("stderr_tail") or "").strip()
    if not tail:
        tail = (diag.get("stdout_tail") or "").strip()
    if tail:
        base.console.print("  tail:", markup=False)
        base.console.print(tail, markup=False)


def _verbose_scoring_lines(report) -> list[str]:
    lines: list[str] = []
    for task in report.tasks:
        judge = task.judge if isinstance(task.judge, dict) else {}
        extra = str(judge.get("upstream") or "").strip() if isinstance(judge, dict) else ""
        if extra:
            lines.append(f"  {task.task_id}: {extra}")
    return lines


def _exit_with_error(exc: AfinarError, *, machine: bool) -> NoReturn:
    if machine:
        payload: dict = {
            "error": exc.message,
            "hint": exc.hint,
            "exit_code": exc.exit_code,
        }
        extra = error_payload(exc)
        if extra.get("auth_diagnostics"):
            payload["auth_diagnostics"] = extra["auth_diagnostics"]
        if extra.get("escaped_paths"):
            payload["escaped_paths"] = extra["escaped_paths"]
            payload["escaped_path_count"] = extra.get("escaped_path_count")
        if extra.get("escaped_details"):
            payload["escaped_details"] = extra["escaped_details"]
        base._emit_json(payload)
    else:
        base.console.print(exc.render())
    raise typer.Exit(exc.exit_code) from None


def _emit_no_skill_warning(
    block: NoSkillBaselineDict | None,
    *,
    machine: bool,
    github: bool,
) -> None:
    if not block or block.get("status") != "ok":
        return
    warning = block.get("warning")
    if not warning:
        return
    if machine or github:
        sys.stderr.write(f"{warning}\n")


def _finish_gate(
    result,
    *,
    machine: bool,
    summary: str,
    verbose: bool,
    no_skill: NoSkillBaselineDict | None = None,
    no_skill_enabled: bool = False,
) -> NoReturn:
    if not machine and summary != "github":
        _present_check(result, verbose=verbose)
        if no_skill is not None:
            text = format_no_skill_block(no_skill)
            if text:
                base.console.print(text, markup=False)
        _emit_no_skill_warning(no_skill, machine=False, github=False)
        if result.error or result.report is None:
            raise typer.Exit(result.exit_code)
        if result.expect_fail_notice:
            base.console.print(result.expect_fail_notice)
        raise typer.Exit(result.exit_code)
    if result.error:
        if machine:
            payload: dict = {
                "error": result.error["message"],
                "hint": result.error.get("hint"),
                "exit_code": result.exit_code,
            }
            if no_skill_enabled:
                payload["no_skill_baseline"] = no_skill
            if result.error.get("auth_diagnostics"):
                payload["auth_diagnostics"] = result.error["auth_diagnostics"]
            if result.error.get("infra_events"):
                payload["infra_events"] = result.error["infra_events"]
            if result.error.get("escaped_paths"):
                payload["escaped_paths"] = result.error["escaped_paths"]
                payload["escaped_path_count"] = result.error.get("escaped_path_count")
                if result.error.get("escaped_details"):
                    payload["escaped_details"] = result.error["escaped_details"]
                sys.stderr.write(
                    "Warning: the agent used files outside its workspace; run not scored.\n"
                )
            base._emit_json(payload)
        else:
            base.console.print(result.error["message"], markup=False)
            hint = result.error.get("hint")
            if hint:
                base.console.print(hint, markup=False)
        raise typer.Exit(result.exit_code)
    report = result.report
    if report is None:
        raise typer.Exit(result.exit_code)
    if machine:
        payload = scrub_browser_payload(report_to_dict(report))
        payload["no_skill_baseline"] = no_skill if no_skill_enabled else None
        base._emit_json(payload)
        _emit_no_skill_warning(no_skill, machine=True, github=False)
    else:
        text = format_github(report)
        if no_skill is not None:
            block_text = format_no_skill_block(no_skill)
            if block_text:
                text = text + "\n" + block_text + "\n"
        base.console.print(text)
        gh = os.environ.get("GITHUB_STEP_SUMMARY")
        if gh:
            path = Path(gh)
            prev = path.read_text(encoding="utf-8") if path.exists() else ""
            path.write_text(prev + text, encoding="utf-8")
        _emit_no_skill_warning(no_skill, machine=False, github=True)
    if result.expect_fail_notice:
        if machine:
            sys.stderr.write(f"{result.expect_fail_notice}\n")
        else:
            base.console.print(result.expect_fail_notice)
    raise typer.Exit(result.exit_code)
