"""CLI: skillgate try — draft eval cases from SKILL.md and run baseline."""

from __future__ import annotations

import re
from pathlib import Path

import typer

import skillgate_ai.cli.base as base
from skillgate_ai.baseline import format_baseline_table, run_baseline_comparison
from skillgate_ai.cli.gate_output import _exit_with_error
from skillgate_ai.errors import SkillGateError
from skillgate_ai.paths import is_skill_pack, project_root, resolve_user_path


def _draft_cases_from_skill(skill_path: Path) -> list[dict]:
    """Build three starter cases from SKILL.md headings and description."""
    skill_md = (skill_path / "SKILL.md").read_text(encoding="utf-8")
    name = skill_path.name
    title = name.replace("-", " ").title()
    bullets = re.findall(r"^[-*]\s+(.+)$", skill_md, re.MULTILINE)
    focus = bullets[0].strip() if bullets else f"Follow the {title} skill"
    cases = [
        {
            "id": "try-trigger",
            "prompt": f"Using the {title} skill: {focus}. Write output/reply.txt with your answer.",
            "should_trigger": True,
            "output_path": "output/reply.txt",
            "contains": [],
        },
        {
            "id": "try-edge",
            "prompt": (f"Edge case for {title}: handle missing context. Save output/reply.txt."),
            "should_trigger": True,
            "output_path": "output/reply.txt",
            "contains": [],
        },
        {
            "id": "try-no-trigger",
            "prompt": "Write a one-line Python hello-world script in output/hello.py.",
            "should_trigger": False,
            "output_path": "output/hello.py",
            "contains": ["print"],
        },
    ]
    return cases


def try_cmd(
    skill_dir: Path = typer.Argument(
        ...,
        help="Path to a skill folder (e.g. ~/.claude/skills/name or ~/.cursor/skills/name)",
    ),
    harness: str | None = typer.Option(None, "--harness", help=base._HARNESS_HELP),
    sandbox: str = typer.Option("local", "--sandbox", help=base._SANDBOX_HELP),
    json_out: bool = typer.Option(False, "--json", help="Machine JSON"),
    model: str | None = typer.Option(None, "--model", help="Requested model id"),
    timeout: int | None = typer.Option(None, "--timeout", help="Per-task timeout seconds"),
    no_judge: bool = typer.Option(False, "--no-judge", help="Skip the decision model"),
    key_env: list[str] | None = typer.Option(None, "--key-env", help=base._KEY_ENV_HELP),
    write_cases: bool = typer.Option(
        False,
        "--write-cases",
        help="Write drafted cases to evals/cases.yaml (creates evals/ if missing).",
    ),
) -> None:
    """Draft three eval cases from SKILL.md, then run with/without baseline comparison."""
    base._bind_key_env(key_env)
    root = project_root()
    skill_path = resolve_user_path(skill_dir, root)
    machine = json_out
    if not (skill_path / "SKILL.md").is_file():
        _exit_with_error(
            SkillGateError(
                f"No SKILL.md in {skill_path}",
                hint="Point at a skill directory that contains SKILL.md.",
                exit_code=2,
            ),
            machine=machine,
        )
    drafts = _draft_cases_from_skill(skill_path)
    if write_cases:
        evals = skill_path / "evals"
        evals.mkdir(parents=True, exist_ok=True)
        import yaml

        payload = {"schema": 1, "skill": skill_path.name, "cases": drafts}
        (evals / "cases.yaml").write_text(
            yaml.safe_dump(payload, sort_keys=False),
            encoding="utf-8",
        )
        base.console.print(f"Wrote evals/cases.yaml with {len(drafts)} cases under {skill_path}")
    if not is_skill_pack(skill_path):
        base.console.print(
            "Draft cases (dry run — add evals/cases.yaml or pass --write-cases to persist):"
        )
        for row in drafts:
            base.console.print(f"  {row['id']}: {row['prompt'][:80]}…")
        base.console.print(
            "Not a full skill pack yet; use --write-cases then re-run `skillgate try`."
        )
        raise typer.Exit(0)
    comp = run_baseline_comparison(
        skill_path,
        harness=harness,
        sandbox=sandbox,
        model=model,
        timeout=timeout,
        no_judge=no_judge,
        source="cli",
    )
    table = format_baseline_table(comp)
    if machine:
        base._emit_json(comp.to_dict())
    else:
        base.console.print(table, markup=False)
        if comp.message:
            base.console.print(comp.message, markup=False)
    raise typer.Exit(comp.exit_code)
