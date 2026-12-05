"""Case records, coverage, and authored-only split."""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from skillgate_ai.case_pack.models import CasePack, PackCase
from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.config import Role
from skillgate_ai.optimize.pack_prep import _case_files, load_source_cases

Origin = Literal["authored", "round", "confirm", "final", "sibling"]
Split = Literal["train", "held_out", "vault", "sibling"]


@dataclass(frozen=True)
class CaseRecord:
    id: str
    skill: str
    role: Role
    origin: Origin
    family: str
    split: Split
    case: PackCase
    files: Mapping[str, bytes]


@dataclass(frozen=True)
class SplitResult:
    train: tuple[CaseRecord, ...]
    held_out: tuple[CaseRecord, ...]
    authored: int
    per_role: Mapping[Role, tuple[int, int]]


def _clamp_holdout(n_authored: int, holdout: float) -> int:
    if n_authored <= 1:
        return 0
    import math

    raw = holdout * n_authored + 0.5
    h = int(math.floor(raw))
    h = max(1, min(n_authored - 1, h))
    return h


def check_coverage(authored: Sequence[CaseRecord], *, min_cases: int) -> None:
    traps = sum(1 for r in authored if r.role == "trap")
    guards = sum(1 for r in authored if r.role == "guard")
    if traps < 2:
        raise SkillGateError(
            "Need at least two trap checks so one can be held out.",
            hint="Use --trap or evals/optimize.yaml.",
            exit_code=2,
        )
    if guards < 2:
        raise SkillGateError(
            "Need at least two guard checks so one can be held out.",
            hint="Use --guard or evals/optimize.yaml.",
            exit_code=2,
        )
    if len(authored) < min_cases:
        raise SkillGateError(
            f"Need at least {min_cases} authored pinned cases (have {len(authored)}).",
            hint="Add hand-written cases, or lower --min-cases (recorded as a weakened gate).",
            exit_code=2,
        )


def split_cases(
    authored: Sequence[CaseRecord],
    *,
    holdout: float,
    seed: int,
) -> SplitResult:
    rng = random.Random(f"{seed}:split")  # noqa: S311 - deterministic split shuffle, not crypto
    traps = [r for r in authored if r.role == "trap"]
    guards = [r for r in authored if r.role == "guard"]
    held_ids: set[str] = set()

    for role_list in (traps, guards):
        ids = sorted(r.id for r in role_list)
        h = _clamp_holdout(len(ids), holdout)
        shuffled = list(ids)
        rng.shuffle(shuffled)
        held_ids.update(shuffled[:h])

    train_recs = [
        CaseRecord(
            id=rec.id,
            skill=rec.skill,
            role=rec.role,
            origin=rec.origin,
            family=rec.family,
            split="train",
            case=rec.case,
            files=rec.files,
        )
        for rec in authored
        if rec.id not in held_ids
    ]
    held_recs = [
        CaseRecord(
            id=rec.id,
            skill=rec.skill,
            role=rec.role,
            origin=rec.origin,
            family=rec.family,
            split="held_out",
            case=rec.case,
            files=rec.files,
        )
        for rec in authored
        if rec.id in held_ids
    ]
    per_trap_train = sum(1 for r in train_recs if r.role == "trap")
    per_trap_held = sum(1 for r in held_recs if r.role == "trap")
    per_guard_train = sum(1 for r in train_recs if r.role == "guard")
    per_guard_held = sum(1 for r in held_recs if r.role == "guard")
    return SplitResult(
        train=tuple(train_recs),
        held_out=tuple(held_recs),
        authored=len(authored),
        per_role={
            "trap": (per_trap_train, per_trap_held),
            "guard": (per_guard_train, per_guard_held),
        },
    )


def records_from_pack(
    pack: Path,
    case_pack: CasePack,
    roles: Mapping[str, Role],
    *,
    origin: Origin = "authored",
    split: Split = "train",
) -> list[CaseRecord]:
    records: list[CaseRecord] = []
    for case in case_pack.cases:
        if case.status != "pinned" and origin == "authored":
            continue
        role = roles.get(case.id, "guard")
        family = case.id if origin == "authored" else case.id.split("-v")[0].split("-h-")[0]
        records.append(
            CaseRecord(
                id=case.id,
                skill=case_pack.skill,
                role=role,
                origin=origin,
                family=family,
                split=split,
                case=case,
                files=_case_files(pack, case),
            )
        )
    return records


def load_authored_records(
    pack: Path,
    roles: Mapping[str, Role],
) -> tuple[list[CaseRecord], object]:
    raw, norm = load_source_cases(pack)
    pack_obj = load_case_pack(pack)
    if pack_obj is None:
        raise SkillGateError("Missing case pack.", exit_code=2)
    records = records_from_pack(pack, pack_obj, roles, origin="authored")
    authored = [r for r in records if r.origin == "authored"]
    return authored, norm
