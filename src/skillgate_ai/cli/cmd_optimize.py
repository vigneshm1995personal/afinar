"""CLI: skillgate optimize — improve a skill pack against eval cases."""

from __future__ import annotations

from pathlib import Path

import typer

import skillgate_ai.cli.base as base
from skillgate_ai.cli.gate_output import _exit_with_error
from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.config import build_config
from skillgate_ai.optimize.run import run_optimize
from skillgate_ai.paths import is_skill_pack, project_root, resolve_user_path


def _option_from_command_line(ctx: typer.Context, name: str) -> bool:
    from typer._click.core import ParameterSource

    return ctx.get_parameter_source(name) == ParameterSource.COMMANDLINE


def optimize_cmd(
    ctx: typer.Context,
    pack: Path = typer.Argument(..., help="Skill folder with SKILL.md and evals/cases.yaml"),
    final_runs: int | None = typer.Option(
        None, "--final-runs", help="Final-check repeats per case (1–10)"
    ),
    parallel: int | None = typer.Option(
        None,
        "--parallel",
        help="Agent runs at once (1–4, default 3); forced to 1 for ollama or with --no-isolate-mcp",
    ),
    runs: int | None = typer.Option(None, "--runs", hidden=True),
    budget: float = typer.Option(5.0, "--budget", help="USD spend cap (> 0)"),
    holdout: float = typer.Option(0.3, "--holdout", help="Held-out fraction per role"),
    seed: int = typer.Option(0, "--seed", help="Split and variant seed"),
    min_cases: int = typer.Option(6, "--min-cases", help="Minimum authored cases"),
    max_rounds: int = typer.Option(6, "--max-rounds", help="Maximum proposer rounds (0–20)"),
    optimizer_model: str | None = typer.Option(
        None, "--optimizer-model", help="Optimizer CLI:model"
    ),
    harness: str | None = typer.Option(None, "--harness", help=base._HARNESS_HELP),
    agent_model: str | None = typer.Option(
        None,
        "--agent-model",
        help=(
            "Required (or models.agent in evals/optimize.yaml): reference/agent-under-test model"
        ),
    ),
    agent_run_usd: float | None = typer.Option(
        None, "--agent-run-usd", help="Override $ per agent-under-test run (0 = unmetered)"
    ),
    judge: str = typer.Option(
        "jev", "--judge", help="Grader provider for the check path (jev, clef, …)"
    ),
    second_judge: str = typer.Option(
        "openrouter:cloudflare/clef",
        "--second-judge",
        help=(
            "Second grader on every repeat (openrouter:cloudflare/clef, "
            "openrouter:cloudflare/clef-flash, clef, clef-flash)"
        ),
    ),
    model_ladder: str | None = typer.Option(
        None,
        "--model-ladder",
        help=(
            "Comma-separated cheaper models to try (model or harness:model); "
            "default: suggested list"
        ),
    ),
    roles_file: Path | None = typer.Option(None, "--roles", help="YAML roles sidecar"),
    trap: list[str] | None = typer.Option(None, "--trap", help="Trap case id"),
    guard: list[str] | None = typer.Option(None, "--guard", help="Guard case id"),
    config_file: Path | None = typer.Option(None, "--config", help="optimize.yaml config path"),
    out: Path | None = typer.Option(None, "--out", help="Output directory"),
    timeout: int | None = typer.Option(None, "--timeout", help="Per-task timeout seconds"),
    no_cache: bool = typer.Option(False, "--no-cache", help="Disable baseline run cache"),
    cache_ttl_days: float = typer.Option(
        7.0, "--cache-ttl-days", help="TTL for cached baseline runs (days)"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Plan only; no paid calls"),
    keep_sandbox: bool = typer.Option(False, "--keep-sandbox", help="Keep run root after finish"),
    no_isolate_mcp: bool = typer.Option(
        False,
        "--no-isolate-mcp",
        help="Let the agent under test load your global MCP servers (also forces --parallel 1)",
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit machine JSON"),
    key_env: list[str] | None = typer.Option(None, "--key-env", help=base._KEY_ENV_HELP),
) -> None:
    """Optimize a skill pack against its eval cases."""
    base._bind_key_env(key_env)
    root = project_root()
    pack = resolve_user_path(pack, root)
    machine = json_out
    if not is_skill_pack(pack):
        _exit_with_error(
            SkillGateError(f"Not a skill pack: {pack}", exit_code=2),
            machine=machine,
        )
    cli_map: dict = {
        "final_runs": final_runs if _option_from_command_line(ctx, "final_runs") else None,
        "runs": runs,
        "budget_usd": budget,
        "holdout": holdout,
        "seed": seed,
        "min_cases": min_cases,
        "max_rounds": max_rounds,
        "optimizer_model": optimizer_model,
        "harness": harness,
        "agent_model": agent_model,
        "agent_run_usd": agent_run_usd,
        "judge": judge,
        "second_judge": second_judge,
        "model_ladder": model_ladder,
        "roles_file": str(roles_file) if roles_file else None,
        "trap": trap or [],
        "guard": guard or [],
        "config_file": str(config_file) if config_file else None,
        "out": str(out) if out else None,
        "timeout": timeout,
        "dry_run": dry_run,
        "keep_sandbox": keep_sandbox,
    }
    if parallel is not None and _option_from_command_line(ctx, "parallel"):
        cli_map["parallel"] = parallel
    if no_isolate_mcp:
        cli_map["isolate_mcp"] = False
    if _option_from_command_line(ctx, "no_cache"):
        cli_map["cache"] = False
    if _option_from_command_line(ctx, "cache_ttl_days"):
        cli_map["cache_ttl_days"] = cache_ttl_days
    try:
        cfg = build_config(pack, cli_map)
    except SkillGateError as exc:
        _exit_with_error(exc, machine=machine)
    try:
        outcome = run_optimize(cfg)
    except SkillGateError as exc:
        _exit_with_error(exc, machine=machine)
    if machine:
        base._emit_json(outcome.report or outcome.plan or {})
    else:
        base.console.print(f"Optimize finished: {outcome.label}", markup=False)
    raise typer.Exit(outcome.exit_code)
