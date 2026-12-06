from __future__ import annotations

import dataclasses
from pathlib import Path

from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.optimize.cases import records_from_pack, split_cases
from skillgate_ai.optimize.editable import load_editable_set
from skillgate_ai.optimize.fixture_text import scan_leakage

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _records():
    exp, pack, roles, kinds = _expanded_sidecar()
    recs = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(recs, holdout=0.3, seed=0)
    return list(split.train) + list(split.held_out)


def test_scan_leakage_flags_train_case_value() -> None:
    editable = load_editable_set(EXPANDED)
    records = _records()
    train = next(r for r in records if r.split == "train")
    files = dict(editable.files)
    files["SKILL.md"] = files["SKILL.md"] + "\n" + train.id + "\n"
    assert scan_leakage(files, editable, records)


def test_scan_leakage_flags_rubric_phrase() -> None:
    editable = load_editable_set(EXPANDED)
    records = _records()
    rec = next(r for r in records if r.case.pass_rubric)
    phrase = "zebra overtime leak metric totals"
    new_case = rec.case.model_copy(
        update={"pass_rubric": phrase + " " + (rec.case.pass_rubric or "")}
    )
    new_rec = dataclasses.replace(rec, case=new_case)
    files = {**editable.files, "SKILL.md": editable.files["SKILL.md"] + f"\n{phrase}\n"}
    hits = scan_leakage(files, editable, [new_rec])
    assert any(h.kind == "rubric" for h in hits)


def test_human_fix_rubric_copy_is_flagged() -> None:
    from skillgate_ai.optimize.editable import load_candidate

    editable = load_editable_set(EXPANDED)
    records = _records()
    cand = load_candidate(HUMAN, editable, pack=EXPANDED)
    hits = scan_leakage(cand, editable, records)
    rubric_hits = [h for h in hits if h.kind == "rubric"]
    assert rubric_hits, "human-fix should flag rubric 5-grams copied into SKILL.md"
    assert any("over 8 in a" in h.literal for h in rubric_hits), (
        f"expected CA daily-OT rubric n-gram; got {[h.literal for h in rubric_hits]}"
    )


def test_benign_edit_has_no_leakage() -> None:
    editable = load_editable_set(EXPANDED)
    records = _records()
    files = {
        **editable.files,
        "SKILL.md": editable.files["SKILL.md"]
        + "\n\nAlways double-check the pay date against the calendar before staging.\n",
    }
    assert scan_leakage(files, editable, records) == []


def test_scan_leakage_rubric_rule_is_original() -> None:
    editable = load_editable_set(EXPANDED)
    records = _records()
    train = next(r for r in records if r.split == "train")
    phrase = "report net pay per pay"
    new_case = train.case.model_copy(update={"pass_rubric": "Report net pay per pay period."})
    new_rec = dataclasses.replace(train, case=new_case)
    files = {"SKILL.md": editable.files["SKILL.md"] + f"\n{phrase}\n"}
    orig = editable.files["SKILL.md"].lower()
    assert phrase not in orig
    hits = scan_leakage(files, editable, [new_rec])
    assert any(h.kind == "rubric" for h in hits)
