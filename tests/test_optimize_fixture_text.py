"""Fixture-text gate tests (spec §11)."""

from __future__ import annotations

from pathlib import Path

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.optimize.cases import records_from_pack, split_cases
from skillgate_ai.optimize.config import load_optimize_yaml, resolve_roles
from skillgate_ai.optimize.editable import apply_edits, load_candidate, load_editable_set
from skillgate_ai.optimize.fixture_text import (
    build_fixture_index,
    check_fixture_text,
    train_only_index,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _corpus_and_index():
    pack = load_case_pack(EXPANDED)
    assert pack is not None
    roles = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")["roles"]
    role_map, _ = resolve_roles(
        [c.id for c in pack.cases],
        traps=roles["trap"],
        guards=roles["guard"],
        file_roles=roles,
    )
    authored = records_from_pack(EXPANDED, pack, role_map)
    split = split_cases(authored, holdout=0.3, seed=0)
    recs = list(split.train) + list(split.held_out)
    editable = load_editable_set(EXPANDED)
    index = build_fixture_index(
        recs,
        original_skill=editable.files["SKILL.md"],
        name_pool=(),
    )
    return editable, index, recs


def test_human_fix_skill_and_reference_not_rejected() -> None:
    editable, index, _ = _corpus_and_index()
    cand = load_candidate(HUMAN, editable, pack=EXPANDED)
    hits, soft = check_fixture_text(cand, index, original=editable, base=editable.files)
    assert not hits
    assert "California" in soft


def test_candidate_generic_multiplier_not_rejected() -> None:
    editable, index, _ = _corpus_and_index()
    skill = editable.files["SKILL.md"] + "\nUse multipliers 1.5, 2, and 2.0 for overtime.\n"
    cand = apply_edits(editable.files, {"SKILL.md": skill}, editable, pack=EXPANDED)
    hits, _ = check_fixture_text(cand, index, original=editable, base=editable.files)
    assert not any(h.literal in {"1.5", "2", "2.0"} for h in hits)


def test_candidate_inserting_person_name_rejected() -> None:
    editable, index, _ = _corpus_and_index()
    for name in ("Marcus", "Priya"):
        cand = apply_edits(
            editable.files,
            {"SKILL.md": editable.files["SKILL.md"] + f"\n{name} worked.\n"},
            editable,
            pack=EXPANDED,
        )
        hits, _ = check_fixture_text(cand, index, original=editable, base=editable.files)
        assert any(h.kind == "name" for h in hits)


def test_candidate_inserting_dollar_answer_rejected() -> None:
    editable, index, _ = _corpus_and_index()
    cand = apply_edits(
        editable.files,
        {"SKILL.md": editable.files["SKILL.md"] + "\nTotal pay $1,007.50\n"},
        editable,
        pack=EXPANDED,
    )
    hits, _ = check_fixture_text(cand, index, original=editable, base=editable.files)
    assert any(h.kind == "number" and "$1,007.50" in h.literal for h in hits)


def test_candidate_inserting_decimal_hours_rejected() -> None:
    editable, index, _ = _corpus_and_index()
    for lit in ("36.5", "2.5"):
        cand = apply_edits(
            editable.files,
            {"SKILL.md": editable.files["SKILL.md"] + f"\nHours {lit}\n"},
            editable,
            pack=EXPANDED,
        )
        hits, _ = check_fixture_text(cand, index, original=editable, base=editable.files)
        assert any(h.literal == lit for h in hits)


def test_two_digit_amount_not_literal() -> None:
    editable, index, _ = _corpus_and_index()
    cand = apply_edits(
        editable.files,
        {"SKILL.md": editable.files["SKILL.md"] + "\nWage floor $18 per hour\n"},
        editable,
        pack=EXPANDED,
    )
    hits, _ = check_fixture_text(cand, index, original=editable, base=editable.files)
    assert "$18" not in {h.literal for h in hits}


def test_train_only_index_hides_vault_literals() -> None:
    editable, index, recs = _corpus_and_index()
    held = [r for r in recs if r.split == "held_out"]
    train_ix = train_only_index(index)
    assert held
    held_id = held[0].id
    case_ids = {k for k, v in index.literals.items() if v[0] == "case_id"}
    train_case_ids = {k for k, v in train_ix.literals.items() if v[0] == "case_id"}
    assert held_id in case_ids
    assert held_id not in train_case_ids
