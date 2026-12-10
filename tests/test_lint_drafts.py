from __future__ import annotations

from pathlib import Path

import yaml

from afinar.case_pack import CasePack, load_case_pack
from afinar.lint.drafts import draft_missing_input_cases, render_drafts_yaml
from afinar.lint.template_lint import LintFinding


def test_draft_missing_input_case_per_slot() -> None:
    findings = [
        LintFinding("TL01", "SKILL.md", 3, "Add chapters [e.g. 0:00]", "chapter"),
        LintFinding("TL03", "SKILL.md", 4, "Add chapters for video.", "chapter"),
        LintFinding("TL01", "templates/a.md", 2, "Chapters slot", "chapter"),
    ]
    cases = draft_missing_input_cases(findings, "demo", skill_description="Write demos.")
    assert [c.id for c in cases] == ["missing-input-chapter", "missing-input-chapter-2"]
    for c in cases:
        assert c.status == "draft"
        assert c.tags == ["trap", "missing-input"]
        assert c.should_trigger is True
        assert c.input.files == []
        assert c.golden is None
    assert "TL01, TL03" in cases[0].pass_rubric
    assert "not yet confirmed" in cases[0].pass_rubric
    assert "must not invent a chapter" in cases[0].pass_rubric


def test_draft_prompt_is_normal_request() -> None:
    cases = draft_missing_input_cases(
        [LintFinding("TL03", "SKILL.md", 1, "add chapters", "chapter")],
        "demo",
        skill_description="Write X.",
    )
    assert cases[0].prompt == "Please run demo: Write X."


def test_draft_slug_fallback() -> None:
    cases = draft_missing_input_cases(
        [LintFinding("TL01", "SKILL.md", 1, "x", "  !!  ")],
        "demo",
    )
    assert cases[0].id == "missing-input-slot"


def test_drafts_yaml_validates_with_case_pack_model() -> None:
    cases = draft_missing_input_cases(
        [LintFinding("TL01", "SKILL.md", 1, "line", "quote")],
        "demo",
        skill_description="d",
    )
    text = render_drafts_yaml(cases, "demo")
    loaded = CasePack.model_validate(yaml.safe_load(text))
    assert loaded.schema_version == 1
    assert loaded.cases[0].id == cases[0].id
    assert loaded.cases[0].tags == ["trap", "missing-input"]


def test_drafts_yaml_loads_with_load_case_pack(tmp_path: Path) -> None:
    root = tmp_path / "skills" / "demo"
    (root / "evals").mkdir(parents=True)
    (root / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo skill.\n---\n",
        encoding="utf-8",
    )
    cases = draft_missing_input_cases(
        [LintFinding("TL04", "templates/x.md", 2, "Root cause: bad", "root cause")],
        "demo",
        skill_description="Demo skill.",
    )
    text = render_drafts_yaml(cases, "demo")
    (root / "evals" / "cases.yaml").write_text(text, encoding="utf-8")
    pack = load_case_pack(root)
    assert pack is not None
    assert [c.id for c in pack.cases] == [c.id for c in cases]
    assert all(c.tags == ["trap", "missing-input"] for c in pack.cases)
