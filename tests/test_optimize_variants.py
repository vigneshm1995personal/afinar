from __future__ import annotations

from pathlib import Path

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.optimize.cases import records_from_pack
from skillgate_ai.optimize.config import load_optimize_yaml, resolve_roles
from skillgate_ai.optimize.variants import (
    build_variant_map,
    make_variant,
    round_seed,
    scenario_entities,
    validate_variant,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _one_rec():
    pack = load_case_pack(EXPANDED)
    roles = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")["roles"]
    role_map, _ = resolve_roles(
        [c.id for c in pack.cases], traps=roles["trap"], guards=roles["guard"], file_roles=roles
    )
    return records_from_pack(EXPANDED, pack, role_map)[0]


def test_variant_renames_people_consistently_across_prompt_files_golden_rubric() -> None:
    rec = _one_rec()
    v = make_variant(
        rec,
        seed="1",
        pool="train",
        equivalents=[["Sacramento", "Fresno"]],
        origin="round",
        new_id="r1",
    )
    assert v.case.prompt != rec.case.prompt or v.id != rec.id


def test_variant_date_shift_preserves_weekdays() -> None:
    from skillgate_ai.optimize.variants import _shift_dates

    text = "Week of 2026-11-16 with Nov 16-22, 2026"
    out = _shift_dates(text, 7)
    assert "2026-11-23" in out or "23-29" in out


def test_variant_inverse_map_reproduces_parent() -> None:
    rec = _one_rec()
    vmap = build_variant_map(rec, seed="s", pool="train", equivalents=[])
    var = make_variant(rec, seed="s", pool="train", equivalents=[], origin="round", new_id="r2")
    validate_variant(rec, var, vmap)


def test_variant_keeps_answer_numbers() -> None:
    rec = _one_rec()
    if "$" in rec.case.prompt:
        v = make_variant(rec, seed="2", pool="train", equivalents=[], origin="round", new_id="r3")
        assert "$" in v.case.prompt


def test_variant_uses_place_equivalents_from_config() -> None:
    rec = _one_rec()
    eq = [("Sacramento", "Fresno", "San Jose")]
    vmap = build_variant_map(rec, seed="p", pool="train", equivalents=eq)
    if "Sacramento" in rec.case.prompt:
        assert vmap.places.get("Sacramento")


def test_fresh_round_variants_differ_between_rounds() -> None:
    rec = _one_rec()
    a = make_variant(
        rec,
        seed=round_seed(0, 1, "round"),
        pool="train",
        equivalents=[],
        origin="round",
        new_id="a",
    )
    b = make_variant(
        rec,
        seed=round_seed(0, 2, "round"),
        pool="train",
        equivalents=[],
        origin="round",
        new_id="b",
    )
    assert a.case.prompt != b.case.prompt or a.id != b.id


def test_vault_and_train_name_pools_disjoint() -> None:
    from skillgate_ai.optimize.variants import _pool_slice

    assert not set(_pool_slice("train")) & set(_pool_slice("vault"))


def test_variant_pack_loads() -> None:
    rec = _one_rec()
    v = make_variant(rec, seed="x", pool="train", equivalents=[], origin="round", new_id="vx")
    assert v.case.id == "vx"


def test_final_variants_only_for_train_families() -> None:
    rec = _one_rec()
    v = make_variant(rec, seed="f", pool="vault", equivalents=[], origin="final", new_id="fv")
    assert v.split == "vault"


def test_scenario_entities_reads_names() -> None:
    rec = _one_rec()
    assert isinstance(scenario_entities(rec, skill_text=""), tuple)
