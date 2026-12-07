"""CLI: skillgate delta — compare skill versions with a no-skill baseline."""

from __future__ import annotations

from pathlib import Path

import typer

import skillgate_ai.cli.base as base
from skillgate_ai.baseline import format_baseline_table, run_baseline_comparison
from skillgate_ai.cli.gate_output import _exit_with_error
from skillgate_ai.errors import SkillGateError
from skillgate_ai.paths import is_skill_pack, project_root, resolve_user_path


def _finish_baseline(comp, *, machine: bool, summary: str) -> None:
    table = format_baseline_table(comp)
    if machine:
        base._emit_json(comp.to_dict())
    elif summary == "github":
        base.console.print(table, markup=False)
        import os
        from pathlib import Path as P

        gh = os.environ.get("GITHUB_STEP_SUMMARY")
        if gh:
            path = P(gh)
            prev = path.read_text(encoding="utf-8") if path.exists() else ""
            path.write_text(prev + table + "\n", encoding="utf-8")
        else:
            base.console.print(table, markup=False)
    else:
        base.console.print(table, markup=False)
    if comp.message:
        base.console.print(comp.message, markup=False)
    raise typer.Exit(comp.exit_code)


def delta_cmd(
    baseline_skill: Path = typer.Argument(..., help="Older or baseline skill folder (SKILL.md)"),
    pack: Path = typer.Argument(..., help="Skill pack with evals/ (cases.yaml)"),
    skill: Path | None = typer.Option(
        None,
        "--skill",
        help="New skill folder (SKILL.md). Defaults to the pack folder.",
    ),
    harness: str | None = typer.Option(None, "--harness", help=base._HARNESS_HELP),
    sandbox: str = typer.Option("local", "--sandbox", help=base._SANDBOX_HELP),
    summary: str = typer.Option("cli", "--summary", help="cli | github | json"),
    json_out: bool = typer.Option(False, "--json", help="Machine JSON"),
    model: str | None = typer.Option(None, "--model", help="Requested model id"),
    timeout: int | None = typer.Option(None, "--timeout", help="Per-task timeout seconds"),
    no_judge: bool = typer.Option(False, "--no-judge", help="Skip the decision model"),
    key_env: list[str] | None = typer.Option(None, "--key-env", help=base._KEY_ENV_HELP),
) -> None:
    """Run no skill, baseline skill, and current skill; exit 1 on regression or 0% activation."""
    base._bind_key_env(key_env)
    root = project_root()
    pack = resolve_user_path(pack, root)
    baseline = resolve_user_path(baseline_skill, root)
    skill_ver = resolve_user_path(skill, root) if skill is not None else pack
    machine = json_out or summary == "json"
    if not is_skill_pack(pack):
        _exit_with_error(
            SkillGateError(
                f"Not a skill pack: {pack}",
                hint="Pass the folder that holds evals/ and SKILL.md.",
                exit_code=2,
            ),
            machine=machine,
        )
    if not (baseline / "SKILL.md").is_file():
        _exit_with_error(
            SkillGateError(
                f"No SKILL.md in {baseline}",
                hint="Pass a skill folder or versions/broken with a SKILL.md.",
                exit_code=2,
            ),
            machine=machine,
        )
    comp = run_baseline_comparison(
        pack,
        baseline_skill=baseline,
        skill_version=skill_ver,
        harness=harness,
        sandbox=sandbox,
        model=model,
        timeout=timeout,
        no_judge=no_judge,
        source="cli",
        skill_label="skill (new)",
        baseline_label="skill (baseline)",
    )
    _finish_baseline(comp, machine=machine, summary=summary)
