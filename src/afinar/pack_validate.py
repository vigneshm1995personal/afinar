"""Shared strict validation for skill packs (SKILL.md + evals/cases.yaml)."""

from __future__ import annotations

from pathlib import Path

from afinar.errors import SkillGateError, SuiteError


def validate_skill_pack_cases(skill_path: str | Path) -> None:
    """Raise IngestError-compatible failures when evals/cases.yaml is present but invalid."""
    from afinar.case_pack import load_case_pack
    from afinar.ingest import IngestError
    from afinar.pack_io import is_pack_file
    from afinar.paths import skill_pack_root

    root = skill_pack_root(skill_path)
    if not is_pack_file(root, "evals/cases.yaml") and not is_pack_file(root, "evals/cases.yml"):
        return
    try:
        load_case_pack(root)
    except SuiteError as exc:
        raise IngestError(exc.message, hint=exc.hint, exit_code=exc.exit_code) from exc
    except SkillGateError as exc:
        raise IngestError(exc.message, hint=exc.hint, exit_code=exc.exit_code) from exc
