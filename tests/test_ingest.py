from __future__ import annotations

from pathlib import Path

import pytest

from afinar.errors import IngestError
from afinar.ingest import discover_skills, ingest_skill


def test_good_pdf_skill(project_root: Path) -> None:
    skill = ingest_skill(project_root / "skills" / "pdf")
    assert skill.name == "pdf"
    assert "pdf" in skill.description.lower()


def test_name_mismatch_warns_and_uses_folder_id(tmp_path: Path) -> None:
    folder = tmp_path / "other"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: my-skill\ndescription: Does a thing when you ask.\n---\n\n# Hi\n",
        encoding="utf-8",
    )
    skill = ingest_skill(folder)
    assert skill.name == "other"
    assert skill.display_name == "my-skill"
    assert skill.warning and "differs from the folder name" in skill.warning


def test_name_mismatch_with_normalized_name_keeps_both_warnings(tmp_path: Path) -> None:
    folder = tmp_path / "other"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: My Skill\ndescription: Does a thing when you ask.\n---\n\n# Hi\n",
        encoding="utf-8",
    )
    skill = ingest_skill(folder)
    assert skill.name == "other"
    assert "normalized" in (skill.warning or "").lower()
    assert "differs from the folder name" in (skill.warning or "")


def test_strict_and_lenient_ingest_agree_on_mismatched_name(tmp_path: Path) -> None:
    folder = tmp_path / "other"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: my-skill\ndescription: Does a thing when you ask.\n---\n\n# Hi\n",
        encoding="utf-8",
    )
    assert ingest_skill(folder).name == ingest_skill(folder, strict=False).name == "other"


def test_long_upstream_folder_with_short_name(tmp_path: Path) -> None:
    folder = tmp_path / "addyosmani-agent-skills-documentation-and-adrs"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: documentation-and-adrs\ndescription: Documentation and ADRs skill.\n---\n",
        encoding="utf-8",
    )
    skill = ingest_skill(folder)
    assert skill.name == folder.name
    assert skill.display_name == "documentation-and-adrs"
    assert skill.warning and "differs from the folder name" in skill.warning


def test_generic_pack_mount_allows_skill_name(tmp_path: Path) -> None:
    """Docker/Compose bind-mount the skill at /pack; name stays the SKILL.md name."""
    folder = tmp_path / "pack"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: pdf\ndescription: Process PDF files for extract/merge/rotate.\n---\n",
        encoding="utf-8",
    )
    skill = ingest_skill(folder)
    assert skill.name == "pdf"
    assert skill.path == folder.resolve()


def test_missing_frontmatter(tmp_path: Path) -> None:
    folder = tmp_path / "nope"
    folder.mkdir()
    (folder / "SKILL.md").write_text("# just markdown\n", encoding="utf-8")
    with pytest.raises(IngestError, match="frontmatter"):
        ingest_skill(folder)


def test_bad_name_hyphens(tmp_path: Path) -> None:
    folder = tmp_path / "pdf-x"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: pdf--x\ndescription: Bad name on purpose for ingest.\n---\n",
        encoding="utf-8",
    )
    skill = ingest_skill(folder)
    assert skill.name == "pdf-x"
    assert skill.warning and "normalized" in skill.warning.lower()


def test_discover_missing_dir_raises(tmp_path: Path) -> None:
    with pytest.raises(IngestError, match="No SKILL.md folders in skills/"):
        discover_skills(tmp_path / "skills")


def test_discover_empty_dir_raises(tmp_path: Path) -> None:
    (tmp_path / "skills").mkdir(exist_ok=True)
    with pytest.raises(IngestError, match="No SKILL.md folders"):
        discover_skills(tmp_path / "skills")


def test_lenient_keeps_display_name(tmp_path: Path) -> None:
    folder = tmp_path / "idea-brainstorming"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: Idea brainstorming\n"
        "description: Brainstorm product ideas with the user.\n"
        "---\n\n# Go\n",
        encoding="utf-8",
    )
    loaded = ingest_skill(folder)
    assert loaded.name == "idea-brainstorming"
    assert loaded.display_name == "Idea brainstorming"
    assert loaded.warning and "normalized" in loaded.warning.lower()
    loaded = ingest_skill(folder, strict=False)
    assert loaded.name == "idea-brainstorming"
    assert loaded.display_name == "Idea brainstorming"
    assert "Brainstorm" in loaded.description


def test_lenient_broken_skill_has_warning(tmp_path: Path) -> None:
    folder = tmp_path / "broken-skill"
    folder.mkdir()
    (folder / "SKILL.md").write_text("# no frontmatter\n", encoding="utf-8")
    loaded = ingest_skill(folder, strict=False)
    assert loaded.name == "broken-skill"
    assert loaded.warning
    assert "header" in loaded.warning.lower() or "couldn" in loaded.warning.lower()


def test_lenient_undecodable_skill_md_has_warning(tmp_path: Path) -> None:
    folder = tmp_path / "binary-notes"
    folder.mkdir()
    (folder / "SKILL.md").write_bytes(b"\xff\xfe not utf-8 \x80\x81")
    loaded = ingest_skill(folder, strict=False)
    assert loaded.name == "binary-notes"
    assert loaded.warning
    assert "couldn" in loaded.warning.lower()


def test_lenient_space_folder_uses_slug(tmp_path: Path) -> None:
    folder = tmp_path / "Idea brainstorming"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: Idea brainstorming\n"
        "description: Brainstorm product ideas with the user.\n"
        "---\n\n# Go\n",
        encoding="utf-8",
    )
    loaded = ingest_skill(folder, strict=False)
    assert loaded.name == "idea-brainstorming"
    assert loaded.display_name == "Idea brainstorming"


def test_ingest_strict_nested_metadata(tmp_path: Path) -> None:
    folder = tmp_path / "gws"
    folder.mkdir()
    (folder / "evals").mkdir()
    (folder / "SKILL.md").write_text(
        "---\n"
        "name: gws\n"
        "description: Google workspace skill.\n"
        "metadata:\n"
        "  openclaw:\n"
        "    nested: true\n"
        "---\n",
        encoding="utf-8",
    )
    skill = ingest_skill(folder)
    assert skill.metadata["openclaw"] == {"nested": True}


def test_ingest_strict_slugifies_display_name(tmp_path: Path) -> None:
    folder = tmp_path / "zendesk-automation"
    folder.mkdir()
    (folder / "evals").mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: Zendesk Automation\ndescription: Zendesk support automation skill.\n---\n",
        encoding="utf-8",
    )
    skill = ingest_skill(folder)
    assert skill.name == "zendesk-automation"
    assert skill.display_name == "Zendesk Automation"
    assert skill.warning and "normalized" in skill.warning.lower()


def test_ingest_strict_slugify_empty_raises(tmp_path: Path) -> None:
    folder = tmp_path / "empty"
    folder.mkdir()
    (folder / "evals").mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: '!!!'\ndescription: No slug possible.\n---\n",
        encoding="utf-8",
    )
    with pytest.raises(IngestError, match="invalid"):
        ingest_skill(folder)


def test_ingest_warns_when_pandoc_missing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("shutil.which", lambda _name: None)
    pack = tmp_path / "doc"
    pack.mkdir()
    (pack / "SKILL.md").write_text(
        "---\nname: doc\ndescription: Convert docs with pandoc.\n---\n\n# doc\n",
        encoding="utf-8",
    )
    skill = ingest_skill(pack, strict=False)
    assert skill.warning and "pandoc" in skill.warning.lower()
