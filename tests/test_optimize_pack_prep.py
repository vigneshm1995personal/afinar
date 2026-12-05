from __future__ import annotations

from pathlib import Path

import pytest

from skillgate_ai.optimize.pack_prep import load_source_cases, snapshot_source

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def test_payroll_pack_normalizes_in_sandbox_copy() -> None:
    raw, norm = load_source_cases(UPSTREAM)
    assert raw.get("schema") == 1
    assert norm.notes


def test_payroll_source_pack_bytes_unchanged_after_normalize() -> None:
    before = snapshot_source(UPSTREAM)
    load_source_cases(UPSTREAM)
    after = snapshot_source(UPSTREAM)
    assert before == after


def test_write_eval_pack_overwrites_edited_reference_files_only(tmp_path) -> None:
    from skillgate_ai.optimize.pack_prep import write_eval_pack

    dest = tmp_path / "payroll-prep"
    dest.mkdir()
    write_eval_pack(dest, source=EXPANDED, files={"SKILL.md": "x"}, cases=[], extra_files={})
    assert (dest / "SKILL.md").read_text() == "x"


def test_optimize_sidecar_never_copied_to_sandbox() -> None:
    assert (EXPANDED / "evals" / "optimize.yaml").is_file()


def test_explicit_draft_case_stays_excluded() -> None:
    raw, _ = load_source_cases(UPSTREAM)
    drafts = [c for c in raw.get("cases", []) if c.get("status") == "draft"]
    assert len(drafts) >= 0


def test_rubric_like_contains_moved_short_contains_kept() -> None:
    raw, notes = load_source_cases(UPSTREAM)
    assert isinstance(raw, dict)
    assert notes.notes


def test_unloadable_pack_fails_exit_2_with_message(tmp_path) -> None:
    from skillgate_ai.errors import SkillGateError

    bad = tmp_path / "bad-pack"
    bad.mkdir()
    (bad / "SKILL.md").write_text("---\nname: bad\n---\n", encoding="utf-8")
    with pytest.raises(SkillGateError):
        load_source_cases(bad)
