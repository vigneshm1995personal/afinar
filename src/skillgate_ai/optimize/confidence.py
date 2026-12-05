"""Pure confidence stats for the ladder optimizer goal."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from skillgate_ai.judge_bank import (
    CHECK_CELL_ORDER,
    PASS_LOCK,
    canonical_choice,
    extract_confidence,
    extract_reason,
)

ConfidenceSource = Literal["jev", "binary", "mixed"]
KIND_RANK: Mapping[str, int] = {"failure": 0, "edge": 1, "normal": 2}
NOISE_K: float = 2.0
TOP_TARGETS: int = 3
_SD_EPSILON: float = 1e-12
Verdict2 = Literal["primary", "second"]
GapVerdict = Literal["PASS", "WARN", "FAIL"]


class ConfidenceRun(Protocol):
    case_id: str
    run_index: int
    passed: bool
    errored: bool
    confidence_score: float
    confidence_source: str
    key_scores: Sequence[Mapping[str, Any]]
    judge_reasons: Sequence[str]
    second: Any | None


def key_scores_from_judge(judge: Mapping[str, object]) -> tuple[dict[str, object], ...]:
    answers = judge.get("answers")
    if not isinstance(answers, Mapping):
        return ()
    rows: list[dict[str, object]] = []
    for key in CHECK_CELL_ORDER:
        if key not in answers:
            continue
        answer = answers[key]
        if not isinstance(answer, Mapping):
            continue
        choice = answer.get("choice")
        choice_s = str(choice) if choice is not None else ""
        passed = (canonical_choice(key, choice_s) or "").lower() in PASS_LOCK[key]
        conf = extract_confidence(answer)
        if conf is None:
            p = 1.0 if passed else 0.0
        else:
            p = float(conf) if passed else 1.0 - float(conf)
            p = max(0.0, min(1.0, p))
        rows.append(
            {
                "key": key,
                "choice": choice_s,
                "passed": passed,
                "confidence": conf,
                "p": p,
                "reason": extract_reason(answer) or "",
            }
        )
    return tuple(rows)


def run_score(
    passed: bool, errored: bool, key_scores: Sequence[Mapping[Any, Any]]
) -> tuple[float, ConfidenceSource]:
    if errored:
        return 0.0, "binary"
    if not key_scores:
        return (1.0 if passed else 0.0), "binary"
    if not passed:
        has_jev = any(ks.get("confidence") is not None for ks in key_scores)
        if has_jev and any(ks.get("confidence") is None for ks in key_scores):
            src: ConfidenceSource = "mixed"
        elif has_jev:
            src = "jev"
        else:
            src = "binary"
        return 0.0, src
    ps = [float(ks["p"]) for ks in key_scores]
    mean_p = sum(ps) / len(ps)
    has_jev = any(ks.get("confidence") is not None for ks in key_scores)
    if has_jev and any(ks.get("confidence") is None for ks in key_scores):
        source: ConfidenceSource = "mixed"
    elif has_jev:
        source = "jev"
    else:
        source = "binary"
    return mean_p, source


def second_score(run: ConfidenceRun) -> float:
    second = run.second
    if second is None:
        return 0.0
    if second.passed and not second.errored:
        return 1.0
    return 0.0


@dataclass(frozen=True)
class RangeStats:
    n: int
    min: float
    mean: float
    max: float
    range: float
    sd: float


def range_stats(values: Sequence[float]) -> RangeStats:
    if not values:
        return RangeStats(0, 0.0, 0.0, 0.0, 0.0, 0.0)
    n = len(values)
    mn = min(values)
    mx = max(values)
    mean = sum(values) / n
    rng = mx - mn
    if n < 2:
        sd = 0.0
    else:
        var = sum((v - mean) ** 2 for v in values) / (n - 1)
        sd = math.sqrt(var)
        if sd < _SD_EPSILON:
            sd = 0.0
    return RangeStats(n=n, min=mn, mean=mean, max=mx, range=rng, sd=sd)


def _run_passed(run: ConfidenceRun, *, verdict: Verdict2) -> bool:
    if verdict == "second":
        if run.second is None:
            return False
        return bool(run.second.passed and not run.second.errored)
    return bool(run.passed and not run.errored)


@dataclass(frozen=True)
class CaseConfidence:
    case_id: str
    stats: RangeStats
    per_key: Mapping[str, RangeStats]
    pass_rate: float
    all_passed: bool
    any_failed: bool
    source: ConfidenceSource
    worst_run_index: int
    worst_rationale: tuple[str, ...]


def case_confidence(
    runs: Sequence[ConfidenceRun], *, verdict: Verdict2 = "primary"
) -> dict[str, CaseConfidence]:
    by_case: dict[str, list[ConfidenceRun]] = {}
    for run in runs:
        by_case.setdefault(run.case_id, []).append(run)

    out: dict[str, CaseConfidence] = {}
    for case_id, case_runs in by_case.items():
        case_runs = sorted(case_runs, key=lambda r: r.run_index)
        if verdict == "second":
            values = [second_score(r) for r in case_runs]
            per_key: dict[str, RangeStats] = {}
        else:
            values = [float(r.confidence_score) for r in case_runs]
            key_values: dict[str, list[float]] = {}
            for r in case_runs:
                for ks in r.key_scores:
                    key = str(ks.get("key", ""))
                    if not key:
                        continue
                    key_values.setdefault(key, []).append(float(ks.get("p", 0.0)))
            per_key = {k: range_stats(vs) for k, vs in key_values.items()}

        stats = range_stats(values)
        passed_n = sum(1 for r in case_runs if _run_passed(r, verdict=verdict))
        pass_rate = passed_n / len(case_runs) if case_runs else 0.0
        if verdict == "primary":
            sources = {str(r.confidence_source) for r in case_runs}
        else:
            sources = {"binary"}
        if sources == {"jev"}:
            src: ConfidenceSource = "jev"
        elif sources == {"binary"}:
            src = "binary"
        else:
            src = "mixed"

        worst_i = 0
        worst_val = values[0] if values else 0.0
        for i, (r, v) in enumerate(zip(case_runs, values, strict=False)):
            if v < worst_val or (v == worst_val and r.run_index < case_runs[worst_i].run_index):
                worst_val = v
                worst_i = i
        worst_run = case_runs[worst_i]

        worst_rationale: tuple[str, ...] = ()
        if verdict == "second":
            if worst_run.second is not None and worst_run.second.reason:
                worst_rationale = (worst_run.second.reason,)
        else:
            low_keys = sorted(
                (ks for ks in worst_run.key_scores if float(ks.get("p", 1.0)) < 1.0),
                key=lambda ks: float(ks.get("p", 0.0)),
            )
            lines = []
            for ks in low_keys:
                conf = ks.get("confidence")
                conf_s = f"{float(conf):.2f}" if conf is not None else "?"
                key_id = ks.get("key")
                choice = ks.get("choice")
                reason = ks.get("reason", "")
                lines.append(f"{key_id}: {choice} ({conf_s}) — {reason}")
            if lines:
                worst_rationale = tuple(lines)
            elif worst_run.judge_reasons:
                worst_rationale = tuple(worst_run.judge_reasons)

        out[case_id] = CaseConfidence(
            case_id=case_id,
            stats=stats,
            per_key=per_key,
            pass_rate=pass_rate,
            all_passed=pass_rate == 1.0,
            any_failed=pass_rate < 1.0,
            source=src,
            worst_run_index=worst_run.run_index,
            worst_rationale=worst_rationale,
        )
    return out


@dataclass(frozen=True)
class NoiseBar:
    k: float
    n: int
    cases: int
    df: int
    sigma: float
    sigma_source: Literal["pooled_run_sd", "pooled_key_sd", "quantization"]
    margin_mean: float
    margin_floor: float


def _pooled_sd(pairs: Sequence[tuple[int, float]]) -> tuple[float, int]:
    df = 0
    num = 0.0
    for n_i, sd_i in pairs:
        if n_i < 2 or sd_i <= 0.0:
            continue
        df += n_i - 1
        num += (n_i - 1) * (sd_i**2)
    if df == 0:
        return 0.0, 0
    return math.sqrt(num / df), df


def noise_bar(ref: Mapping[str, CaseConfidence], *, n: int, k: float = NOISE_K) -> NoiseBar:
    run_pairs = [(c.stats.n, c.stats.sd) for c in ref.values()]
    sigma, df = _pooled_sd(run_pairs)
    sigma_source: Literal["pooled_run_sd", "pooled_key_sd", "quantization"] = "pooled_run_sd"
    if df == 0 or sigma <= 0.0:
        key_pairs: list[tuple[int, float]] = []
        for c in ref.values():
            for ks in c.per_key.values():
                key_pairs.append((ks.n, ks.sd))
        sigma, df = _pooled_sd(key_pairs)
        sigma_source = "pooled_key_sd"
    if df == 0 or sigma <= 0.0:
        sigma = 1.0 / max(n, 1)
        df = 0
        sigma_source = "quantization"
    margin_mean = k * sigma * math.sqrt(2 / max(n, 1))
    margin_floor = k * sigma * math.sqrt(2)
    return NoiseBar(
        k=k,
        n=n,
        cases=len(ref),
        df=df,
        sigma=sigma,
        sigma_source=sigma_source,
        margin_mean=margin_mean,
        margin_floor=margin_floor,
    )


def agg_margin(margin: float, cases: int) -> float:
    return margin / math.sqrt(max(cases, 1))


@dataclass(frozen=True)
class Decision:
    accepted: bool
    reason: str
    detail: Mapping[str, object]


def case_not_worse(
    ref: CaseConfidence, cand: CaseConfidence | None, bar: NoiseBar
) -> tuple[bool, str]:
    if cand is None:
        return False, "missing"
    if ref.all_passed and cand.any_failed:
        return False, "binary_fail"
    if cand.stats.mean < ref.stats.mean - bar.margin_mean:
        return False, "mean_drop"
    if cand.stats.min < ref.stats.min - bar.margin_floor:
        return False, "floor_drop"
    return True, "ok"


def all_not_worse(
    ref: Mapping[str, CaseConfidence],
    cand: Mapping[str, CaseConfidence],
    ids: Sequence[str],
    bar: NoiseBar,
) -> tuple[bool, list[dict[str, object]]]:
    rows: list[dict[str, object]] = []
    ok_all = True
    for case_id in ids:
        r = ref.get(case_id)
        c = cand.get(case_id)
        if r is None:
            continue
        ok, reason = case_not_worse(r, c, bar)
        if not ok:
            ok_all = False
        rows.append(
            {
                "case_id": case_id,
                "ok": ok,
                "reason": reason,
                "ref_min": r.stats.min,
                "ref_mean": r.stats.mean,
                "cand_min": c.stats.min if c else None,
                "cand_mean": c.stats.mean if c else None,
            }
        )
    return ok_all, rows


def edit_decision(
    ref: Mapping[str, CaseConfidence],
    cand: Mapping[str, CaseConfidence],
    ids: Sequence[str],
    bar: NoiseBar,
) -> Decision:
    c = len(ids)
    ref_mins = [ref[i].stats.min for i in ids if i in ref]
    cand_mins = [cand[i].stats.min for i in ids if i in cand]
    ref_ranges = [ref[i].stats.range for i in ids if i in ref]
    cand_ranges = [cand[i].stats.range for i in ids if i in cand]
    ref_means = [ref[i].stats.mean for i in ids if i in ref]
    cand_means = [cand[i].stats.mean for i in ids if i in cand]
    floor_gain = (sum(cand_mins) / len(cand_mins) if cand_mins else 0) - (
        sum(ref_mins) / len(ref_mins) if ref_mins else 0
    )
    range_narrow = (sum(ref_ranges) / len(ref_ranges) if ref_ranges else 0) - (
        sum(cand_ranges) / len(cand_ranges) if cand_ranges else 0
    )
    mean_delta = (sum(cand_means) / len(cand_means) if cand_means else 0) - (
        sum(ref_means) / len(ref_means) if ref_means else 0
    )
    mf = agg_margin(bar.margin_floor, c)
    mm = agg_margin(bar.margin_mean, c)
    detail: dict[str, object] = {
        "floor_gain": floor_gain,
        "range_narrow": range_narrow,
        "mean_delta": mean_delta,
        "margin_floor": mf,
        "margin_mean": mm,
    }
    if mean_delta < -mm:
        return Decision(False, "mean_drop", detail)
    gain_bar = min(mf, mm)
    if floor_gain > gain_bar or range_narrow > gain_bar:
        return Decision(True, "ok", detail)
    if mean_delta < 0:
        return Decision(False, "mean_drop", detail)
    return Decision(False, "no_floor_or_range_gain", detail)


@dataclass(frozen=True)
class TargetCase:
    case_id: str
    kind: str
    rank: int
    conf: CaseConfidence


def rank_targets(conf: Mapping[str, CaseConfidence], kinds: Mapping[str, str]) -> list[TargetCase]:
    items = [(cid, cc) for cid, cc in conf.items() if cc.stats.min < 1.0 - 1e-9]
    items.sort(
        key=lambda x: (
            round(x[1].stats.min, 6),
            -round(x[1].stats.range, 6),
            round(x[1].stats.mean, 6),
            KIND_RANK.get(kinds.get(x[0], "normal"), 2),
            x[0],
        )
    )
    return [
        TargetCase(case_id=cid, kind=kinds.get(cid, "normal"), rank=i + 1, conf=cc)
        for i, (cid, cc) in enumerate(items)
    ]


def _metric_margin(bar: NoiseBar, metric: str) -> float:
    return bar.margin_mean if metric == "mean" else bar.margin_floor


def _avg_metric(conf: Mapping[str, CaseConfidence], ids: Sequence[str], metric: str) -> float:
    vals = [conf[i].stats.mean if metric == "mean" else conf[i].stats.min for i in ids if i in conf]
    return sum(vals) / len(vals) if vals else 0.0


def kind_gap(
    train_ref: Mapping[str, CaseConfidence],
    train_new: Mapping[str, CaseConfidence],
    held_ref: Mapping[str, CaseConfidence],
    held_new: Mapping[str, CaseConfidence],
    train_ids: Sequence[str],
    held_ids: Sequence[str],
    train_bar: NoiseBar,
    held_bar: NoiseBar,
) -> dict[str, object]:
    if not held_ids:
        return {
            "train_gain_mean": 0.0,
            "train_gain_floor": 0.0,
            "held_out_gain_mean": 0.0,
            "held_out_gain_floor": 0.0,
            "gap_mean": 0.0,
            "gap_floor": 0.0,
            "margin_mean": 0.0,
            "margin_floor": 0.0,
            "verdict": "PASS",
            "reasons": ["no held-out cases"],
        }

    reasons: list[str] = []
    metric_verdicts: list[GapVerdict] = []
    result: dict[str, object] = {}

    for metric in ("mean", "floor"):
        train_gain = _avg_metric(train_new, train_ids, metric) - _avg_metric(
            train_ref, train_ids, metric
        )
        held_gain = _avg_metric(held_new, held_ids, metric) - _avg_metric(
            held_ref, held_ids, metric
        )
        mt = agg_margin(_metric_margin(train_bar, metric), len(train_ids))
        mh = agg_margin(_metric_margin(held_bar, metric), len(held_ids))
        gap = train_gain - held_gain
        mg = math.sqrt(mt**2 + mh**2)
        result[f"train_gain_{metric}"] = train_gain
        result[f"held_out_gain_{metric}"] = held_gain
        result[f"gap_{metric}"] = gap
        if held_gain < -mh:
            metric_verdicts.append("FAIL")
            reasons.append(f"{metric}: held-out worse")
        elif train_gain > mt and held_gain <= 0:
            metric_verdicts.append("FAIL")
            reasons.append(f"{metric}: train-only gain")
        elif gap > mg and held_gain > mh:
            metric_verdicts.append("WARN")
            reasons.append(f"{metric}: gap warn")
        else:
            metric_verdicts.append("PASS")

    result["margin_mean"] = math.sqrt(
        agg_margin(train_bar.margin_mean, len(train_ids)) ** 2
        + agg_margin(held_bar.margin_mean, len(held_ids)) ** 2
    )
    result["margin_floor"] = math.sqrt(
        agg_margin(train_bar.margin_floor, len(train_ids)) ** 2
        + agg_margin(held_bar.margin_floor, len(held_ids)) ** 2
    )
    result["verdict"] = worst(metric_verdicts)
    result["reasons"] = reasons
    return result


def worst(verdicts: Iterable[GapVerdict]) -> GapVerdict:
    order = {"PASS": 0, "WARN": 1, "FAIL": 2}
    best: GapVerdict = "PASS"
    for v in verdicts:
        if order[v] > order[best]:
            best = v
    return best
