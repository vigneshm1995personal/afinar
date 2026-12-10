"""CLI: afinar lint — template slot linter (TL01–TL04)."""

from __future__ import annotations

from pathlib import Path

import typer

import afinar.cli.base as base
from afinar.errors import AfinarError
from afinar.ingest import ingest_skill, slugify_skill_name
from afinar.lint.drafts import (
    DRAFTS_FILENAME,
    DRAFTS_REL_DIR,
    draft_missing_input_cases,
    render_drafts_yaml,
)
from afinar.lint.template_lint import RULE_IDS, lint_skill


def _skill_meta(root: Path) -> tuple[str, str]:
    try:
        loaded = ingest_skill(root, strict=False)
        return loaded.name, loaded.description or ""
    except (AfinarError, OSError, ValueError):
        return slugify_skill_name(root.name) or root.name, ""


def lint_cmd(
    pack: Path = typer.Argument(..., help="Skill folder (with SKILL.md) or pack to lint."),
    json_out: bool = typer.Option(False, "--json", help="Machine JSON"),
    draft_cases: bool = typer.Option(
        False,
        "--draft-cases",
        help="Write missing-input trap drafts to evals/drafts/cases.draft.yaml (never cases.yaml).",
    ),
    out: Path | None = typer.Option(
        None, "--out", help="Folder for cases.draft.yaml (default: <pack>/evals/drafts)."
    ),
    rule: str | None = typer.Option(None, "--rule", help="Comma list of rule ids, e.g. TL01,TL03."),
) -> None:
    """Find template slots that invite made-up facts (TL01-TL04). Exit 1 when found."""
    try:
        root = base._resolve_pack_arg(pack)
    except AfinarError as exc:
        base.console.print(exc.render(), markup=False)
        raise typer.Exit(exc.exit_code) from None

    raw_rules = base._parse_targets(rule, default="")
    selected = [r.strip().upper() for r in raw_rules if r.strip()]
    rules_set: list[str] | None = None
    if selected:
        for rid in selected:
            if rid not in RULE_IDS:
                base.console.print(
                    f"Unknown rule: {rid}. Use TL01, TL02, TL03, TL04.", markup=False
                )
                raise typer.Exit(2)
        rules_set = selected

    try:
        findings = lint_skill(root, rules=rules_set)
    except (OSError, FileNotFoundError):
        base.console.print("Couldn't read that skill folder.", markup=False)
        raise typer.Exit(2) from None

    if json_out:
        base._emit_json([f.to_dict() for f in findings])
    else:
        for f in findings:
            base.console.print(
                f"{f.file}:{f.line}  {f.rule_id}  {f.slot_name}  {f.excerpt}",
                markup=False,
            )
        if findings:
            base.console.print(f"{len(findings)} finding(s).", markup=False)
        else:
            base.console.print("No template slots found.", markup=False)

    if draft_cases:
        name, description = _skill_meta(root)
        cases = draft_missing_input_cases(findings, name, skill_description=description)
        dest_dir = out.expanduser().resolve() if out else (root / DRAFTS_REL_DIR)
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / DRAFTS_FILENAME
            dest.write_text(render_drafts_yaml(cases, name), encoding="utf-8")
        except OSError:
            base.console.print("Couldn't write drafts.", markup=False)
            raise typer.Exit(2) from None
        msg = f"Wrote {len(cases)} draft case(s) to {dest}"
        if json_out:
            typer.echo(msg, err=True)
        else:
            base.console.print(msg, markup=False)

    raise typer.Exit(1 if findings else 0)
