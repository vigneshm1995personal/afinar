"""Ladder-specific report fields, JSON blocks, and markdown sections."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from skillgate_ai.optimize.confidence import (
    NOISE_K,
    CaseConfidence,
    NoiseBar,
    RangeStats,
    TargetCase,
    all_not_worse,
    case_confidence,
)
from skillgate_ai.usage.model import LOCAL_COST_LABEL, SUBSCRIPTION_COST_LABEL


def _f(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) else 0.0


def _rnd(value: float | int | None) -> float | int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    return round(float(value), 4)


def _range_stats_dict(st: RangeStats) -> dict[str, object]:
    return {
        "n": st.n,
        "min": _rnd(st.min),
        "mean": _rnd(st.mean),
        "max": _rnd(st.max),
        "range": _rnd(st.range),
        "sd": _rnd(st.sd),
    }


def _noise_bar_dict(bar: NoiseBar) -> dict[str, object]:
    return {
        "k": bar.k,
        "n": bar.n,
        "cases": bar.cases,
        "df": bar.df,
        "sigma": _rnd(bar.sigma),
        "sigma_source": bar.sigma_source,
        "margin_mean": _rnd(bar.margin_mean),
        "margin_floor": _rnd(bar.margin_floor),
    }


def _case_conf_dict(cc: CaseConfidence) -> dict[str, object]:
    per_key = {
        k: {
            "min": _rnd(ks.min),
            "mean": _rnd(ks.mean),
            "max": _rnd(ks.max),
            "range": _rnd(ks.range),
            "sd": _rnd(ks.sd),
        }
        for k, ks in cc.per_key.items()
    }
    return {
        "n": cc.stats.n,
        "min": _rnd(cc.stats.min),
        "mean": _rnd(cc.stats.mean),
        "max": _rnd(cc.stats.max),
        "range": _rnd(cc.stats.range),
        "sd": _rnd(cc.stats.sd),
        "pass_rate": _rnd(cc.pass_rate),
        "source": cc.source,
        "per_key": per_key,
        "worst_run_index": cc.worst_run_index,
        "worst_rationale": list(cc.worst_rationale),
    }


def _final_primary_conf(state) -> dict[str, CaseConfidence] | None:
    after = list(getattr(state, "after_runs", None) or [])
    if not after:
        return None
    return case_confidence(after)


def build_confidence_block(state: Any) -> dict[str, object]:
    cfg = state.cfg
    n = state.runs.effective
    bars = getattr(state, "bars", {}) or {}
    ref_p = (getattr(state, "ref_conf", {}) or {}).get("primary", {})
    ref_s = (getattr(state, "ref_conf", {}) or {}).get("second", {})
    final_p = _final_primary_conf(state)
    targets: list[TargetCase] = getattr(state, "confidence_targets", []) or []
    cases_out: list[dict[str, object]] = []
    for rec in state.all_records:
        if rec.origin != "authored":
            continue
        cid = rec.id
        role = "primary"
        cases_out.append(
            {
                "id": cid,
                "kind": cfg.kinds.get(cid, rec.kind if hasattr(rec, "kind") else "normal"),
                "split": rec.split,
                "role": role,
                "reference": _case_conf_dict(ref_p[cid]) if cid in ref_p else None,
                "final": _case_conf_dict(final_p[cid]) if final_p and cid in final_p else None,
                "reference_second": _case_conf_dict(ref_s[cid])
                if rec.split == "held_out" and cid in ref_s
                else None,
            }
        )
    margins = {}
    for key in ("train", "held_out_primary", "held_out_second"):
        bar = bars.get(key)
        if isinstance(bar, NoiseBar):
            margins[key] = _noise_bar_dict(bar)
    return {
        "k": NOISE_K,
        "n": n,
        "statistic": "pooled_within_case_sd",
        "margins": margins,
        "cases": cases_out,
        "targets": [
            {
                "case_id": t.case_id,
                "rank": t.rank,
                "kind": t.kind,
                "min": _rnd(t.conf.stats.min),
                "mean": _rnd(t.conf.stats.mean),
                "max": _rnd(t.conf.stats.max),
                "range": _rnd(t.conf.stats.range),
                "sd": _rnd(t.conf.stats.sd),
            }
            for t in targets
        ],
    }


def _avg_stats(confs: Sequence[CaseConfidence]) -> dict[str, float]:
    if not confs:
        return {"min": 0.0, "mean": 0.0, "max": 0.0, "range": 0.0, "pass_rate": 0.0}
    return {
        "min": sum(c.stats.min for c in confs) / len(confs),
        "mean": sum(c.stats.mean for c in confs) / len(confs),
        "max": sum(c.stats.max for c in confs) / len(confs),
        "range": sum(c.stats.range for c in confs) / len(confs),
        "pass_rate": sum(c.pass_rate for c in confs) / len(confs),
    }


def _pooled_pass_rate(runs: Sequence[Any], case_ids: Sequence[str]) -> float:
    subset = [r for r in runs if r.case_id in case_ids]
    if not subset:
        return 0.0
    passed = sum(1 for r in subset if r.passed and not r.errored)
    return passed / len(subset)


def build_model_row_summary(
    state: Any, runs: Sequence[Any], *, kinds: Sequence[str] | None = None
) -> dict[str, object]:
    kinds = list(kinds or ["normal", "edge", "failure"])
    conf = case_confidence(runs)
    out: dict[str, object] = {}
    for split in ("train", "held_out"):
        split_ids = [r.id for r in state.all_records if r.origin == "authored" and r.split == split]
        bucket: dict[str, object] = {}
        for kind in kinds:
            ids = [i for i in split_ids if state.cfg.kinds.get(i, "normal") == kind]
            sub = [conf[i] for i in ids if i in conf]
            st = _avg_stats(sub)
            bucket[kind] = {
                "cases": len(ids),
                "min": _rnd(st["min"]),
                "mean": _rnd(st["mean"]),
                "max": _rnd(st["max"]),
                "range": _rnd(st["range"]),
                "pass_rate": _rnd(_pooled_pass_rate(runs, ids)),
            }
        all_ids = split_ids
        sub_all = [conf[i] for i in all_ids if i in conf]
        st_all = _avg_stats(sub_all)
        bucket["all"] = {
            "cases": len(all_ids),
            "min": _rnd(st_all["min"]),
            "mean": _rnd(st_all["mean"]),
            "max": _rnd(st_all["max"]),
            "range": _rnd(st_all["range"]),
            "pass_rate": _rnd(_pooled_pass_rate(runs, all_ids)),
        }
        out[split] = bucket
    return out


def build_model_case_rows(
    state: Any,
    runs: Sequence[Any],
    *,
    ref_primary: Mapping[str, CaseConfidence],
    ref_second: Mapping[str, CaseConfidence],
    bar_train: NoiseBar,
    bar_held_p: NoiseBar,
    bar_held_s: NoiseBar,
) -> list[dict[str, object]]:
    cand_p = case_confidence(runs)
    cand_s = case_confidence(runs, verdict="second")
    rows: list[dict[str, object]] = []
    train_ids = [r.id for r in state.all_records if r.origin == "authored" and r.split == "train"]
    held_ids = [r.id for r in state.all_records if r.origin == "authored" and r.split == "held_out"]
    _, train_checks = all_not_worse(ref_primary, cand_p, train_ids, bar_train)
    _, held_checks = all_not_worse(
        {i: ref_primary[i] for i in held_ids if i in ref_primary},
        cand_p,
        held_ids,
        bar_held_p,
    )
    _, second_checks = all_not_worse(ref_second, cand_s, held_ids, bar_held_s)
    check_map = {str(r["case_id"]): r for r in train_checks + held_checks + second_checks}
    for rec in state.all_records:
        if rec.origin != "authored":
            continue
        cid = rec.id
        cc = cand_p.get(cid)
        if cc is None:
            continue
        chk = check_map.get(cid, {})
        rows.append(
            {
                "id": cid,
                "kind": state.cfg.kinds.get(cid, "normal"),
                "split": rec.split,
                "min": _rnd(cc.stats.min),
                "mean": _rnd(cc.stats.mean),
                "max": _rnd(cc.stats.max),
                "range": _rnd(cc.stats.range),
                "pass_rate": _rnd(cc.pass_rate),
                "not_worse": chk.get("ok", None),
                "reason": chk.get("reason", ""),
            }
        )
    return rows


def cost_label_for_pricing(pricing: Any) -> str:
    if pricing.source == "local":
        return LOCAL_COST_LABEL
    if pricing.source == "subscription":
        return SUBSCRIPTION_COST_LABEL
    return f"${pricing.per_run_usd:.4f}/run"


def percent_saved(ref_usd: float | None, run_usd: float | None) -> float | None:
    if ref_usd is None or run_usd is None or ref_usd <= 0:
        return None
    return round(100.0 * (ref_usd - run_usd) / ref_usd, 1)


def enrich_overfitting_block(state: Any, block: dict[str, object]) -> dict[str, object]:
    bars = getattr(state, "bars", {}) or {}
    margins = {}
    for key in ("train", "held_out_primary", "held_out_second"):
        bar = bars.get(key)
        if isinstance(bar, NoiseBar):
            margins[key] = _noise_bar_dict(bar)
    enriched = dict(block)
    enriched["k"] = NOISE_K
    enriched["n"] = state.runs.effective
    enriched.setdefault("margins", margins)
    raw_per = enriched.get("per_model")
    per_model = dict(cast(dict[str, object], raw_per)) if isinstance(raw_per, dict) else {}
    label = str(enriched.get("label", ""))
    if label:
        per_model[label] = {
            "verdict": enriched.get("verdict"),
            "reasons": list(cast(list[object], enriched.get("reasons"))) if isinstance(enriched.get("reasons"), list) else [],
        }
    enriched["per_model"] = per_model
    enriched.pop("label", None)
    return enriched


def apply_ladder_report_json(report: dict[str, object], state: Any, *, goal: str) -> None:
    if goal != "ladder":
        return
    report["confidence"] = build_confidence_block(state)
    lad = getattr(state, "ladder", None)
    if isinstance(lad, dict):
        report["ladder"] = lad
        models = report.get("models")
        if isinstance(models, dict):
            models["recommended_model"] = lad.get("recommended")
    of = getattr(state, "overfitting", None)
    if isinstance(of, dict):
        report["overfitting"] = enrich_overfitting_block(state, of)


def fmt_pct(rate: float) -> str:
    return f"{rate * 100:.0f}%"


def fmt_models(models: Mapping[str, Any] | None) -> list[str]:
    if not models:
        return ["(none)"]
    lines: list[str] = []
    for key, val in models.items():
        if isinstance(val, dict):
            parts = ", ".join(f"{k}={v}" for k, v in val.items())
            lines.append(f"- **{key}:** {parts}")
        else:
            lines.append(f"- **{key}:** {val}")
    return lines


def _md_table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(c) for c in row) + " |")
    return lines


def ladder_report_md_lines(report: Mapping[str, Any]) -> list[str]:
    lad = report.get("ladder")
    if not isinstance(lad, dict):
        return []
    lines: list[str] = ["## Fix then cheapen (ladder)"]
    rec = lad.get("recommended", "")
    ref = lad.get("reference") if isinstance(lad.get("reference"), dict) else {}
    pct = lad.get("percent_saved")
    ref_label = ref.get("label", "") if isinstance(ref, dict) else ""
    if pct is not None:
        lines.append(f"Recommended: {rec} (saves {pct}% vs {ref_label})")
    else:
        lines.append(f"Recommended: {rec} (not metered)")
    lines.append("")
    model_rows = lad.get("models") or []
    table_rows: list[list[object]] = []
    for mrow in model_rows:
        if not isinstance(mrow, dict):
            continue
        label = mrow.get("model", "")
        status = mrow.get("status", "")
        cpr = mrow.get("cost_per_run_usd", "")
        saved = mrow.get("percent_saved", "")
        summary_obj = mrow.get("summary")
        summary = (
            cast(dict[str, object], summary_obj) if isinstance(summary_obj, dict) else {}
        )
        for split, kinds in summary.items():
            if not isinstance(kinds, dict):
                continue
            for kind, stats in kinds.items():
                if not isinstance(stats, dict):
                    continue
                table_rows.append(
                    [
                        label,
                        status,
                        split,
                        kind,
                        stats.get("min", ""),
                        stats.get("mean", ""),
                        stats.get("max", ""),
                        stats.get("range", ""),
                        stats.get("pass_rate", ""),
                        cpr,
                        saved if saved != "" else "",
                    ]
                )
    if table_rows:
        lines.extend(
            _md_table(
                [
                    "Model",
                    "Status",
                    "Split",
                    "Kind",
                    "Min",
                    "Mean",
                    "Max",
                    "Range",
                    "Pass rate",
                    "$/run",
                    "Saved",
                ],
                table_rows,
            )
        )
        lines.append("")

    conf = report.get("confidence")
    if isinstance(conf, dict) and isinstance(conf.get("cases"), list):
        lines.append("## Case confidence")
        cc_rows: list[list[object]] = []
        for row in conf["cases"]:
            if not isinstance(row, dict):
                continue
            refc_obj = row.get("reference")
            fin_obj = row.get("final")
            refc = cast(dict[str, object], refc_obj) if isinstance(refc_obj, dict) else {}
            fin = cast(dict[str, object], fin_obj) if isinstance(fin_obj, dict) else {}
            cc_rows.append(
                [
                    row.get("id", ""),
                    row.get("kind", ""),
                    row.get("split", ""),
                    refc.get("min", ""),
                    refc.get("mean", ""),
                    refc.get("max", ""),
                    refc.get("range", ""),
                    fin.get("min", ""),
                    fin.get("mean", ""),
                    fin.get("max", ""),
                    fin.get("range", ""),
                ]
            )
        if cc_rows:
            lines.extend(
                _md_table(
                    [
                        "Case",
                        "Kind",
                        "Split",
                        "Ref min",
                        "Ref mean",
                        "Ref max",
                        "Ref range",
                        "Final min",
                        "Final mean",
                        "Final max",
                        "Final range",
                    ],
                    cc_rows,
                )
            )
            lines.append("")

    ov = report.get("overfitting")
    if isinstance(ov, dict):
        verdict = ov.get("verdict", "")
        lines.append(f"## Overfitting check: {verdict}")
        for r in ov.get("reasons") or []:
            lines.append(f"- {r}")
        margins_obj = ov.get("margins")
        margins = cast(dict[str, object], margins_obj) if isinstance(margins_obj, dict) else {}
        train_raw = margins.get("train")
        train_m = cast(dict[str, object], train_raw) if isinstance(train_raw, dict) else {}
        lines.append(
            "k={k}, N={n}, margin mean={mm:.3f}, floor={mf:.3f} (train)".format(
                k=ov.get("k", ""),
                n=ov.get("n", ""),
                mm=_f(train_m.get("margin_mean")),
                mf=_f(train_m.get("margin_floor")),
            )
        )
        gap = ov.get("generalization_gap")
        if isinstance(gap, dict):
            gap_rows: list[list[object]] = []
            for kind, g in gap.items():
                if not isinstance(g, dict):
                    continue
                gap_rows.append(
                    [
                        kind,
                        g.get("train_gain_mean", ""),
                        g.get("train_gain_floor", ""),
                        g.get("held_out_gain_mean", ""),
                        g.get("held_out_gain_floor", ""),
                        g.get("verdict", ""),
                    ]
                )
            if gap_rows:
                lines.extend(
                    _md_table(
                        [
                            "Kind",
                            "Train Δmean",
                            "Train Δfloor",
                            "Held-out Δmean",
                            "Held-out Δfloor",
                            "Verdict",
                        ],
                        gap_rows,
                    )
                )
        leak_obj = ov.get("leakage")
        leak = cast(dict[str, object], leak_obj) if isinstance(leak_obj, dict) else {}
        hits_obj = leak.get("hits")
        hits = cast(list[object], hits_obj) if isinstance(hits_obj, list) else []
        lines.append(f"Leakage: {leak.get('verdict', '')} ({len(hits)} hits)")
        fresh_obj = ov.get("fresh_rerun")
        fresh = cast(dict[str, object], fresh_obj) if isinstance(fresh_obj, dict) else {}
        lines.append(f"Fresh re-run: {fresh.get('verdict', '')}")
        lines.append("")
    return lines
