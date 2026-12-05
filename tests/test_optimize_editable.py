"""Editable set and candidate loading (spec §11)."""

from __future__ import annotations

from pathlib import Path

import pytest

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.editable import (
    EditPathError,
    apply_edits,
    candidate_sha,
    changed_paths,
    check_edit_path,
    load_candidate,
    load_editable_set,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"


def test_editable_set_is_skill_md_plus_reference_text_files() -> None:
    editable = load_editable_set(UPSTREAM)
    assert set(editable.files) == {
        "SKILL.md",
        "reference/anomaly_rules.md",
        "reference/books_sync.md",
        "reference/gotchas.md",
        "reference/run_sheet_format.md",
        "reference/timesheet_intake.md",
    }
    assert editable.total_lines == 671


def test_editable_set_skips_symlinks_dotfiles_binary_and_other_suffixes(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    ref = pack / "reference"
    ref.mkdir(parents=True)
    (pack / "SKILL.md").write_text("# s\n", encoding="utf-8")
    (ref / "ok.md").write_text("ok", encoding="utf-8")
    (ref / ".hidden.md").write_text("h", encoding="utf-8")
    (ref / "bin.dat").write_bytes(b"\x00\x01")
    real = ref / "real.md"
    real.write_text("r", encoding="utf-8")
    (ref / "link.md").symlink_to(real)
    editable = load_editable_set(pack)
    assert "reference/ok.md" in editable.files
    assert "reference/.hidden.md" in editable.not_editable
    assert "reference/bin.dat" in editable.not_editable
    assert "reference/link.md" in editable.not_editable


@pytest.mark.parametrize("rel", ["/etc/passwd", "~/x.md"])
def test_check_edit_path_rejects_absolute(rel: str) -> None:
    editable = load_editable_set(UPSTREAM)
    with pytest.raises(EditPathError) as exc:
        check_edit_path(rel, editable, pack=UPSTREAM)
    assert exc.value.code == "absolute"


@pytest.mark.parametrize(
    "rel",
    [
        "reference/../evals/cases.yaml",
        "./SKILL.md",
    ],
)
def test_check_edit_path_rejects_parent_ref(rel: str) -> None:
    editable = load_editable_set(UPSTREAM)
    with pytest.raises(EditPathError) as exc:
        check_edit_path(rel, editable, pack=UPSTREAM)
    assert exc.value.code == "parent_ref"


@pytest.mark.parametrize(
    "rel",
    ["evals/cases.yaml", "versions/fixed/SKILL.md", "scripts/run.sh"],
)
def test_check_edit_path_rejects_evals_versions_scripts(rel: str) -> None:
    editable = load_editable_set(UPSTREAM)
    with pytest.raises(EditPathError) as exc:
        check_edit_path(rel, editable, pack=UPSTREAM)
    assert exc.value.code == "excluded_dir"


def test_check_edit_path_rejects_symlink(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    ref = pack / "reference"
    ref.mkdir(parents=True)
    (pack / "SKILL.md").write_text("x", encoding="utf-8")
    target = ref / "t.md"
    target.write_text("t", encoding="utf-8")
    link = ref / "evil.md"
    link.symlink_to(target)
    editable = load_editable_set(pack)
    with pytest.raises(EditPathError) as exc:
        check_edit_path("reference/evil.md", editable, pack=pack)
    assert exc.value.code == "symlink"


def test_check_edit_path_rejects_new_file() -> None:
    editable = load_editable_set(UPSTREAM)
    with pytest.raises(EditPathError) as exc:
        check_edit_path("reference/new.md", editable, pack=UPSTREAM)
    assert exc.value.code == "not_in_editable_set"


def test_apply_edits_keeps_unedited_files_from_base() -> None:
    editable = load_editable_set(UPSTREAM)
    out = apply_edits(editable.files, {"SKILL.md": "changed\n"}, editable, pack=UPSTREAM)
    assert out["SKILL.md"] == "changed\n"
    assert out["reference/gotchas.md"] == editable.files["reference/gotchas.md"]


def test_candidate_file_is_skill_md(tmp_path: Path) -> None:
    editable = load_editable_set(UPSTREAM)
    cand = tmp_path / "only.md"
    cand.write_text("one file\n", encoding="utf-8")
    out = load_candidate(cand, editable, pack=UPSTREAM)
    assert out["SKILL.md"] == "one file\n"


def test_candidate_dir_maps_to_editable_paths() -> None:
    editable = load_editable_set(EXPANDED)
    out = load_candidate(HUMAN, editable, pack=EXPANDED)
    assert changed_paths(editable.files, out) == (
        "SKILL.md",
        "reference/anomaly_rules.md",
    )


def test_candidate_dir_with_non_editable_file_refused_exit_2(tmp_path: Path) -> None:
    editable = load_editable_set(UPSTREAM)
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "SKILL.md").write_text("x", encoding="utf-8")
    (bad / "evals").mkdir()
    (bad / "evals" / "cases.yaml").write_text("{}", encoding="utf-8")
    with pytest.raises(SkillGateError) as exc:
        load_candidate(bad, editable, pack=UPSTREAM)
    assert exc.value.exit_code == 2


def test_candidate_sha_stable_and_order_independent() -> None:
    editable = load_editable_set(UPSTREAM)
    a = dict(editable.files)
    b = {k: a[k] for k in reversed(list(a))}
    assert candidate_sha(a) == candidate_sha(b)
