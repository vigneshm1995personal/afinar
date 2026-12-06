"""Ladder optimizer orchestration (phase 1 gates, phase 2 walk, estimates)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from skillgate_ai.optimize.ladder_walk import finish_ladder_goal, run_ladder

from skillgate_ai.optimize.confidence import (
    NOISE_K,
    CaseConfidence,
    ConfidenceRun,
    GapVerdict,
    all_not_worse,
    case_confidence,
    edit_decision,
    kind_gap,
    noise_bar,
    rank_targets,
    worst,
)
from skillgate_ai.optimize.config import OptimizeConfig
from skillgate_ai.optimize.gates import GateOutcome, ReasonCode
from skillgate_ai.optimize.ladder_config import LadderRung
from skillgate_ai.optimize.ladder_report import (
    _noise_bar_dict,
)
from skillgate_ai.optimize.models import LLMConfig
from skillgate_ai.optimize.prices import AgentPricing, resolve_agent_pricing
from skillgate_ai.optimize.scoring import CaseRun

__all__ = [
    "rung_pricing",
    "init_confidence",
    "confidence_win",
    "confidence_held_out",
    "on_fix_accepted",
    "overfitting_check",
    "finish_ladder_goal",  # noqa: F822
    "run_ladder",  # noqa: F822
]


def rung_pricing(
    cfg: OptimizeConfig,
    rung: LadderRung,
    llm: LLMConfig,
    *,
    history_usd: float | None,
) -> AgentPricing:
    run_cfg = replace(
        cfg,
        harness=rung.harness or cfg.harness,
        agent_model=rung.model,
        agent_run_usd=None,
    )
    return resolve_agent_pricing(run_cfg, llm, history_usd=history_usd)


def _authored_train_ids(state) -> list[str]:
    return [r.id for r in state.all_records if r.split == "train" and r.origin == "authored"]


def _authored_held_ids(state) -> list[str]:
    return [r.id for r in state.all_records if r.split == "held_out" and r.origin == "authored"]


def _train_baseline_runs(state) -> list[CaseRun]:
    ids = set(_authored_train_ids(state))
    return [r for r in state.baseline if r.case_id in ids]


def _train_primary_conf(
    ref_primary: Mapping[str, CaseConfidence], train_ids: set[str]
) -> dict[str, CaseConfidence]:
    return {i: ref_primary[i] for i in train_ids if i in ref_primary}


def init_confidence(state) -> None:
    n = state.runs.effective
    train_runs = _train_baseline_runs(state)
    held_ids = set(_authored_held_ids(state))
    held_runs = [r for r in state.baseline if r.case_id in held_ids]
    train_ids_set = set(_authored_train_ids(state))
    authored_runs = [r for r in state.baseline if r.case_id in train_ids_set | held_ids]
    ref_primary = case_confidence(cast(Sequence[ConfidenceRun], authored_runs))
    ref_second = case_confidence(cast(Sequence[ConfidenceRun], held_runs), verdict="second")
    train_primary = _train_primary_conf(ref_primary, train_ids_set)
    state.ref_conf = {"primary": ref_primary, "second": ref_second}
    state.bars = {
        "train": noise_bar(train_primary, n=n, k=NOISE_K),
        "held_out_primary": noise_bar(
            {i: ref_primary[i] for i in held_ids if i in ref_primary}, n=n, k=NOISE_K
        ),
        "held_out_second": noise_bar(ref_second, n=n, k=NOISE_K),
    }
    state.fix_reference_runs = list(train_runs)
    kinds = state.cfg.kinds
    state.confidence_targets = rank_targets(train_primary, kinds)


def confidence_win(state, train_cand: Sequence[CaseRun]) -> GateOutcome:
    train_ids = _authored_train_ids(state)
    ref = case_confidence(state.fix_reference_runs)
    cand = case_confidence(cast(Sequence[ConfidenceRun], train_cand))
    dec = edit_decision(ref, cand, train_ids, state.bars["train"])
    if dec.accepted:
        return GateOutcome(True, ReasonCode.OK, "confidence_win", dict(dec.detail))
    return GateOutcome(False, ReasonCode.NOISE, "confidence_win", dict(dec.detail))


def confidence_held_out(state, held_cand: Sequence[CaseRun]) -> GateOutcome:
    held_ids = _authored_held_ids(state)
    ref_p = state.ref_conf["primary"]
    ref_s = state.ref_conf["second"]
    cand_p = case_confidence(cast(Sequence[ConfidenceRun], held_cand))
    cand_s = case_confidence(cast(Sequence[ConfidenceRun], held_cand), verdict="second")
    ok_p, rows_p = all_not_worse(ref_p, cand_p, held_ids, state.bars["held_out_primary"])
    ok_s, rows_s = all_not_worse(ref_s, cand_s, held_ids, state.bars["held_out_second"])
    if ok_p and ok_s:
        return GateOutcome(True, ReasonCode.OK, "confidence_held_out", {})
    verdict = "held_out_primary" if not ok_p else "held_out_second"
    return GateOutcome(
        False,
        ReasonCode.HELDOUT_DROP,
        "confidence_held_out",
        {"verdict": verdict, "cases": rows_p + rows_s},
    )


def on_fix_accepted(state, train_runs: Sequence[CaseRun]) -> None:
    state.fix_reference_runs = list(train_runs)
    ref = case_confidence(cast(Sequence[ConfidenceRun], train_runs))
    state.confidence_targets = rank_targets(ref, state.cfg.kinds)


def _reference_label(state) -> str:
    cfg = state.cfg
    if cfg.harness:
        return f"{cfg.harness}:{cfg.agent_model}"
    return str(cfg.agent_model or "")


def overfitting_check(
    state,
    scorer,
    judge2,
    *,
    files: Mapping[str, str],
    runs_train: Sequence[CaseRun],
    runs_held: Sequence[CaseRun],
    harness: str | None = None,
    model: str | None = None,
    label: str,
    run_leakage_scan: bool = True,
) -> dict[str, object]:
    from skillgate_ai.optimize.fixture_text import scan_leakage as scan_leakage_fn

    reasons: list[str] = []
    kinds: list[str] = ["normal", "edge", "failure"]
    gap_out: dict[str, object] = {}
    train_ids_by_kind: dict[str, list[str]] = {k: [] for k in kinds}
    held_ids_by_kind: dict[str, list[str]] = {k: [] for k in kinds}
    for rec in state.all_records:
        if rec.origin != "authored":
            continue
        kind = state.cfg.kinds.get(rec.id, "normal")
        if rec.split == "train":
            train_ids_by_kind[kind].append(rec.id)
        elif rec.split == "held_out":
            held_ids_by_kind[kind].append(rec.id)
    ref_train = case_confidence(cast(Sequence[ConfidenceRun], _train_baseline_runs(state)))
    ref_held = case_confidence(
        cast(
            Sequence[ConfidenceRun],
            [r for r in state.baseline if r.case_id in set(_authored_held_ids(state))],
        )
    )
    new_train = case_confidence(cast(Sequence[ConfidenceRun], runs_train))
    new_held = case_confidence(cast(Sequence[ConfidenceRun], runs_held))
    bar_t = state.bars["train"]
    bar_h = state.bars["held_out_primary"]
    gap_verdicts = []
    for kind in kinds:
        g = kind_gap(
            ref_train,
            new_train,
            ref_held,
            new_held,
            train_ids_by_kind[kind],
            held_ids_by_kind[kind],
            bar_t,
            bar_h,
            kind_label=kind,
        )
        gap_out[kind] = g
        gap_verdicts.append(str(g["verdict"]))
    gap_v = worst(cast(list, gap_verdicts))

    leakage_hits: list = []
    if run_leakage_scan:
        leakage_hits = scan_leakage_fn(
            files,
            state.editable,
            [r for r in state.all_records if r.origin == "authored"],
        )
    leakage_v = "FAIL" if leakage_hits else "PASS"

    fresh_v = "PASS"
    fresh_rows: list[dict[str, object]] = []
    skip_fresh = label == _reference_label(state) and not state.accepted
    if not skip_fresh:
        held_recs = [
            r for r in state.all_records if r.split == "held_out" and r.origin == "authored"
        ]
        fresh_runs = scorer.score(files, held_recs, model=model, harness=harness, fresh=True)
        from skillgate_ai.optimize.second_judge import judge_and_charge

        for run in fresh_runs:
            rec = next(r for r in held_recs if r.id == run.case_id)
            judge_and_charge(judge2, rec, run, state.ledger)
        state.fresh_runs = list(fresh_runs)
        held_ids = _authored_held_ids(state)
        cand_p = case_confidence(cast(Sequence[ConfidenceRun], fresh_runs))
        cand_s = case_confidence(fresh_runs, verdict="second")
        ok_p, rows_p = all_not_worse(
            state.ref_conf["primary"], cand_p, held_ids, state.bars["held_out_primary"]
        )
        ok_s, rows_s = all_not_worse(
            state.ref_conf["second"], cand_s, held_ids, state.bars["held_out_second"]
        )
        fresh_rows = rows_p + rows_s
        if not (ok_p and ok_s):
            fresh_v = "FAIL"
    else:
        reasons.append("no accepted edit")

    verdict = worst(cast(list[GapVerdict], [gap_v, leakage_v, fresh_v]))
    if gap_v != "PASS":
        reasons.append(f"generalization_gap:{gap_v}")
    if leakage_v != "PASS":
        reasons.append(f"leakage:{len(leakage_hits)} hits")
    if fresh_v != "PASS":
        reasons.append("fresh_rerun:fail")

    return {
        "verdict": verdict,
        "reasons": reasons,
        "label": label,
        "generalization_gap": gap_out,
        "k": NOISE_K,
        "n": state.runs.effective,
        "margins": {
            k: _noise_bar_dict(v)
            for k, v in (
                ("train", state.bars.get("train")),
                ("held_out_primary", state.bars.get("held_out_primary")),
                ("held_out_second", state.bars.get("held_out_second")),
            )
            if v is not None
        },
        "leakage": {
            "verdict": leakage_v,
            "hits": [
                {"path": h.path, "kind": h.kind, "literal": h.literal, "split": h.split}
                for h in leakage_hits
            ],
        },
        "fresh_rerun": {"verdict": fresh_v, "judges": ["primary", "second"], "cases": fresh_rows},
    }


def ladder_failure_entries(state, *, case_ids: list[str] | None) -> list[dict[str, object]]:
    failures: list[dict[str, object]] = []
    ref_runs = getattr(state, "fix_reference_runs", []) or []
    for t in getattr(state, "confidence_targets", []) or []:
        if case_ids and t.case_id not in case_ids:
            continue
        rec = next(
            (r for r in state.all_records if r.id == t.case_id and r.split == "train"),
            None,
        )
        if rec is None or rec.origin != "authored":
            continue
        st = t.conf.stats
        worst = next(
            (
                r
                for r in ref_runs
                if r.run_index == t.conf.worst_run_index and r.case_id == t.case_id
            ),
            None,
        )
        failures.append(
            {
                "case_id": t.case_id,
                "kind": t.kind,
                "rank": t.rank,
                "confidence": {
                    "min": st.min,
                    "mean": st.mean,
                    "max": st.max,
                    "range": st.range,
                    "sd": st.sd,
                    "n": st.n,
                    "pass_rate": t.conf.pass_rate,
                    "source": t.conf.source,
                },
                "per_key": {
                    k: {
                        "min": ks.min,
                        "mean": ks.mean,
                        "max": ks.max,
                        "range": ks.range,
                    }
                    for k, ks in t.conf.per_key.items()
                },
                "worst_run": {
                    "run_index": t.conf.worst_run_index,
                    "score": worst.confidence_score if worst else 0.0,
                    "rationale": list(t.conf.worst_rationale),
                    "judge_reasons": list(worst.judge_reasons) if worst else [],
                    "failures": list(worst.failures) if worst else [],
                    "outputs": [dict(o) for o in worst.outputs] if worst else [],
                    "reference_read": list(worst.read_paths) if worst else [],
                },
            }
        )
    return failures


def __getattr__(name: str):
    if name in ("finish_ladder_goal", "run_ladder"):
        from skillgate_ai.optimize import ladder_walk

        return getattr(ladder_walk, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
