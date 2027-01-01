"""Case loading, role discovery, and deterministic stratified train/held-out split."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from pathlib import Path

from afinar.case_pack.models import CasePack, PackCase
from afinar.case_pack.store import load_case_pack
from afinar.errors import AfinarError
from afinar.optimize.models import CaseRecord, Role, SplitResult


def _case_files(pack_root: Path, case: PackCase) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for item in case.input.files:
        src = (pack_root / item.src).resolve()
        if src.is_file() and src.is_relative_to(pack_root.resolve()):
            files[item.src.replace("\\", "/")] = src.read_bytes()
    if case.golden is not None:
        gpath = (pack_root / case.golden.path).resolve()
        if gpath.is_file() and gpath.is_relative_to(pack_root.resolve()):
            files[case.golden.path.replace("\\", "/")] = gpath.read_bytes()
    return files


def _resolve_role(
    case: PackCase,
    *,
    guard_ids: set[str],
    trap_ids: set[str],
) -> Role:
    if case.id in trap_ids:
        return "trap"
    if case.id in guard_ids:
        return "guard"
    tags = {t.strip().lower() for t in case.tags}
    if "trap" in tags:
        return "trap"
    if "guard" in tags:
        return "guard"
    return "case"


def load_case_records(
    pack_root: Path,
    *,
    guard_overrides: Sequence[str] = (),
    trap_overrides: Sequence[str] = (),
) -> tuple[CasePack, list[CaseRecord]]:
    pack = load_case_pack(pack_root)
    if pack is None:
        raise AfinarError(
            f"No evals/cases.yaml in {pack_root}.",
            hint="Pass a skill pack folder containing SKILL.md and evals/cases.yaml.",
            exit_code=2,
        )
    pinned = [c for c in pack.cases if c.status == "pinned"]
    if not pinned:
        raise AfinarError(
            "This pack has no pinned cases in evals/cases.yaml.",
            hint="Pin at least two cases before running afinar optimize.",
            exit_code=2,
        )
    known = {c.id for c in pinned}
    guard_set = set(guard_overrides)
    trap_set = set(trap_overrides)
    overlap = guard_set & trap_set
    if overlap:
        raise AfinarError(
            f"Case id(s) passed to both --guard and --trap: {', '.join(sorted(overlap))}",
            exit_code=2,
        )
    for cid in sorted(guard_set | trap_set):
        if cid not in known:
            raise AfinarError(
                f"Unknown pinned case id: {cid!r}",
                hint="Check case ids in evals/cases.yaml.",
                exit_code=2,
            )

    records = [
        CaseRecord(
            id=case.id,
            skill=pack.skill,
            role=_resolve_role(case, guard_ids=guard_set, trap_ids=trap_set),
            split="train",
            case=case,
            files=_case_files(pack_root, case),
        )
        for case in pinned
    ]
    return pack, records


def _held_out_count(n: int, holdout: float) -> int:
    if n <= 1 or holdout <= 0.0:
        return 0
    raw = int(math.floor(holdout * n + 0.5))
    return max(1, min(n - 1, raw))


def split_cases(
    records: Sequence[CaseRecord],
    *,
    holdout: float = 0.3,
    seed: int = 0,
) -> SplitResult:
    if not records:
        raise AfinarError("No cases to optimize.", exit_code=2)
    if holdout < 0.0 or holdout >= 1.0:
        raise AfinarError("--holdout must be in [0.0, 1.0).", exit_code=2)
    if len(records) < 2 and holdout > 0.0:
        raise AfinarError(
            "Need at least 2 pinned cases so at least one can be held out.",
            hint="Add another pinned case to evals/cases.yaml, or pass --holdout 0.",
            exit_code=2,
        )

    rng = random.Random(seed)  # noqa: S311 - deterministic eval split seed
    by_role: dict[Role, list[CaseRecord]] = {"guard": [], "trap": [], "case": []}
    for rec in records:
        by_role[rec.role].append(rec)

    train: list[CaseRecord] = []
    held_out: list[CaseRecord] = []
    per_role: dict[Role, tuple[int, int]] = {}

    for role in ("guard", "trap", "case"):
        bucket = sorted(by_role[role], key=lambda r: r.id)
        if not bucket:
            per_role[role] = (0, 0)
            continue
        shuffled = list(bucket)
        rng.shuffle(shuffled)
        n_held = _held_out_count(len(shuffled), holdout)
        h_items = [
            CaseRecord(
                id=r.id,
                skill=r.skill,
                role=r.role,
                split="held_out",
                case=r.case,
                files=r.files,
            )
            for r in sorted(shuffled[:n_held], key=lambda r: r.id)
        ]
        t_items = [
            CaseRecord(
                id=r.id,
                skill=r.skill,
                role=r.role,
                split="train",
                case=r.case,
                files=r.files,
            )
            for r in sorted(shuffled[n_held:], key=lambda r: r.id)
        ]
        train.extend(t_items)
        held_out.extend(h_items)
        per_role[role] = (len(t_items), len(h_items))

    # If holdout > 0 and stratification yielded 0 held-out (e.g. 1 guard + 1 trap),
    # hold out 1 case deterministically so held-out verification still runs.
    if holdout > 0.0 and not held_out and len(train) >= 2:
        pool = list(train)
        rng.shuffle(pool)
        picked = pool[0]
        train = [r for r in train if r.id != picked.id]
        held_out = [
            CaseRecord(
                id=picked.id,
                skill=picked.skill,
                role=picked.role,
                split="held_out",
                case=picked.case,
                files=picked.files,
            )
        ]
        roles: tuple[Role, ...] = ("guard", "trap", "case")
        for role in roles:
            per_role[role] = (
                sum(1 for r in train if r.role == role),
                sum(1 for r in held_out if r.role == role),
            )

    if not train:
        raise AfinarError("Split produced zero train cases; lower --holdout.", exit_code=2)

    train.sort(key=lambda r: r.id)
    held_out.sort(key=lambda r: r.id)
    return SplitResult(
        train=tuple(train),
        held_out=tuple(held_out),
        per_role=per_role,
    )
