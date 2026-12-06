"""Ladder optimizer orchestration (phase 1 gates, phase 2 walk, estimates)."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any, cast

from skillgate_ai.optimize.confidence import (
    NOISE_K,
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
    build_model_case_rows,
    build_model_row_summary,
    cost_label_for_pricing,
)
from skillgate_ai.optimize.ladder_report import (
    percent_saved as ladder_percent_saved,
)
from skillgate_ai.optimize.models import LLMConfig
from skillgate_ai.optimize.prices import AgentPricing, resolve_agent_pricing
from skillgate_ai.optimize.report import Label
from skillgate_ai.optimize.scoring import CaseRun

__all__ = [
    "rung_pricing",
    "init_confidence",
    "confidence_win",
    "confidence_held_out",
    "on_fix_accepted",
    "overfitting_check",
    "run_ladder",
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


def init_confidence(state) -> None:
    n = state.runs.effective
    train_runs = _train_baseline_runs(state)
    held_ids = set(_authored_held_ids(state))
    held_runs = [r for r in state.baseline if r.case_id in held_ids]
    train_ids_set = set(_authored_train_ids(state))
    authored_runs = [r for r in state.baseline if r.case_id in train_ids_set | held_ids]
    ref_primary = case_confidence(cast(Sequence[ConfidenceRun], authored_runs))
    ref_second = case_confidence(cast(Sequence[ConfidenceRun], held_runs), verdict="second")
    state.ref_conf = {"primary": ref_primary, "second": ref_second}
    state.bars = {
        "train": noise_bar(ref_primary, n=n, k=NOISE_K),
        "held_out_primary": noise_bar(
            {i: ref_primary[i] for i in held_ids if i in ref_primary}, n=n, k=NOISE_K
        ),
        "held_out_second": noise_bar(ref_second, n=n, k=NOISE_K),
    }
    state.fix_reference_runs = list(train_runs)
    kinds = state.cfg.kinds
    state.confidence_targets = rank_targets(ref_primary, kinds)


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
) -> dict[str, object]:
    from skillgate_ai.optimize.fixture_text import scan_leakage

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
        )
        gap_out[kind] = g
        gap_verdicts.append(str(g["verdict"]))
    gap_v = worst(cast(list, gap_verdicts))

    leakage_hits = scan_leakage(
        files,
        state.editable,
        [r for r in state.all_records if r.origin == "authored"],
    )
    leakage_v = "FAIL" if leakage_hits else "PASS"

    fresh_v = "PASS"
    fresh_rows: list[dict[str, object]] = []
    if state.accepted:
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
    elif label == _reference_label(state) and not state.accepted:
        fresh_v = "PASS"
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
            k: v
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


def run_ladder(
    state,
    scorer,
    judge2,
    fixed_files: Mapping[str, str],
    *,
    agent: Any,
    echo: Callable[[str], None],
) -> None:
    from skillgate_ai.optimize.budget import BudgetStop
    from skillgate_ai.optimize.loop import run_agent_loop

    cfg = state.cfg
    ref_label = _reference_label(state)
    models_rows: list[dict[str, object]] = []
    recommended: str | None = None
    stopped_reason = "exhausted"

    ref_price = state.reference_pricing.per_run_usd if state.reference_pricing is not None else None
    if ref_price is not None and ref_price <= 0:
        state.warnings.append("Reference is not metered; % saved unavailable.")

    for rung, pricing in state.ladder_pricing:
        cost_lbl = cost_label_for_pricing(pricing)
        pct = ladder_percent_saved(ref_price, pricing.per_run_usd)
        row: dict[str, object] = {
            "model": rung.label,
            "harness": rung.harness or cfg.harness,
            "status": "not_run",
            "skill": "fixed",
            "cost_per_run_usd": pricing.per_run_usd,
            "cost_source": pricing.source,
            "cost_label": cost_lbl,
            "percent_saved": pct,
            "summary": {},
            "cases": [],
            "fail_reasons": [],
            "overfitting": None,
        }
        if rung.label == ref_label:
            row["status"] = "same_as_reference"
            models_rows.append(row)
            continue
        try:
            authored = [r for r in state.all_records if r.origin == "authored"]
            runs = scorer.score(
                fixed_files,
                authored,
                model=rung.model,
                harness=rung.harness,
                run_usd=pricing.per_run_usd,
            )
            from skillgate_ai.optimize.second_judge import judge_and_charge

            for run in runs:
                if run.case_id not in set(_authored_held_ids(state)):
                    continue
                rec = next(r for r in state.all_records if r.id == run.case_id)
                judge_and_charge(judge2, rec, run, state.ledger)
        except BudgetStop:
            row["status"] = "budget_stopped"
            models_rows.append(row)
            stopped_reason = "budget"
            state.warnings.append(f"Ladder stopped by budget after {len(models_rows)} rungs.")
            break

        train_ids = _authored_train_ids(state)
        held_ids = _authored_held_ids(state)
        train_runs = [r for r in runs if r.case_id in train_ids]
        held_runs = [r for r in runs if r.case_id in held_ids]
        row["summary"] = build_model_row_summary(state, runs)
        row["cases"] = build_model_case_rows(
            state,
            runs,
            ref_primary=state.ref_conf["primary"],
            ref_second=state.ref_conf["second"],
            bar_train=state.bars["train"],
            bar_held_p=state.bars["held_out_primary"],
            bar_held_s=state.bars["held_out_second"],
        )
        ok_t, _ = all_not_worse(
            case_confidence(cast(Sequence[ConfidenceRun], _train_baseline_runs(state))),
            case_confidence(cast(Sequence[ConfidenceRun], train_runs)),
            train_ids,
            state.bars["train"],
        )
        ok_h, _ = all_not_worse(
            {i: state.ref_conf["primary"][i] for i in held_ids if i in state.ref_conf["primary"]},
            case_confidence(cast(Sequence[ConfidenceRun], held_runs)),
            held_ids,
            state.bars["held_out_primary"],
        )
        ok_s, _ = all_not_worse(
            state.ref_conf["second"],
            case_confidence(cast(Sequence[ConfidenceRun], held_runs), verdict="second"),
            held_ids,
            state.bars["held_out_second"],
        )
        gap_v = "PASS"
        if ok_t and ok_h and ok_s:
            of = overfitting_check(
                state,
                scorer,
                judge2,
                files=fixed_files,
                runs_train=train_runs,
                runs_held=held_runs,
                harness=rung.harness,
                model=rung.model,
                label=rung.label,
            )
            gap_v = str(of.get("verdict", "PASS"))
            row["overfitting"] = {"verdict": of.get("verdict"), "reasons": of.get("reasons")}

        if ok_t and ok_h and ok_s and gap_v != "FAIL":
            row["status"] = "pass"
            recommended = rung.label
            models_rows.append(row)
            stopped_reason = "passed"
            break
        row["status"] = "fail"
        fail_reasons: list[str] = []
        if not ok_t:
            fail_reasons.append("train")
        if not ok_h:
            fail_reasons.append("held_out_primary")
        if not ok_s:
            fail_reasons.append("held_out_second")
        row["fail_reasons"] = fail_reasons
        models_rows.append(row)

        if cfg.refix_per_rung:
            rstate = dataclasses.replace(
                state,
                accepted=[],
                rejected=[],
                rounds_log=[],
                failure_runs=[],
                phase_rung=rung,
                fix_reference_runs=list(train_runs),
            )
            rstate.editable = dataclasses.replace(state.editable, files=dict(fixed_files))
            try:
                run_agent_loop(rstate, agent=agent, scorer=scorer, judge2=judge2, echo=echo)
            except BudgetStop:
                row["status"] = "budget_stopped"
                stopped_reason = "budget"
                break

    seen_models = {str(r.get("model", "")) for r in models_rows}
    for rung, pricing in state.ladder_pricing:
        if rung.label in seen_models:
            continue
        models_rows.append(
            {
                "model": rung.label,
                "harness": rung.harness or cfg.harness,
                "status": "not_run",
                "skill": "fixed",
                "cost_per_run_usd": pricing.per_run_usd,
                "cost_source": pricing.source,
                "cost_label": cost_label_for_pricing(pricing),
                "percent_saved": ladder_percent_saved(ref_price, pricing.per_run_usd),
                "summary": {},
                "cases": [],
                "fail_reasons": [],
                "overfitting": None,
            }
        )
    if recommended is None:
        recommended = ref_label
    rec_row = next((r for r in models_rows if r.get("model") == recommended), None)
    top_pct = rec_row.get("percent_saved") if isinstance(rec_row, dict) else None
    if ref_price is not None and ref_price <= 0:
        top_pct = None
    state.ladder = {
        "reference": {
            "harness": cfg.harness,
            "model": cfg.agent_model,
            "label": ref_label,
        },
        "order": "given_cheapest_first_stop_at_first_pass",
        "recommended": recommended,
        "recommended_is_reference": recommended == ref_label,
        "percent_saved": top_pct,
        "stopped_reason": stopped_reason,
        "models": models_rows,
    }


def finish_ladder_goal(
    state,
    scorer,
    judge2,
    *,
    final_files: Mapping[str, str],
    label: Label,
    exit_code: int,
    agent: Any,
    echo: Callable[[str], None],
) -> tuple[Label, int, Mapping[str, str]]:
    """Phase-1 overfitting check and phase-2 ladder walk; updates state and returns label/files."""
    cfg = state.cfg
    files = dict(final_files)
    code = exit_code
    out_label: Label = label
    ref_label = _reference_label(state)
    if code == 0 and state.accepted:
        train_ids = {x.id for x in state.split.train}
        held_ids = {x.id for x in state.split.held_out}
        of = overfitting_check(
            state,
            scorer,
            judge2,
            files=files,
            runs_train=[r for r in state.after_runs if r.case_id in train_ids],
            runs_held=[r for r in state.after_runs if r.case_id in held_ids],
            model=cfg.agent_model,
            harness=cfg.harness,
            label=ref_label,
        )
        state.overfitting = of
        raw_per = of.get("per_model")
        per = dict(cast(dict[str, object], raw_per)) if isinstance(raw_per, dict) else {}
        per[ref_label] = {"verdict": of.get("verdict"), "reasons": list(cast(list[object], of.get("reasons"))) if isinstance(of.get("reasons"), list) else []}
        of["per_model"] = per
        if of.get("verdict") == "FAIL":
            files = dict(state.editable.files)
            out_label = "NOT RECOMMENDED (likely overfit)"
            code = 1
    state.ledger.release_reserve()
    run_ladder(state, scorer, judge2, files, agent=agent, echo=echo)
    if (
        state.ladder
        and state.ladder.get("recommended")
        and not state.ladder.get("recommended_is_reference")
    ):
        out_label = "RECOMMENDED"
        code = 0
    elif state.overfitting and state.overfitting.get("verdict") == "FAIL":
        out_label = "NOT RECOMMENDED (likely overfit)"
        code = 1
    return out_label, code, dict(files)
