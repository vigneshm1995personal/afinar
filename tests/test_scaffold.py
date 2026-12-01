from __future__ import annotations

from pathlib import Path

import pytest

from skillgate_ai.case_pack import load_case_pack
from skillgate_ai.errors import IngestError, SuiteError
from skillgate_ai.gate import run_check
from skillgate_ai.ingest import ingest_skill
from skillgate_ai.scaffold import create_pack, scaffold_trigger_cases
from skillgate_ai.skill_md import write_skill_md


def test_create_pack_name_matches_folder(tmp_path: Path) -> None:
    dest = create_pack(tmp_path, "my-notes")
    skill = ingest_skill(dest)
    assert skill.name == "my-notes"
    assert dest.name == "my-notes"


def test_create_pack_rejects_bad_name(tmp_path: Path) -> None:
    with pytest.raises(IngestError, match="invalid"):
        create_pack(tmp_path, "MyNotes")


def test_name_mismatch_on_write(tmp_path: Path) -> None:
    folder = tmp_path / "other"
    folder.mkdir()
    with pytest.raises(IngestError, match="must match"):
        write_skill_md(
            folder,
            name="my-skill",
            description=(
                "Produce notes and extracts for this skill. Use when the user asks for notes."
            ),
        )


def test_trigger_only_pack_needs_a_key(tmp_path: Path, project_root: Path) -> None:
    dest = create_pack(tmp_path, "doc-notes")
    scaffold_trigger_cases(dest)
    result = run_check(dest, source="test", root=tmp_path)
    assert result.exit_code == 2
    assert result.report is None
    assert result.error is not None
    assert "Checked agent CLIs" in (
        (result.error.get("hint") or "") + (result.error.get("message") or "")
    )


def test_scaffold_accepts_display_name_frontmatter(tmp_path: Path) -> None:
    dest = tmp_path / "idea-brainstorming"
    dest.mkdir()
    (dest / "SKILL.md").write_text(
        "---\nname: Idea brainstorming\n"
        "description: Brainstorm product ideas with the user when they ask.\n"
        "---\n\n# Go\n",
        encoding="utf-8",
    )
    pack = scaffold_trigger_cases(dest)
    assert pack.skill == "idea-brainstorming"
    assert (dest / "evals" / "cases.yaml").is_file()


def test_run_uses_inline_checks_when_skill_has_no_dataset(
    tmp_path: Path, project_root: Path
) -> None:
    dest = create_pack(tmp_path, "idea-notes")
    empty = run_check(dest, source="ui", root=tmp_path)
    assert empty.error
    blob = f"{empty.error.get('message') or ''} {empty.error.get('hint') or ''}"
    assert "evals/" not in blob
    result = run_check(
        dest,
        source="ui",
        root=tmp_path,
        checks=[
            {
                "id": "should-trigger-1",
                "prompt": "Brainstorm product ideas for a notes app.",
                "should_trigger": True,
            }
        ],
    )
    assert result.exit_code == 2
    assert result.report is None
    assert result.error is not None
    assert "Checked agent CLIs" in (
        (result.error.get("hint") or "") + (result.error.get("message") or "")
    )


def test_cases_yaml_missing_field_exits_2_and_names_it(tmp_path: Path) -> None:
    dest = create_pack(tmp_path, "notes-pack")
    cases = dest / "evals" / "cases.yaml"
    cases.write_text(
        "schema: 1\ncases:\n  - id: hello\n    status: pinned\n    prompt: Hi\n",
        encoding="utf-8",
    )
    with pytest.raises(SuiteError, match="skill") as caught:
        load_case_pack(dest)
    assert caught.value.exit_code == 2
    assert "Couldn't load these checks" in caught.value.message
    result = run_check(dest, source="cli", root=tmp_path)
    assert result.exit_code == 2
    assert result.error is not None
    blob = result.error.get("message") or ""
    assert "Couldn't load these checks" in blob
    assert "skill" in blob.lower()
    cases.write_text(
        "schema: 1\nskill: notes-pack\ncases:\n  - id: hello\n    status: pinned\n",
        encoding="utf-8",
    )
    with pytest.raises(SuiteError, match="prompt") as missing_prompt:
        load_case_pack(dest)
    assert missing_prompt.value.exit_code == 2
    assert "Couldn't load these checks" in missing_prompt.value.message
    cases.write_text(
        "skill: notes-pack\ncases:\n  - id: hello\n    status: pinned\n    prompt: Hi\n",
        encoding="utf-8",
    )
    with pytest.raises(SuiteError, match="schema") as missing_schema:
        load_case_pack(dest)
    assert missing_schema.value.exit_code == 2
    assert "Couldn't load these checks" in missing_schema.value.message
    assert "Field required" in missing_schema.value.message
    assert "hello" not in missing_schema.value.message
    assert "notes-pack" not in missing_schema.value.message
    assert "{" not in missing_schema.value.message


def test_invalid_cases_yaml_is_suite_error(tmp_path: Path) -> None:
    dest = create_pack(tmp_path, "bad-yaml")
    cases = dest / "evals" / "cases.yaml"
    cases.parent.mkdir(parents=True, exist_ok=True)
    cases.write_text("{[ definitely not yaml", encoding="utf-8")
    with pytest.raises(SuiteError, match="Couldn't load these checks") as caught:
        load_case_pack(dest)
    assert "valid YAML" in (caught.value.hint or "")
