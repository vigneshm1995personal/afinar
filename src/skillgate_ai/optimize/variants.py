"""Deterministic case variants."""

from __future__ import annotations

import hashlib
import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from skillgate_ai.case_pack.models import PackCase
from skillgate_ai.optimize.cases import CaseRecord, Origin, Split

_NAME_POOL = tuple(f"Name{i} Last{i}" for i in range(40))
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_RANGE_DATE = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (\d{1,2})-(\d{1,2}), (\d{4})\b"
)
_MONTHS = {
    "Jan": 1,
    "Feb": 2,
    "Mar": 3,
    "Apr": 4,
    "May": 5,
    "Jun": 6,
    "Jul": 7,
    "Aug": 8,
    "Sep": 9,
    "Oct": 10,
    "Nov": 11,
    "Dec": 12,
}


@dataclass(frozen=True)
class VariantMap:
    names: Mapping[str, str]
    places: Mapping[str, str]
    day_shift: int


def round_seed(seed: int, round_no: int, salt: str) -> str:
    return f"{seed}:{round_no}:{salt}"


def scenario_entities(rec: CaseRecord, *, skill_text: str) -> tuple[str, ...]:
    del skill_text
    found = re.findall(r"\b([A-Z][a-z]+(?: [A-Z][a-z]+)+)\b", rec.case.prompt)
    return tuple(sorted(set(found)))


def _pool_slice(pool: Literal["train", "vault"]) -> tuple[str, ...]:
    start = 0 if pool == "train" else 20
    return _NAME_POOL[start : start + 20]


def build_variant_map(
    rec: CaseRecord,
    *,
    seed: str,
    pool: Literal["train", "vault"],
    equivalents: Sequence[Sequence[str]],
) -> VariantMap:
    rng = random.Random(hashlib.sha256(seed.encode()).hexdigest())  # noqa: S311 - seeded variant RNG, not crypto
    name_pool = list(_pool_slice(pool))
    entities = scenario_entities(rec, skill_text="")
    rng.shuffle(name_pool)
    names: dict[str, str] = {}
    used: set[str] = set()
    for ent in entities:
        for pick in name_pool:
            if pick != ent and pick not in used:
                names[ent] = pick
                used.add(pick)
                break
    places: dict[str, str] = {}
    prompt = rec.case.prompt
    for group in equivalents:
        row = [str(x) for x in group]
        if len(row) < 2:
            continue
        present = [p for p in row if p in prompt]
        if not present:
            continue
        src = present[0]
        alts = [p for p in row if p != src]
        if alts:
            places[src] = rng.choice(alts)
    day_shift = (int(hashlib.sha256(f"{seed}:days".encode()).hexdigest()[:8], 16) % 10) + 1
    return VariantMap(names=names, places=places, day_shift=day_shift)


def _shift_iso(match: re.Match[str], shift: int) -> str:
    y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
    dt = date(y, m, d) + timedelta(days=shift)
    return dt.isoformat()


def _shift_range(match: re.Match[str], shift: int) -> str:
    mon, d1, d2, year = (
        match.group(1),
        int(match.group(2)),
        int(match.group(3)),
        int(match.group(4)),
    )
    mnum = _MONTHS[mon]
    nd1 = (date(year, mnum, d1) + timedelta(days=shift)).day
    nd2 = (date(year, mnum, d2) + timedelta(days=shift)).day
    return f"{mon} {nd1}-{nd2}, {year}"


def _shift_dates(text: str, shift: int) -> str:
    if shift == 0:
        return text
    out = _ISO_DATE.sub(lambda m: _shift_iso(m, shift), text)
    return _RANGE_DATE.sub(lambda m: _shift_range(m, shift), out)


def _apply_map(text: str, vmap: VariantMap) -> str:
    out = text
    for old, new in sorted(vmap.names.items(), key=lambda kv: -len(kv[0])):
        out = out.replace(old, new)
    for old, new in vmap.places.items():
        out = out.replace(old, new)
    return _shift_dates(out, vmap.day_shift)


def _inverse_map(text: str, vmap: VariantMap) -> str:
    out = _shift_dates(text, -vmap.day_shift)
    for old, new in sorted(vmap.places.items(), key=lambda kv: -len(kv[0])):
        out = out.replace(new, old)
    for old, new in sorted(vmap.names.items(), key=lambda kv: -len(kv[0])):
        out = out.replace(new, old)
    return out


def _transform_case(case: PackCase, vmap: VariantMap) -> PackCase:
    prompt = _apply_map(case.prompt, vmap)
    contains = [_apply_map(str(c), vmap) for c in (case.contains or [])]
    rubric = case.pass_rubric
    if rubric:
        rubric = _apply_map(str(rubric), vmap)
    return case.model_copy(
        update={
            "prompt": prompt,
            "contains": contains,
            "pass_rubric": rubric,
        }
    )


def _transform_files(files: Mapping[str, bytes], vmap: VariantMap) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for rel, blob in files.items():
        try:
            text = blob.decode("utf-8")
        except UnicodeDecodeError:
            out[rel] = blob
            continue
        out[rel] = _apply_map(text, vmap).encode("utf-8")
    return out


def make_variant(
    rec: CaseRecord,
    *,
    seed: str,
    pool: Literal["train", "vault"],
    equivalents: Sequence[Sequence[str]],
    origin: Origin,
    new_id: str,
) -> CaseRecord:
    vmap = build_variant_map(rec, seed=seed, pool=pool, equivalents=equivalents)
    split: Split = "vault" if origin in {"confirm", "final"} else "train"
    case = _transform_case(rec.case, vmap)
    case = case.model_copy(update={"id": new_id})
    return CaseRecord(
        id=new_id,
        skill=rec.skill,
        role=rec.role,
        origin=origin,
        family=rec.family,
        split=split,
        case=case,
        files=_transform_files(rec.files, vmap),
        kind=rec.kind,
    )


def validate_variant(parent: CaseRecord, variant: CaseRecord, vmap: VariantMap) -> None:
    if _inverse_map(variant.case.prompt, vmap) != parent.case.prompt:
        raise ValueError("prompt does not invert")
    if (
        variant.case.pass_rubric
        and parent.case.pass_rubric
        and _inverse_map(str(variant.case.pass_rubric), vmap) != str(parent.case.pass_rubric)
    ):
        raise ValueError("rubric does not invert")
