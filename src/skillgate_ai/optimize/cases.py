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
from skillgate_ai.optimize.config import CaseKind, Role
from skillgate_ai.optimize.pack_prep import _case_files, load_source_cases

Origin = Literal["authored", "round", "confirm", "final", "sibling"]
Split = Literal["train", "held_out", "vault", "sibling"]

KIND_COVERAGE_HINT = (
    "Give every authored case a kind under kinds: in evals/optimize.yaml "
    "(normal, edge or failure), with at least two cases of each kind. "
    "A failure case feeds bad input that the skill must flag and refuse to compute."
)

ROLE_COVERAGE_HINT = (
    "Use --trap and --guard or evals/optimize.yaml so each role has "
    "at least two cases and can appear in both train and held-out."
)

_KIND_ORDER: tuple[CaseKind, ...] = ("failure", "edge", "normal")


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
    kind: CaseKind | None = None


@dataclass(frozen=True)
class SplitResult:
    train: tuple[CaseRecord, ...]
    held_out: tuple[CaseRecord, ...]
    authored: int
    per_role: Mapping[Role, tuple[int, int]]
    per_kind: Mapping[CaseKind, tuple[int, int]]
    floor_added: tuple[str, ...]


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
    kind_counts = {k: 0 for k in _KIND_ORDER}
    for rec in authored:
        if rec.kind in kind_counts:
            kind_counts[rec.kind] += 1
    if any(kind_counts[k] < 2 for k in _KIND_ORDER):
        raise SkillGateError(
            "Each case kind needs at least two authored cases so it can appear in both "
            f"train and held-out. Have: normal {kind_counts['normal']}, "
            f"edge {kind_counts['edge']}, failure {kind_counts['failure']}.",
            hint=KIND_COVERAGE_HINT,
            exit_code=2,
        )


def check_kind_split(split: SplitResult) -> None:
    missing_train: list[str] = []
    missing_held: list[str] = []
    for kind in ("normal", "edge", "failure"):
        counts = split.per_kind.get(kind, (0, 0))
        if counts[0] < 1:
            missing_train.append(kind)
        if counts[1] < 1:
            missing_held.append(kind)
    if missing_train or missing_held:
        mt = ", ".join(missing_train) if missing_train else "none"
        mh = ", ".join(missing_held) if missing_held else "none"
        raise SkillGateError(
            "Each case kind must appear in both train and held-out. "
            f"Missing from train: {mt}. Missing from held-out: {mh}.",
            hint=KIND_COVERAGE_HINT,
            exit_code=2,
        )


def _missing_kind_sides(
    authored: Sequence[CaseRecord], held_ids: set[str]
) -> tuple[list[str], list[str]]:
    missing_train: list[str] = []
    missing_held: list[str] = []
    for kind in ("normal", "edge", "failure"):
        n_train = sum(1 for r in authored if r.kind == kind and r.id not in held_ids)
        n_held = sum(1 for r in authored if r.kind == kind and r.id in held_ids)
        if n_train < 1:
            missing_train.append(kind)
        if n_held < 1:
            missing_held.append(kind)
    return missing_train, missing_held


def _split_coverage_error(authored: Sequence[CaseRecord], held_ids: set[str]) -> SkillGateError:
    missing_train, missing_held = _missing_kind_sides(authored, held_ids)
    mt = ", ".join(missing_train) if missing_train else "none"
    mh = ", ".join(missing_held) if missing_held else "none"
    return SkillGateError(
        "Each case kind must appear in both train and held-out. "
        f"Missing from train: {mt}. Missing from held-out: {mh}.",
        hint=KIND_COVERAGE_HINT,
        exit_code=2,
    )


def _missing_role_sides(
    authored: Sequence[CaseRecord], held_ids: set[str]
) -> tuple[list[str], list[str]]:
    missing_train: list[str] = []
    missing_held: list[str] = []
    for role in ("trap", "guard"):
        n_train = sum(1 for r in authored if r.role == role and r.id not in held_ids)
        n_held = sum(1 for r in authored if r.role == role and r.id in held_ids)
        if n_train < 1:
            missing_train.append(role)
        if n_held < 1:
            missing_held.append(role)
    return missing_train, missing_held


def _split_role_coverage_error(
    authored: Sequence[CaseRecord], held_ids: set[str]
) -> SkillGateError:
    missing_train, missing_held = _missing_role_sides(authored, held_ids)
    mt = ", ".join(missing_train) if missing_train else "none"
    mh = ", ".join(missing_held) if missing_held else "none"
    return SkillGateError(
        "Each role must appear in both train and held-out. "
        f"Missing from train: {mt}. Missing from held-out: {mh}.",
        hint=ROLE_COVERAGE_HINT,
        exit_code=2,
    )


def split_cases(
    authored: Sequence[CaseRecord],
    *,
    holdout: float,
    seed: int,
) -> SplitResult:
    rng = random.Random(f"{seed}:split")  # noqa: S311 - deterministic split shuffle, not crypto
    by_id = {r.id: r for r in authored}
    n_role = {"trap": 0, "guard": 0}
    for r in authored:
        n_role[r.role] += 1
    h_target = {
        "trap": _clamp_holdout(n_role["trap"], holdout),
        "guard": _clamp_holdout(n_role["guard"], holdout),
    }
    held_ids: set[str] = set()
    held_role = {"trap": 0, "guard": 0}
    floor_added: list[str] = []

    for kind in _KIND_ORDER:
        pool = sorted(r.id for r in authored if r.kind == kind)
        shuffled = list(pool)
        rng.shuffle(shuffled)
        picked: str | None = None
        for cid in shuffled:
            rec = by_id[cid]
            role = rec.role
            if held_role[role] < h_target[role] and cid not in held_ids:
                picked = cid
                break
        if picked is None:
            for cid in shuffled:
                rec = by_id[cid]
                role = rec.role
                if held_role[role] < n_role[role] - 1:
                    picked = cid
                    h_target[role] += 1
                    floor_added.append(cid)
                    break
        if picked is None:
            raise _split_coverage_error(authored, held_ids)
        held_ids.add(picked)
        held_role[by_id[picked].role] += 1

    for role in ("trap", "guard"):
        pool = sorted(r.id for r in authored if r.role == role and r.id not in held_ids)
        shuffled = list(pool)
        rng.shuffle(shuffled)
        for cid in shuffled:
            if held_role[role] >= h_target[role]:
                break
            rec = by_id[cid]
            if rec.kind is None:
                continue
            train_left = sum(
                1 for r in authored if r.kind == rec.kind and r.id not in held_ids and r.id != cid
            )
            if train_left < 1:
                continue
            held_ids.add(cid)
            held_role[role] += 1
        if held_role[role] == 0:
            raise _split_role_coverage_error(authored, held_ids)

    def _with_split(rec: CaseRecord, split: Split) -> CaseRecord:
        return CaseRecord(
            id=rec.id,
            skill=rec.skill,
            role=rec.role,
            origin=rec.origin,
            family=rec.family,
            split=split,
            case=rec.case,
            files=rec.files,
            kind=rec.kind,
        )

    train_recs = tuple(_with_split(r, "train") for r in authored if r.id not in held_ids)
    held_recs = tuple(_with_split(r, "held_out") for r in authored if r.id in held_ids)
    per_kind: dict[CaseKind, tuple[int, int]] = {}
    for kind in ("normal", "edge", "failure"):
        tr = sum(1 for r in train_recs if r.kind == kind)
        ho = sum(1 for r in held_recs if r.kind == kind)
        per_kind[kind] = (tr, ho)
    result = SplitResult(
        train=train_recs,
        held_out=held_recs,
        authored=len(authored),
        per_role={
            "trap": (
                sum(1 for r in train_recs if r.role == "trap"),
                sum(1 for r in held_recs if r.role == "trap"),
            ),
            "guard": (
                sum(1 for r in train_recs if r.role == "guard"),
                sum(1 for r in held_recs if r.role == "guard"),
            ),
        },
        per_kind=per_kind,
        floor_added=tuple(floor_added),
    )
    check_kind_split(result)
    return result


def records_from_pack(
    pack: Path,
    case_pack: CasePack,
    roles: Mapping[str, Role],
    *,
    kinds: Mapping[str, CaseKind] | None = None,
    origin: Origin = "authored",
    split: Split = "train",
) -> list[CaseRecord]:
    records: list[CaseRecord] = []
    for case in case_pack.cases:
        if case.status != "pinned" and origin == "authored":
            continue
        role = roles.get(case.id, "guard")
        family = case.id if origin == "authored" else case.id.split("-v")[0].split("-h-")[0]
        kind_val: CaseKind | None = None
        if origin == "sibling":
            kind_val = None
        elif kinds:
            kind_val = kinds.get(case.id) if origin == "authored" else kinds.get(family)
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
                kind=kind_val,
            )
        )
    return records


def load_authored_records(
    pack: Path,
    roles: Mapping[str, Role],
    *,
    kinds: Mapping[str, CaseKind] | None = None,
) -> tuple[list[CaseRecord], object]:
    _raw, norm = load_source_cases(pack)
    pack_obj = load_case_pack(pack)
    if pack_obj is None:
        raise SkillGateError("Missing case pack.", exit_code=2)
    records = records_from_pack(pack, pack_obj, roles, kinds=kinds, origin="authored")
    authored = [r for r in records if r.origin == "authored"]
    return authored, norm
