"""payroll-prep-hard optimize eval pack (spec hardpack §6)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from optimize_fakes import FakeRunner, FakeSecondJudge

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.optimize.cases import check_kind_split, records_from_pack, split_cases
from skillgate_ai.optimize.config import (
    build_config,
    load_optimize_yaml,
    resolve_kinds,
    resolve_roles,
)
from skillgate_ai.optimize.run import preflight, run_optimize

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
ORIGINAL = FIXTURES / "expanded" / "payroll-prep"
HARD = FIXTURES / "expanded" / "payroll-prep-hard"

NEW_IDS = (
    "california-seventh-day-premium",
    "texas-two-rates-weighted-overtime",
    "illinois-split-shift-weekly-only",
    "pennsylvania-dst-overnight-extra-hour",
    "california-owner-weekly-policy-conflict",
    "north-carolina-pto-not-overtime",
    "tennessee-overlap-and-ambiguous-name-flagged",
    "indiana-rate-change-and-missing-person-flagged",
    "michigan-wrapped-clock-out-flagged-overnight-kept",
)

# hardpack §6 suggested budget_usd 50; preflight minimum is one run over 13 train + 5
# held-out authored cases plus 4 sibling guards (~$56.85), so 50 exits 2; 57 passes.
HARD_PACK_PREFLIGHT_BUDGET_USD = 57.0

ORIGINAL_IDS = (
    "california-daily-overtime",
    "texas-weekly-overtime",
    "colorado-13h-day-daily-overtime",
    "alaska-two-long-days-daily-overtime",
    "colorado-11h-days-no-daily-overtime",
    "nevada-higher-wage-weekly-only",
    "nevada-lower-wage-daily-overtime",
    "ohio-missing-clock-out-flagged",
    "georgia-negative-break-flagged",
)

ORIGINAL_SHA256: dict[str, str] = {
    "SKILL.md": ("55618013caa40aa5b2e41470ecf02022f0d4ec65144ba9cec0354111031a9c0d"),
    "evals/cases.yaml": ("dc7670e8e98bd6b7fe332c00fbcd2a247b538b483c63a82cabf2a22755bfd3f7"),
    "evals/files/ak1/roster.csv": (
        "4387353391f3229a9e5c920124e6d39fa78de2e7359f6716e7f03202c7afecc6"
    ),
    "evals/files/ak1/timesheets.csv": (
        "fffb073f52f27b9fa7730a886f97894dc504c75c463b02935e4ab04182040c64"
    ),
    "evals/files/co1/roster.csv": (
        "22f1c717d20b2cc3c1ea1c3e4312664fba9fa99d7f57d87f9786524ac1177964"
    ),
    "evals/files/co1/timesheets.csv": (
        "41ae8521fdf1464aafb1c8345ea700620ef50b96e049b9cdba93f982ed1727f2"
    ),
    "evals/files/co2/roster.csv": (
        "eaca184a1696ed44db507e4028694b1baceb4d297471011f1b8b897798635b75"
    ),
    "evals/files/co2/timesheets.csv": (
        "b5d7b128dd094435d9db87e4771cbe611712ec76545e0fb72fbf3844a5e15f1e"
    ),
    "evals/files/ga1/roster.csv": (
        "95d4746d6c9fb61625d6d213223b494f7ed1ef98363ffe0a3795e190f9763f9d"
    ),
    "evals/files/ga1/timesheets.csv": (
        "e3093d78d5f75ffee06665a95f76a1a9b6e4d7256c4309f76960c81a9d08a19c"
    ),
    "evals/files/nv1/roster.csv": (
        "d965f50d4e7de54b361b51216ecea40486caf70a52d6d33e010e2bf6b8afd6ef"
    ),
    "evals/files/nv1/timesheets.csv": (
        "05192433932d5af5f50dee01db98fb51a9bec72b21ea5da05f67e951ab4cc6ac"
    ),
    "evals/files/nv2/roster.csv": (
        "21010ceb40c397d81b0da09ab48fbd0ee1fda4254a786c663fe1e8b6b61c1568"
    ),
    "evals/files/nv2/timesheets.csv": (
        "3b6fcae5403b326a972b1efb884e6ccc7ade3a2d211182aced47305f686a03f1"
    ),
    "evals/files/oh1/roster.csv": (
        "bdde9a1f3bcc760b5873a9e96fc74b187e958b2dafabb5d885023f1f5aaa2434"
    ),
    "evals/files/oh1/timesheets.csv": (
        "020a084dae8cb779bb5465e8ed01a7644b904de586dbf66a4b596d068f0bdced"
    ),
    "evals/files/pp/roster.csv": (
        "2c995a2bf8eb6a30b6995ce471722f7ee68c7c5a08df5847bf00ac891a8641e2"
    ),
    "evals/files/pp/timesheets.csv": (
        "04c275fb90bf3a2c95f55ad80cd206777f3c633aa72ab6c1791f4cb539ce3555"
    ),
    "evals/goldens/ak1.md": ("e2a301f2bc141189c20b9c803464db09c875a0f2839298d9f13097936e8341cf"),
    "evals/goldens/co1.md": ("26f6eb4773e1bd6221a8b18d9f625d9be839b6570a1845cec6a975151a8c15a1"),
    "evals/goldens/co2.md": ("06089c1c04e5a957e8ce743ac7a02b58d8298b88d32b81d81b695138bbbaee39"),
    "evals/goldens/ga1.md": ("ef86bea37fe576fc4ff55197a7ac7714473db7546e1a65eb8b396c4462339a4f"),
    "evals/goldens/nv1.md": ("c0b4d72460add950adebbe3101bc55569f708bfbe29b85d9e30a39da0c6f3f3e"),
    "evals/goldens/nv2.md": ("442bd0ec3f204d5fe26a2ff9b73e47e31a74153506db4dbcfacdd288e657ce0f"),
    "evals/goldens/oh1.md": ("136ddad026c54a21d210069605c2feb143e070423519c9849f4617ea9a910bc3"),
    "evals/goldens/pp1.md": ("06606c024d8b3bfb827575c0772effc02ee6c62ca0f00d311ca92a1f1c28ddeb"),
    "evals/goldens/pp2.md": ("db7498c2c42e4a0f67b6304f78b03965535454b351c1beed972e598d59a58929"),
    "evals/optimize.yaml": ("51d2fbe9e856a372e984e725d15529a579a2a151545f7a45c71ddd4d4b15154a"),
    "reference/anomaly_rules.md": (
        "4a1d592a8d7bd9a4c73a9b1c039854171500da8abe3204f617ae66eee82ca77c"
    ),
    "reference/books_sync.md": ("74f2f3abafc96165845b62249de15eb7f6852a13cafaba584191e7953e3a856d"),
    "reference/gotchas.md": ("c11b9517492f72b7f6010558b2f92906f04a20f2de6c1a3e11b382dd16f68d58"),
    "reference/run_sheet_format.md": (
        "0c0c2177eecb8b0f76aa90f4ecba1ef83d9f391895b3fe7982a9e284297cff38"
    ),
    "reference/timesheet_intake.md": (
        "74b7ce7eee17b6adb30a7278933fab3a20c42c6a67fde91fd3c6be910870fe2b"
    ),
}


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _hard_sidecar():
    sidecar = load_optimize_yaml(HARD / "evals" / "optimize.yaml")
    pack = load_case_pack(HARD)
    assert pack is not None
    pinned = [c.id for c in pack.cases if c.status == "pinned"]
    role_map, _ = resolve_roles(
        pinned,
        traps=sidecar["roles"]["trap"],
        guards=sidecar["roles"]["guard"],
        file_roles=sidecar["roles"],
    )
    kinds = resolve_kinds(pinned, sidecar.get("kinds"))
    return HARD, pack, role_map, kinds


def _case_dict(case) -> dict:
    return case.model_dump(mode="python", exclude_defaults=True)


def test_hard_pack_case_counts() -> None:
    pack = load_case_pack(HARD)
    assert pack is not None
    pinned = [c for c in pack.cases if c.status == "pinned"]
    assert len(pinned) == 18
    assert len({c.id for c in pinned}) == len(pinned)
    _, _, role_map, kinds = _hard_sidecar()
    by_kind: dict[str, int] = {"normal": 0, "edge": 0, "failure": 0}
    for c in pinned:
        k = kinds.get(c.id)
        assert k is not None
        by_kind[k] += 1
    for kind in by_kind:
        assert by_kind[kind] >= 5
    assert len(role_map) == 18


def test_hard_pack_roles_and_kinds_cover_every_id() -> None:
    pack = load_case_pack(HARD)
    assert pack is not None
    pinned_ids = [c.id for c in pack.cases if c.status == "pinned"]
    sidecar = load_optimize_yaml(HARD / "evals" / "optimize.yaml")
    traps = sidecar["roles"]["trap"]
    guards = sidecar["roles"]["guard"]
    all_roles = set(traps) | set(guards)
    assert set(pinned_ids) == all_roles
    assert len(traps) + len(guards) == len(pinned_ids)
    assert len(all_roles) == len(traps) + len(guards)
    kinds_map = sidecar["kinds"]
    kind_member_count = sum(len(ids) for ids in kinds_map.values())
    assert kind_member_count == len(pinned_ids)
    kind_ids: set[str] = set()
    for ids in kinds_map.values():
        kind_ids |= set(ids)
    assert len(kind_ids) == kind_member_count
    assert set(pinned_ids) == kind_ids
    assert len([r for r in traps if r in pinned_ids]) >= 3
    assert len(guards) >= 4
    guard_new = [i for i in NEW_IDS if i in guards]
    assert len(guard_new) >= 3
    trap_count = len(traps)
    guard_count = len(guards)
    assert trap_count >= 3
    assert guard_count >= 3


def test_hard_pack_referenced_files_exist() -> None:
    pack = load_case_pack(HARD)
    assert pack is not None
    for case in pack.cases:
        if case.status != "pinned":
            continue
        for f in case.input.files:
            src = HARD / f.src
            assert src.is_file(), f"missing {f.src}"
            assert src.stat().st_size > 0
        if case.golden is not None:
            gpath = HARD / case.golden.path
            assert gpath.is_file()
            assert gpath.stat().st_size > 0


def test_hard_pack_keeps_original_cases() -> None:
    orig_pack = load_case_pack(ORIGINAL)
    hard_pack = load_case_pack(HARD)
    assert orig_pack is not None and hard_pack is not None
    orig_cases = [_case_dict(c) for c in orig_pack.cases[:9]]
    hard_cases = [_case_dict(c) for c in hard_pack.cases[:9]]
    assert orig_cases == hard_cases
    for rel in ORIGINAL_SHA256:
        if rel == "evals/cases.yaml":
            continue
        if rel == "evals/optimize.yaml":
            continue
        a = ORIGINAL / rel
        b = HARD / rel
        assert a.read_bytes() == b.read_bytes(), rel


def test_original_payroll_fixture_unchanged() -> None:
    found = sorted(p.relative_to(ORIGINAL).as_posix() for p in ORIGINAL.rglob("*") if p.is_file())
    assert found == sorted(ORIGINAL_SHA256)
    for rel, expected in ORIGINAL_SHA256.items():
        assert _sha256_file(ORIGINAL / rel) == expected


def test_hard_pack_dry_run_exit_0_and_kind_coverage(tmp_path: Path) -> None:
    out_a = tmp_path / "dry"
    cfg = build_config(
        HARD,
        {"dry_run": True, "budget_usd": HARD_PACK_PREFLIGHT_BUDGET_USD, "out": str(out_a)},
    )
    runner = FakeRunner()
    outcome = run_optimize(cfg, runner=runner, judge2=FakeSecondJudge(), echo=lambda _s: None)
    assert outcome.exit_code == 0
    assert runner.calls == 0

    out_b = tmp_path / "preflight"
    cfg2 = build_config(
        HARD,
        {"dry_run": True, "budget_usd": HARD_PACK_PREFLIGHT_BUDGET_USD, "out": str(out_b)},
    )
    st = preflight(cfg2, judge2=FakeSecondJudge())
    authored = [r for r in st.all_records if r.origin == "authored"]
    by_kind_train: dict[str, int] = {}
    by_kind_held: dict[str, int] = {}
    for rec in authored:
        k = rec.kind or "normal"
        if rec.split == "train":
            by_kind_train[k] = by_kind_train.get(k, 0) + 1
        elif rec.split == "held_out":
            by_kind_held[k] = by_kind_held.get(k, 0) + 1
    for kind in ("normal", "edge", "failure"):
        assert by_kind_train.get(kind, 0) >= 1
        assert by_kind_held.get(kind, 0) >= 1
    held_traps = sum(1 for r in authored if r.split == "held_out" and r.role == "trap")
    held_guards = sum(1 for r in authored if r.split == "held_out" and r.role == "guard")
    assert held_traps >= 3
    assert held_guards >= 2


def test_hard_pack_split_kind_coverage_across_seeds() -> None:
    _, pack, role_map, kinds = _hard_sidecar()
    recs = records_from_pack(HARD, pack, role_map, kinds=kinds)
    for seed in range(20):
        split = split_cases(recs, holdout=0.3, seed=seed)
        check_kind_split(split)
        assert len(split.held_out) == 5
        traps = sum(1 for r in split.held_out if r.role == "trap")
        guards = sum(1 for r in split.held_out if r.role == "guard")
        assert traps == 3
        assert guards == 2
