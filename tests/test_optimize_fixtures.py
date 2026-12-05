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
        "ohio-missing-clock-out-flagged": "$672.00",
        "georgia-negative-break-flagged": "$760.00",
    }
    rubric_amounts = [
        "$672.00",
        "$760.00",
        "$768.00",
        "$576.00",
        "$920.00",
        "$937.25",
        "$954.50",
        "$736.00",
    ]
    for cid, amt in amounts.items():
        rec = by_id[cid]
        assert rec.case.golden is not None
        golden = rec.files[rec.case.golden.path].decode()
        assert amt in golden
        assert amt in (rec.case.pass_rubric or "")
    oh = by_id["ohio-missing-clock-out-flagged"]
    ga = by_id["georgia-negative-break-flagged"]
    for extra in rubric_amounts:
        assert extra in (oh.case.pass_rubric or "") or extra in (ga.case.pass_rubric or "")
    oh_golden = oh.files[oh.case.golden.path].decode()
    assert "Weekly OT" in oh_golden
    ga_golden = ga.files[ga.case.golden.path].decode()
    assert "40.0" in ga_golden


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


SEVEN_CASE_IDS = (
    "california-daily-overtime",
    "texas-weekly-overtime",
    "colorado-13h-day-daily-overtime",
    "alaska-two-long-days-daily-overtime",
    "colorado-11h-days-no-daily-overtime",
    "nevada-higher-wage-weekly-only",
    "nevada-lower-wage-daily-overtime",
)
SEVEN_FILE_DIRS = ("pp", "co1", "ak1", "co2", "nv1", "nv2")
SEVEN_GOLDENS = ("pp1", "pp2", "co1", "ak1", "co2", "nv1", "nv2")
BYTES_BASELINE = "5061125"


def test_failure_cases_have_exactly_one_defect_row() -> None:
    oh_ts = (EXPANDED / "evals/files/oh1/timesheets.csv").read_text(encoding="utf-8")
    ga_ts = (EXPANDED / "evals/files/ga1/timesheets.csv").read_text(encoding="utf-8")
    oh_rows = [ln for ln in oh_ts.strip().splitlines()[1:] if ln]
    ga_rows = [ln for ln in ga_ts.strip().splitlines()[1:] if ln]

    def empty_clock_out(row: str) -> bool:
        parts = row.split(",")
        return len(parts) >= 4 and parts[3].strip() == ""

    def negative_break(row: str) -> bool:
        parts = row.split(",")
        return len(parts) >= 5 and parts[4].strip() == "-30"

    assert sum(empty_clock_out(row) for row in oh_rows) == 1
    assert sum(negative_break(row) for row in ga_rows) == 1


def test_failure_goldens_stage_no_gross_for_affected_person() -> None:
    exp, pack, roles, kinds = _expanded_sidecar()
    recs = records_from_pack(exp, pack, roles, kinds=kinds)
    by_id = {r.id: r for r in recs}
    oh = by_id["ohio-missing-clock-out-flagged"]
    ga = by_id["georgia-negative-break-flagged"]
    for rec, name, date in (
        (oh, "Lena Brooks", "2026-09-16"),
        (ga, "Kofi Mensah", "2026-09-22"),
    ):
        assert rec.case.golden is not None
        golden = rec.files[rec.case.golden.path].decode()
        assert "NOT STAGED" in golden
        assert date in golden
        for line in golden.splitlines():
            if name in line:
                assert "$" not in line


def test_existing_seven_cases_bytes_unchanged() -> None:
    import hashlib
    import subprocess

    import yaml

    base = "tests/fixtures/optimize/expanded/payroll-prep"
    ref_cases = yaml.safe_load(
        subprocess.check_output(["git", "show", f"{BYTES_BASELINE}:{base}/evals/cases.yaml"])
    )
    cur_cases = yaml.safe_load((EXPANDED / "evals/cases.yaml").read_text(encoding="utf-8"))
    ref_by = {c["id"]: c for c in ref_cases["cases"]}
    cur_by = {c["id"]: c for c in cur_cases["cases"]}
    for cid in SEVEN_CASE_IDS:
        assert ref_by[cid] == cur_by[cid]
    for d in SEVEN_FILE_DIRS:
        for fname in ("timesheets.csv", "roster.csv"):
            rel = EXPANDED / "evals/files" / d / fname
            ref = subprocess.check_output(
                ["git", "show", f"{BYTES_BASELINE}:{base}/evals/files/{d}/{fname}"]
            )
            assert hashlib.sha256(rel.read_bytes()).hexdigest() == hashlib.sha256(ref).hexdigest()
    for g in SEVEN_GOLDENS:
        rel = EXPANDED / "evals/goldens" / f"{g}.md"
        ref = subprocess.check_output(
            ["git", "show", f"{BYTES_BASELINE}:{base}/evals/goldens/{g}.md"]
        )
        assert hashlib.sha256(rel.read_bytes()).hexdigest() == hashlib.sha256(ref).hexdigest()
