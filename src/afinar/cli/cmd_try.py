"""CLI: afinar try — draft eval cases from SKILL.md, preview them, optionally pin."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import typer

import afinar.cli.base as base
from afinar.baseline import format_baseline_table, run_baseline_comparison
from afinar.cli.gate_output import _exit_with_error
from afinar.errors import AfinarError
from afinar.paths import is_skill_pack, project_root, resolve_user_path  # noqa: F401

PREVIEW_LABEL = "PREVIEW: drafted cases, not a gate result (not counted for filing-ready)."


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


def _preview_checks(drafts: list[dict]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for draft in drafts:
        row: dict[str, object] = {
            "id": draft["id"],
            "prompt": draft["prompt"],
            "should_trigger": draft["should_trigger"],
            "files": [],
        }
        if not draft["should_trigger"] and draft.get("contains"):
            row["contains"] = list(draft["contains"])
        rows.append(row)
    return rows


def _parse_expect(values: list[str] | None, drafts: list[dict]) -> dict[str, str]:
    trigger_ids = {d["id"] for d in drafts if d.get("should_trigger")}
    out: dict[str, str] = {}
    for value in values or []:
        if "=" not in value:
            raise AfinarError(
                f"Bad --expect {value!r}: use ID=TEXT.",
                hint="Use --expect try-trigger=TEXT or --expect try-edge=TEXT.",
                exit_code=2,
            )
        case_id, text = value.split("=", 1)
        case_id = case_id.strip()
        text = text.strip()
        if not case_id or not text:
            raise AfinarError(
                f"Bad --expect {value!r}: use ID=TEXT.",
                hint="Use --expect try-trigger=TEXT or --expect try-edge=TEXT.",
                exit_code=2,
            )
        if case_id not in trigger_ids:
            if any(d["id"] == case_id for d in drafts):
                raise AfinarError(
                    f"--expect is only for trigger drafts; {case_id} should not trigger.",
                    hint="Use --expect try-trigger=TEXT or --expect try-edge=TEXT.",
                    exit_code=2,
                )
            raise AfinarError(
                f"Unknown --expect id {case_id!r}.",
                hint="Use --expect try-trigger=TEXT or --expect try-edge=TEXT.",
                exit_code=2,
            )
        out[case_id] = text
    return out


def _pin_rows(drafts: list[dict], expect: Mapping[str, str]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for draft in drafts:
        if draft.get("should_trigger"):
            row: dict[str, object] = {
                "id": draft["id"],
                "prompt": draft["prompt"],
                "should_trigger": True,
                "files": [],
            }
            if draft["id"] in expect:
                row["output_path"] = draft["output_path"]
                row["contains"] = expect[draft["id"]]
            rows.append(row)
        else:
            rows.append(
                {
                    "id": draft["id"],
                    "prompt": draft["prompt"],
                    "should_trigger": False,
                    "files": [],
                    "output_path": draft["output_path"],
                    "contains": draft["contains"],
                }
            )
    return rows


def _pin_drafts(skill_path: Path, rows: list[dict[str, object]]) -> int:
    from afinar.case_pack import pin_checks

    try:
        pin_checks(skill_path, [dict(r) for r in rows])
    except ValueError as exc:
        raise AfinarError(
            str(exc),
            hint="Pass --expect ID=TEXT for trigger drafts, or pin them trigger-only.",
            exit_code=2,
        ) from exc
    return len(rows)


def _decide_pin(pin: bool | None, *, machine: bool) -> bool | None:
    if pin is not None:
        return pin
    if machine or not base._stdin_is_tty():
        return None
    return typer.confirm("Pin these drafts to evals/cases.yaml?", default=False)


def _emit_try_json(
    *,
    drafts: list[dict],
    comparison: object | None,
    pinned: list[str],
    exit_code: int,
) -> None:
    comp_dict: object | None = None
    if comparison is not None and hasattr(comparison, "to_dict"):
        comp_dict = comparison.to_dict()
    payload: dict[str, object] = {
        "preview": True,
        "gate": None,
        "counts_for_filing": False,
        "drafts": drafts,
        "comparison": comp_dict,
        "pinned": pinned,
        "exit_code": exit_code,
    }
    base._emit_json(payload)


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
        help="Same as --pin (kept for older scripts).",
    ),
    pin: bool | None = typer.Option(
        None,
        "--pin/--no-pin",
        help=(
            "After the preview, save the drafts as pinned checks (CI: --pin). "
            "Default: ask on a TTY, skip otherwise."
        ),
    ),
    expect: list[str] | None = typer.Option(
        None,
        "--expect",
        help=(
            "Expected output text for a trigger draft, as ID=TEXT (repeatable). Used when pinning."
        ),
    ),
    no_run: bool = typer.Option(False, "--no-run", help="Only draft; skip the preview run."),
) -> None:
    """Draft three eval cases, run a with/without preview (not a gate), then offer to pin them."""
    base._bind_key_env(key_env)
    root = project_root()
    skill_path = resolve_user_path(skill_dir, root)
    machine = json_out
    if not (skill_path / "SKILL.md").is_file():
        _exit_with_error(
            AfinarError(
                f"No SKILL.md in {skill_path}",
                hint="Point at a skill directory that contains SKILL.md.",
                exit_code=2,
            ),
            machine=machine,
        )
    if write_cases and pin is False:
        _exit_with_error(
            AfinarError("--write-cases conflicts with --no-pin.", exit_code=2),
            machine=machine,
        )
    pin_requested = True if write_cases else pin

    drafts = _draft_cases_from_skill(skill_path)
    try:
        expect_map = _parse_expect(expect, drafts)
    except AfinarError as exc:
        _exit_with_error(exc, machine=machine)

    comp = None
    if no_run:
        if not machine:
            base.console.print("Draft cases (dry run, nothing ran):", markup=False)
            for row in drafts:
                base.console.print(f"  {row['id']}: {row['prompt'][:80]}…", markup=False)
    else:
        try:
            comp = run_baseline_comparison(
                skill_path,
                harness=harness,
                sandbox=sandbox,
                model=model,
                timeout=timeout,
                no_judge=no_judge,
                source="cli",
                checks=_preview_checks(drafts),
            )
        except AfinarError as exc:
            _exit_with_error(exc, machine=machine)
        if comp.exit_code == 2:
            if machine:
                _emit_try_json(
                    drafts=drafts,
                    comparison=comp,
                    pinned=[],
                    exit_code=2,
                )
            else:
                base.console.print(PREVIEW_LABEL, markup=False)
                if comp.message:
                    base.console.print(comp.message, markup=False)
            raise typer.Exit(2)
        if not machine:
            base.console.print(PREVIEW_LABEL, markup=False)
            table = format_baseline_table(replace(comp, message=None))
            if table:
                base.console.print(table, markup=False)
            if comp.exit_code == 1 and comp.message:
                base.console.print(f"Preview note: {comp.message}", markup=False)

    pinned_ids: list[str] = []
    decision = _decide_pin(pin_requested, machine=machine)
    if decision is True:
        final_expect = dict(expect_map)
        if pin_requested is None:
            for draft in drafts:
                if draft.get("should_trigger") and draft["id"] not in final_expect:
                    answer = typer.prompt(
                        f"Expected text in output/reply.txt for {draft['id']} "
                        "(blank = trigger-only)",
                        default="",
                        show_default=False,
                    )
                    text = answer.strip()
                    if text:
                        final_expect[draft["id"]] = text
        try:
            count = _pin_drafts(skill_path, _pin_rows(drafts, final_expect))
        except AfinarError as exc:
            _exit_with_error(exc, machine=machine)
        pinned_ids = [d["id"] for d in drafts]
        if not machine:
            base.console.print(
                f"Pinned {count} check(s) in evals/cases.yaml. Run: afinar check {skill_path}",
                markup=False,
            )
    elif decision is None and not machine:
        base.console.print(
            "Not pinned. Re-run with --pin [--expect try-trigger=TEXT] "
            "to save these as pinned checks.",
            markup=False,
        )

    if machine:
        _emit_try_json(
            drafts=drafts,
            comparison=comp,
            pinned=pinned_ids,
            exit_code=0,
        )
    raise typer.Exit(0)
