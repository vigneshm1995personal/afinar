"""Diff gate tests (spec §11)."""

from __future__ import annotations

from pathlib import Path

from skillgate_ai.optimize.diff_gate import ReasonCode, check_candidate_shape, combined_diff
from skillgate_ai.optimize.editable import load_candidate, load_editable_set

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def test_combined_diff_has_per_file_headers() -> None:
    editable = load_editable_set(EXPANDED)
    cand = load_candidate(HUMAN, editable, pack=EXPANDED)
    stats = combined_diff(editable.files, cand)
    assert stats.text.index("--- a/SKILL.md") < stats.text.index("+++ b/SKILL.md")
    assert "--- a/reference/anomaly_rules.md" in stats.text
    assert "+++ b/reference/anomaly_rules.md" in stats.text


def test_combined_diff_empty_when_unchanged() -> None:
    editable = load_editable_set(EXPANDED)
    stats = combined_diff(editable.files, editable.files)
    assert stats.text == ""
    assert stats.changed_lines == 0


def test_no_newline_marker_emitted() -> None:
    editable = load_editable_set(EXPANDED)
    cand = dict(editable.files)
    cand["SKILL.md"] = editable.files["SKILL.md"] + "\nextra"
    stats = combined_diff(editable.files, cand)
    assert "\\ No newline at end of file" not in stats.text


def test_diff_limit_sums_changed_lines_across_files() -> None:
    editable = load_editable_set(EXPANDED)
    cand = dict(editable.files)
    ref_a = cand["reference/anomaly_rules.md"]
    ref_b = cand["reference/gotchas.md"]
    cand["reference/anomaly_rules.md"] = (
        ref_a + "\n".join(f"| extra | {i} |" for i in range(30)) + "\n"
    )
    cand["reference/gotchas.md"] = ref_b + "\n".join(f"- note {i}" for i in range(30)) + "\n"
    stats = combined_diff(editable.files, cand)
    assert stats.changed_lines > 40
    assert stats.changed_lines > 40
    reason = check_candidate_shape(
        editable,
        cand,
        max_lines=40,
        max_ratio=1.0,
        skill_name=EXPANDED.name,
    )
    assert reason == ReasonCode.DIFF_TOO_LARGE


def test_diff_ratio_uses_total_editable_lines() -> None:
    editable = load_editable_set(EXPANDED)
    cand = dict(editable.files)
    ref = cand["reference/gotchas.md"]
    cand["reference/gotchas.md"] = ref + "\n".join(f"- pad {i}" for i in range(120)) + "\n"
    reason = check_candidate_shape(
        editable,
        cand,
        max_lines=10_000,
        max_ratio=0.15,
        skill_name=EXPANDED.name,
    )
    assert reason == ReasonCode.DIFF_TOO_LARGE


def test_human_fix_diff_within_defaults() -> None:
    editable = load_editable_set(EXPANDED)
    cand = load_candidate(HUMAN, editable, pack=EXPANDED)
    stats = combined_diff(editable.files, cand)
    assert stats.changed_lines == 4
    assert abs(stats.ratio - 4 / 671) < 1e-6


def test_frontmatter_name_change_invalid_skill() -> None:
    editable = load_editable_set(EXPANDED)
    cand = dict(editable.files)
    cand["SKILL.md"] = cand["SKILL.md"].replace("name: payroll-prep", "name: other", 1)
    reason = check_candidate_shape(
        editable,
        cand,
        max_lines=40,
        max_ratio=0.15,
        skill_name=EXPANDED.name,
    )
    assert reason == ReasonCode.INVALID_SKILL


def test_empty_reference_file_invalid(tmp_path: Path) -> None:
    pack = tmp_path / "p"
    ref = pack / "reference"
    ref.mkdir(parents=True)
    (pack / "SKILL.md").write_text("---\nname: p\n---\n# P\n", encoding="utf-8")
    (ref / "notes.md").write_text("", encoding="utf-8")
    editable = load_editable_set(pack)
    cand = dict(editable.files)
    reason = check_candidate_shape(editable, cand, max_lines=40, max_ratio=0.5, skill_name="p")
    assert reason == ReasonCode.INVALID_SKILL


def test_invalid_candidate_under_eval_root_invalid_skill(tmp_path: Path) -> None:
    editable = load_editable_set(EXPANDED)
    cand = dict(editable.files)
    cand["SKILL.md"] = "not yaml frontmatter\n"
    reason = check_candidate_shape(
        editable,
        cand,
        max_lines=10_000,
        max_ratio=1.0,
        skill_name=EXPANDED.name,
        skillgate_root=tmp_path,
    )
    assert reason == ReasonCode.INVALID_SKILL


def test_invalid_candidate_without_gate_still_invalid_skill() -> None:
    editable = load_editable_set(EXPANDED)
    cand = dict(editable.files)
    cand["SKILL.md"] = "not yaml frontmatter\n"
    reason = check_candidate_shape(
        editable,
        cand,
        max_lines=10_000,
        max_ratio=1.0,
        skill_name=EXPANDED.name,
    )
    assert reason == ReasonCode.INVALID_SKILL


def test_check_candidate_shape_without_gate_leaves_no_shape_staging() -> None:
    from skillgate_ai.paths import project_root

    editable = load_editable_set(EXPANDED)
    cand = dict(editable.files)
    root = project_root()
    staging = root / ".shape-staging"
    reason = check_candidate_shape(
        editable,
        cand,
        max_lines=10_000,
        max_ratio=1.0,
        skill_name=EXPANDED.name,
    )
    assert reason is None
    assert not staging.exists()


def test_valid_candidate_shape_no_exception(tmp_path: Path) -> None:
    """Regression: ingest staging must not raise IngestError on OS temp (live run 3)."""
    from skillgate_ai.optimize.layout import create_layout
    from skillgate_ai.paths import project_root

    editable = load_editable_set(EXPANDED)
    cand = dict(editable.files)
    out = tmp_path / "out"
    layout = create_layout(EXPANDED, project_root(), out)
    reason = check_candidate_shape(
        editable,
        cand,
        max_lines=10_000,
        max_ratio=1.0,
        skill_name=EXPANDED.name,
        skillgate_root=layout.eval_root,
    )
    assert reason is None


def test_shape_without_caps_skips_size_check() -> None:
    from skillgate_ai.optimize.diff_gate import check_candidate_shape

    editable = load_editable_set(EXPANDED)
    huge = {rel: text + ("\n# padding\n" * 400) for rel, text in editable.files.items()}
    shape = check_candidate_shape(
        editable,
        huge,
        max_lines=None,
        max_ratio=None,
        skill_name=EXPANDED.name,
    )
    assert shape is None
