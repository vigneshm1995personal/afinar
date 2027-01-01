"""Verify canonical standards pointers, PR template, and repo skills."""

from __future__ import annotations

from pathlib import Path

import pytest

from afinar.ingest import ingest_skill
from afinar.lint.template_lint import lint_skill

ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = ROOT / ".cursor" / "skills"

REQUIRED_SKILLS = frozenset(
    {
        "plan-mode",
        "clean-coder",
        "test-driven-vibe",
        "frontend-design",
        "error-driven-debugger",
        "pre-pr-checklist",
        "new-web-page",
        "code-review-rubric",
    }
)


def test_canonical_standards_and_tool_pointers() -> None:
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "# AGENTS.md — Afinar AI (OSS)" in agents
    for heading in (
        "## Architecture & module boundaries",
        "## Naming conventions",
        "## File & function size limits",
        "## Typing & lint hygiene",
        "## Error handling",
        "## Testing & TDD expectations",
        "## Dependency policy",
        "## Security & sandbox guard",
        "## Commits, PRs, docs & CHANGELOG",
        "## Release follow-through (Phases 1–2)",
        "## Web & page conventions",
    ):
        assert heading in agents, heading

    for phrase in ("scripts/bump_release.py", "release/next", "demo"):
        assert phrase in agents, phrase

    pr_hygiene = (ROOT / ".github/workflows/pr-hygiene.yml").read_text(encoding="utf-8")
    assert "release/next" in pr_hygiene
    assert "github-actions[bot]" in pr_hygiene

    for rel in (
        "CLAUDE.md",
        "GEMINI.md",
        "CONTRIBUTING.md",
        ".cursor/rules/afinar-standards.mdc",
        ".github/PULL_REQUEST_TEMPLATE.md",
    ):
        path = ROOT / rel
        assert path.is_file(), rel
        text = path.read_text(encoding="utf-8")
        assert "AGENTS.md" in text, f"{rel} should point to AGENTS.md"


def test_repo_skills_pass_afinar_ingest_and_lint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AFINAR_ROOT", str(ROOT))
    found = {p.name for p in SKILLS_DIR.iterdir() if p.is_dir()}
    assert found >= REQUIRED_SKILLS

    for skill_dir in sorted(p for p in SKILLS_DIR.iterdir() if p.is_dir()):
        skill = ingest_skill(skill_dir, strict=True)
        assert skill.name == skill_dir.name
        assert skill.warning is None, f"{skill_dir.name}: {skill.warning}"
        findings = lint_skill(skill_dir)
        assert findings == [], f"{skill_dir.name} lint findings: {findings}"
