"""Build confirm, final, and round variants for the optimize vault."""

from __future__ import annotations

from collections.abc import Sequence

from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import OptimizeConfig
from skillgate_ai.optimize.variants import make_variant, round_seed, validate_variant


def _unique_train_families(train: Sequence[CaseRecord]) -> list[CaseRecord]:
    seen: set[str] = set()
    out: list[CaseRecord] = []
    for rec in train:
        if rec.family in seen:
            continue
        seen.add(rec.family)
        out.append(rec)
    return out


def _trap_families(train: Sequence[CaseRecord]) -> list[CaseRecord]:
    seen: set[str] = set()
    out: list[CaseRecord] = []
    for rec in train:
        if rec.role != "trap" or rec.family in seen:
            continue
        seen.add(rec.family)
        out.append(rec)
    return out


def build_final_variants(train: Sequence[CaseRecord], cfg: OptimizeConfig) -> list[CaseRecord]:
    families = _unique_train_families(train)
    out: list[CaseRecord] = []
    for rec in families:
        seed = round_seed(cfg.seed, 0, "final")
        new_id = f"{rec.family}-final"
        try:
            var = make_variant(
                rec,
                seed=seed,
                pool="vault",
                equivalents=cfg.place_equivalents,
                origin="final",
                new_id=new_id,
            )
            from skillgate_ai.optimize.variants import build_variant_map

            vmap = build_variant_map(
                rec, seed=seed, pool="vault", equivalents=cfg.place_equivalents
            )
            validate_variant(rec, var, vmap)
            out.append(var)
        except ValueError:
            continue
    return out


def build_confirm_variants(
    train: Sequence[CaseRecord], cfg: OptimizeConfig, *, round_no: int
) -> list[CaseRecord]:
    sources = _unique_train_families(train) if cfg.goal == "cost" else _trap_families(train)
    out: list[CaseRecord] = []
    for rec in sources:
        seed = round_seed(cfg.seed, round_no, "confirm")
        new_id = f"{rec.family}-c{round_no}"
        try:
            var = make_variant(
                rec,
                seed=seed,
                pool="vault",
                equivalents=cfg.place_equivalents,
                origin="confirm",
                new_id=new_id,
            )
            from skillgate_ai.optimize.variants import build_variant_map

            vmap = build_variant_map(
                rec, seed=seed, pool="vault", equivalents=cfg.place_equivalents
            )
            validate_variant(rec, var, vmap)
            out.append(var)
        except ValueError:
            continue
    return out


def build_round_variants(
    train: Sequence[CaseRecord], cfg: OptimizeConfig, *, round_no: int
) -> list[CaseRecord]:
    families = _unique_train_families(train)
    out: list[CaseRecord] = []
    for rec in families:
        seed = round_seed(cfg.seed, round_no, "round")
        new_id = f"{rec.family}-r{round_no}"
        try:
            var = make_variant(
                rec,
                seed=seed,
                pool="train",
                equivalents=cfg.place_equivalents,
                origin="round",
                new_id=new_id,
            )
            from skillgate_ai.optimize.variants import build_variant_map

            vmap = build_variant_map(
                rec, seed=seed, pool="train", equivalents=cfg.place_equivalents
            )
            validate_variant(rec, var, vmap)
            out.append(var)
        except ValueError:
            continue
    return out
