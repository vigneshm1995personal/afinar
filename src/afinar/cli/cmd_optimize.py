"""CLI: afinar optimize — propose and verify a fixed SKILL.md from failing eval cases."""

from __future__ import annotations

import shlex
import sys
from datetime import datetime
from pathlib import Path

import typer

import afinar.cli.base as base
from afinar.allow_root import set_cli_allow_root
from afinar.cli.gate_output import _exit_with_error
from afinar.compat_paths import state_dir_under
from afinar.errors import AfinarError
from afinar.optimize.models import OptimizeConfig
from afinar.optimize.run import run_optimize
from afinar.path_traversal import PathTraversalError
from afinar.paths import is_skill_pack, project_root, resolve_user_path


def _default_out_dir(root: Path, pack: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return state_dir_under(root) / "optimize" / f"{pack.name}-{stamp}"


def _format_invoked_command() -> str:
    argv = list(sys.argv[1:])
    if argv:
        return "afinar " + " ".join(shlex.quote(arg) for arg in argv)
    return "afinar optimize"


def _print_text_summary(report: dict[str, object]) -> None:
    base.console.print(
        f"Optimize {report.get('status')}: {report.get('stopped_reason')}",
        markup=False,
    )
    base.console.print(f"Command: {report.get('command')}", markup=False)
    base.console.print(
        f"Models: agent={report.get('agent_model')} optimizer={report.get('optimizer_model')} "
        f"judge={report.get('judge')}",
        markup=False,
    )
    before = report.get("before")
    after = report.get("after")
    if isinstance(before, dict) and isinstance(after, dict):
        base.console.print(
            f"Before: {before.get('cases_passed', 0)}/{before.get('cases_total', 0)} "
            f"(train {before.get('train_passed', 0)}/{before.get('train_total', 0)}, "
            f"held-out {before.get('held_out_passed', 0)}/{before.get('held_out_total', 0)})",
            markup=False,
        )
        base.console.print(
            f"After:  {after.get('cases_passed', 0)}/{after.get('cases_total', 0)} "
            f"(train {after.get('train_passed', 0)}/{after.get('train_total', 0)}, "
            f"held-out {after.get('held_out_passed', 0)}/{after.get('held_out_total', 0)})",
            markup=False,
        )
    warnings = report.get("warnings")
    for warning in warnings if isinstance(warnings, list) else []:
        base.console.print(f"Warning: {warning}", markup=False, soft_wrap=True)
    base.console.print(f"Output: {report.get('out_dir')}", markup=False)
    base.console.print(f"Fixed SKILL.md: {report.get('optimized_skill_path')}", markup=False)
    base.console.print(f"Delta: {report.get('delta_command')}", markup=False)
    base.console.print(f"Filing-ready: {report.get('filing_ready_command')}", markup=False)


def optimize_cmd(
    pack: Path = typer.Argument(..., help="Skill pack folder with SKILL.md and evals/cases.yaml"),
    harness: str | None = typer.Option(None, "--harness", help=base._HARNESS_HELP),
    model: str | None = typer.Option(None, "--model", help="Requested agent model id"),
    optimizer_harness: str | None = typer.Option(
        None,
        "--optimizer-harness",
        help="Harness used to propose SKILL.md edits (defaults to --harness)",
    ),
    optimizer_model: str | None = typer.Option(
        None,
        "--optimizer-model",
        help="Model used to propose SKILL.md edits (defaults to --model)",
    ),
    max_rounds: int = typer.Option(3, "--max-rounds", help="Maximum proposer rounds (0-20)"),
    verify_runs: int = typer.Option(
        1,
        "--verify-runs",
        help="Before/after verification repeats per arm (1-10; 3 meets filing-ready default)",
    ),
    holdout: float = typer.Option(
        0.3,
        "--holdout",
        help="Held-out fraction per role (0.0-0.99)",
    ),
    seed: int = typer.Option(0, "--seed", help="Deterministic train/held-out split seed"),
    trap: list[str] | None = typer.Option(
        None, "--trap", help="Treat this case id as a trap (repeatable)"
    ),
    guard: list[str] | None = typer.Option(
        None, "--guard", help="Treat this case id as a guard (repeatable)"
    ),
    out: Path | None = typer.Option(
        None,
        "--out",
        help="Output folder for fixed SKILL.md, runnable pack, diff, and report",
    ),
    resume: Path | None = typer.Option(
        None,
        "--resume",
        help="--out folder of a stopped run: reuse its finished steps (same pack and options)",
    ),
    sandbox: str = typer.Option("local", "--sandbox", help=base._SANDBOX_HELP),
    timeout: int | None = typer.Option(None, "--timeout", help="Per-task timeout seconds"),
    no_judge: bool = typer.Option(False, "--no-judge", help="Skip the decision model"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Run split and preflight leak check only; no agent calls"
    ),
    allow_root: Path | None = typer.Option(
        None,
        "--allow-root",
        help="Absolute directory that may hold a skill pack outside the workspace (user opt-in).",
    ),
    key_env: list[str] | None = typer.Option(None, "--key-env", help=base._KEY_ENV_HELP),
    json_out: bool = typer.Option(False, "--json", help="Machine JSON"),
) -> None:
    """Propose a fixed SKILL.md from failing cases and verify before/after with held-out checks."""
    base._bind_key_env(key_env)
    if allow_root is not None:
        set_cli_allow_root(allow_root.expanduser().resolve())
    root = project_root()
    try:
        resolved_pack = resolve_user_path(pack, root)
    except PathTraversalError as exc:
        _exit_with_error(AfinarError(str(exc), exit_code=2), machine=json_out)
    if not is_skill_pack(resolved_pack):
        _exit_with_error(
            AfinarError(
                f"Not a skill pack: {resolved_pack}",
                hint="Pass the folder that holds evals/ and SKILL.md.",
                exit_code=2,
            ),
            machine=json_out,
        )
    if resume is not None:
        resume = resume.expanduser().resolve()
        if out is not None and out.expanduser().resolve() != resume:
            _exit_with_error(
                AfinarError("--resume and --out name different folders.", exit_code=2),
                machine=json_out,
            )
        out = resume
    out_dir = (
        out.expanduser().resolve() if out is not None else _default_out_dir(root, resolved_pack)
    )
    cfg = OptimizeConfig(
        pack=resolved_pack,
        out=out_dir,
        root=root,
        harness=harness,
        model=model,
        optimizer_harness=optimizer_harness,
        optimizer_model=optimizer_model,
        max_rounds=max_rounds,
        verify_runs=verify_runs,
        holdout=holdout,
        seed=seed,
        timeout=timeout,
        no_judge=no_judge,
        sandbox=sandbox,
        trap=tuple(trap or ()),
        guard=tuple(guard or ()),
        dry_run=dry_run,
        resume=resume is not None,
        command=_format_invoked_command(),
        source="cli",
    )
    try:
        outcome = run_optimize(
            cfg,
            echo=(lambda _m: None) if json_out else (lambda m: base.console.print(m, markup=False)),
        )
    except AfinarError as exc:
        _exit_with_error(exc, machine=json_out)
    except PathTraversalError as exc:
        _exit_with_error(AfinarError(str(exc), exit_code=2), machine=json_out)

    if json_out:
        base._emit_json(outcome.plan if outcome.plan is not None else outcome.report)
    elif outcome.plan is not None:
        split = outcome.plan.get("split")
        base.console.print(
            f"Dry run ok (preflight leak check passed). Split: {split}",
            markup=False,
        )
    else:
        _print_text_summary(outcome.report)
    raise typer.Exit(outcome.exit_code)
