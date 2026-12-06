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
    """Whether ``name`` was set on the CLI (Typer vendors Click as ``typer._click``)."""
    from typer._click.core import ParameterSource

    return ctx.get_parameter_source(name) == ParameterSource.COMMANDLINE


def optimize_cmd(
    ctx: typer.Context,
    pack: Path = typer.Argument(..., help="Skill folder with SKILL.md and evals/cases.yaml"),
    goal: str = typer.Option("performance", "--goal", help="performance | cost | model | ladder"),
    runs: int = typer.Option(3, "--runs", help="Runs per case (1–10; may auto-reduce)"),
    budget: float = typer.Option(5.0, "--budget", help="USD spend cap; 0 needs --budget-tokens"),
    budget_tokens: int | None = typer.Option(None, "--budget-tokens", help="Token spend cap"),
    holdout: float = typer.Option(0.3, "--holdout", help="Held-out fraction per role"),
    seed: int = typer.Option(0, "--seed", help="Split and variant seed"),
    min_cases: int = typer.Option(6, "--min-cases", help="Minimum authored cases"),
    patience: int = typer.Option(2, "--patience", help="Rounds without acceptance before stop"),
    max_rounds: int = typer.Option(6, "--max-rounds", help="Maximum optimizer rounds"),
    turns_per_round: int = typer.Option(8, "--turns-per-round", help="Agent turns per round"),
    max_diff_lines: int = typer.Option(
        40, "--max-diff-lines", help="Max changed lines across edits"
    ),
    max_diff_ratio: float | None = typer.Option(
        None, "--max-diff-ratio", help="Changed lines / editable lines"
    ),
    min_effect: float = typer.Option(0.15, "--min-effect", help="Noise gate minimum win margin"),
    overfit_gap: float = typer.Option(0.34, "--overfit-gap", help="Train vs held-out overfit gap"),
    min_saving: float = typer.Option(0.10, "--min-saving", help="Cost goal minimum token saving"),
    target_saving: float = typer.Option(
        0.30, "--target-saving", help="Cost goal early-stop saving"
    ),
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
    judge: str = typer.Option("jev", "--judge", help="Train-scoring judge provider id"),
    held_out_judge: str | None = typer.Option(
        None,
        "--held-out-judge",
        help=(
            "Second judge: openrouter:cloudflare/clef (default, Cloudflare-pinned ZDR) "
            "or openrouter:cloudflare/clef-flash; clef / clef-flash call Cloudflare "
            "directly; claude:<model> / cursor-agent:<model> are opt-in reasoning judges"
        ),
    ),
    variant_model: str | None = typer.Option(
        None, "--variant-model", help="Variant paraphrase CLI:model"
    ),
    model_ladder: str | None = typer.Option(
        None,
        "--model-ladder",
        help="Comma-separated models or harness:model rungs, cheapest first",
    ),
    refix_per_rung: bool = typer.Option(
        False,
        "--refix-per-rung",
        help="Ladder: re-run the fix phase for a rung that falls short",
    ),
    candidate: Path | None = typer.Option(None, "--candidate", help="Candidate SKILL.md or dir"),
    roles_file: Path | None = typer.Option(None, "--roles", help="YAML roles sidecar"),
    trap: list[str] | None = typer.Option(None, "--trap", help="Trap case id"),
    guard: list[str] | None = typer.Option(None, "--guard", help="Guard case id"),
    config_file: Path | None = typer.Option(None, "--config", help="optimize.yaml config path"),
    out: Path | None = typer.Option(None, "--out", help="Output directory"),
    timeout: int | None = typer.Option(None, "--timeout", help="Per-task timeout seconds"),
    no_screen: bool = typer.Option(False, "--no-screen", help="Skip cheap train screening"),
    no_cache: bool = typer.Option(False, "--no-cache", help="Disable baseline run cache"),
    cache_ttl_days: float = typer.Option(
        7.0, "--cache-ttl-days", help="TTL for cached baseline runs (days)"
    ),
    no_adaptive_repeats: bool = typer.Option(
        False, "--no-adaptive-repeats", help="Score all final/sibling repeats at full N"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Plan only; no paid calls"),
    keep_sandbox: bool = typer.Option(False, "--keep-sandbox", help="Keep run root after finish"),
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
    runs_explicit = _option_from_command_line(ctx, "runs")
    cli_map: dict = {
        "goal": goal,
        "runs": runs,
        "runs_explicit": runs_explicit,
        "budget_usd": budget,
        "budget_tokens": budget_tokens,
        "holdout": holdout,
        "seed": seed,
        "min_cases": min_cases,
        "patience": patience,
        "max_rounds": max_rounds,
        "turns_per_round": turns_per_round,
        "max_diff_lines": max_diff_lines,
        "min_effect": min_effect,
        "overfit_gap": overfit_gap,
        "min_saving": min_saving,
        "target_saving": target_saving,
        "optimizer_model": optimizer_model,
        "harness": harness,
        "agent_model": agent_model,
        "agent_run_usd": agent_run_usd,
        "judge": judge,
        "held_out_judge": held_out_judge,
        "variant_model": variant_model,
        "model_ladder": model_ladder,
        "refix_per_rung": refix_per_rung,
        "candidate": str(candidate) if candidate else None,
        "roles_file": str(roles_file) if roles_file else None,
        "trap": trap or [],
        "guard": guard or [],
        "config_file": str(config_file) if config_file else None,
        "out": str(out) if out else None,
        "timeout": timeout,
        "dry_run": dry_run,
        "keep_sandbox": keep_sandbox,
    }
    if _option_from_command_line(ctx, "no_screen"):
        cli_map["screen"] = False
    if _option_from_command_line(ctx, "no_cache"):
        cli_map["cache"] = False
    if _option_from_command_line(ctx, "cache_ttl_days"):
        cli_map["cache_ttl_days"] = cache_ttl_days
    if _option_from_command_line(ctx, "no_adaptive_repeats"):
        cli_map["adaptive_repeats"] = False
    if max_diff_ratio is not None:
        cli_map["max_diff_ratio"] = max_diff_ratio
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
    elif outcome.report:
        base.console.print(f"Optimize finished: {outcome.label}", markup=False)
    raise typer.Exit(outcome.exit_code)
