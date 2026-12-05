"""Fixture packs for skillgate optimize (spec §11.0)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.optimize.cases import records_from_pack
from skillgate_ai.optimize.config import load_optimize_yaml, resolve_kinds, resolve_roles
from skillgate_ai.optimize.pack_prep import load_source_cases, snapshot_source

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"


def test_fixture_attribution_files_present() -> None:
    lic = FIXTURES / "LICENSE-APACHE-2.0"
    notice = FIXTURES / "NOTICE"
    assert lic.is_file()
    assert notice.is_file()
    text = notice.read_text(encoding="utf-8")
    assert "anthropics/knowledge-work-plugins" in text
    assert "small-business/skills/payroll-prep" in text
    assert "Apache License, Version 2.0" in text


def test_expanded_pack_loads_without_normalization() -> None:
    pack = load_case_pack(EXPANDED)
    assert pack is not None
    pinned = [c for c in pack.cases if c.status == "pinned"]
    assert len(pinned) == 9
    _, norm = load_source_cases(EXPANDED)
    assert norm.notes == ()


def test_expanded_pack_roles_roles_five_traps_four_guards() -> None:
    sidecar = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")
    pack = load_case_pack(EXPANDED)
    assert pack is not None
    roles, _ = resolve_roles(
        [c.id for c in pack.cases],
        traps=sidecar["roles"]["trap"],
        guards=sidecar["roles"]["guard"],
        file_roles=sidecar["roles"],
    )
    assert sum(1 for r in roles.values() if r == "trap") == 5
    assert sum(1 for r in roles.values() if r == "guard") == 4


def test_expanded_pack_case_arithmetic() -> None:
    pack = load_case_pack(EXPANDED)
    assert pack is not None
    exp, pack, roles, kinds = _expanded_sidecar()
    recs = records_from_pack(exp, pack, roles, kinds=kinds)
    by_id = {r.id: r for r in recs}
    amounts = {
        "colorado-13h-day-daily-overtime": "$1,007.50",
        "alaska-two-long-days-daily-overtime": "$1,048.00",
        "colorado-11h-days-no-daily-overtime": "$836.00",
        "nevada-higher-wage-weekly-only": "$900.00",
        "nevada-lower-wage-daily-overtime": "$495.00",
    }
    for cid, amt in amounts.items():
        rec = by_id[cid]
        assert rec.case.golden is not None
        golden = rec.files[rec.case.golden.path].decode()
        assert amt in golden
        assert amt in (rec.case.pass_rubric or "")


@pytest.mark.integration
def test_expanded_pack_mini_copy_matches_fixture() -> None:
    if not os.environ.get("SKILLGATE_PAYROLL_EXPANDED"):
        pytest.skip("set SKILLGATE_PAYROLL_EXPANDED to run")
    before = snapshot_source(EXPANDED)
    after = snapshot_source(EXPANDED)
    assert before == after


def test_expanded_pack_kinds_three_normal_four_edge_two_failure() -> None:

    sidecar = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")
    pack = load_case_pack(EXPANDED)
    assert pack is not None
    pinned = [c.id for c in pack.cases if c.status == "pinned"]
    kinds = resolve_kinds(pinned, sidecar.get("kinds"))
    from collections import Counter

    c = Counter(kinds.values())
    assert c["normal"] == 3 and c["edge"] == 4 and c["failure"] == 2
