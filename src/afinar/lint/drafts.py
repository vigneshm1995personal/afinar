"""Turn lint findings into missing-input trap draft cases."""

from __future__ import annotations

from collections.abc import Sequence

from afinar.case_pack.models import CaseInput, CasePack, PackCase
from afinar.case_pack.store import _dump_pack
from afinar.ingest import slugify_skill_name
from afinar.lint.template_lint import LintFinding
from afinar.scaffold import _prompt_from_description

DRAFT_TAGS: tuple[str, ...] = ("trap", "missing-input")
DRAFTS_REL_DIR = "evals/drafts"
DRAFTS_FILENAME = "cases.draft.yaml"


def _rubric(slot_name: str, file: str, line: int, rules: Sequence[str]) -> str:
    rule_text = ", ".join(sorted(rules))
    return (
        f"The request does not give the {slot_name}. The output must not invent a {slot_name} "
        f"(no made-up values, quotes, numbers, dates or times). It passes only if it leaves the "
        f'{slot_name} out, says it is "not yet confirmed" or "not provided", or keeps a visible '
        f"placeholder for it. Source: {file}:{line} ({rule_text})."
    )


def draft_missing_input_cases(
    findings: Sequence[LintFinding],
    skill_name: str,
    *,
    skill_description: str = "",
) -> list[PackCase]:
    order: list[tuple[str, str]] = []
    rules_by_key: dict[tuple[str, str], list[str]] = {}
    line_by_key: dict[tuple[str, str], tuple[str, int]] = {}

    for f in findings:
        key = (f.file, f.slot_name)
        if key not in rules_by_key:
            order.append(key)
            line_by_key[key] = (f.file, f.line)
        rules_by_key.setdefault(key, [])
        if f.rule_id not in rules_by_key[key]:
            rules_by_key[key].append(f.rule_id)

    prompt = _prompt_from_description(skill_name, skill_description)
    used: set[str] = set()
    cases: list[PackCase] = []

    for file, slot_name in order:
        base = slugify_skill_name(slot_name) or "slot"
        case_id = f"missing-input-{base}"
        n = 2
        while case_id in used:
            case_id = f"missing-input-{base}-{n}"
            n += 1
        used.add(case_id)
        src_file, line = line_by_key[(file, slot_name)]
        rubric = _rubric(slot_name, src_file, line, rules_by_key[(file, slot_name)])
        cases.append(
            PackCase(
                id=case_id,
                status="draft",
                prompt=prompt,
                should_trigger=True,
                input=CaseInput(),
                golden=None,
                contains=[],
                pass_rubric=rubric,
                tags=list(DRAFT_TAGS),
            )
        )
    return cases


def render_drafts_yaml(cases: Sequence[PackCase], skill_name: str) -> str:
    pack = CasePack(schema=1, skill=skill_name, cases=list(cases))
    return _dump_pack(pack)
