"""Phase 2 ladder walk and finish wiring."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from skillgate_ai.optimize.confidence import (
    ConfidenceRun,
    all_not_worse,
    case_confidence,
    rank_targets,
)
from skillgate_ai.optimize.ladder import (
    _authored_held_ids,
    _authored_train_ids,
    _reference_label,
    _train_baseline_runs,
    overfitting_check,
)
from skillgate_ai.optimize.ladder_report import (
    build_model_case_rows,
    build_model_row_summary,
    cost_label_for_pricing,
)
from skillgate_ai.optimize.ladder_report import (
    percent_saved as ladder_percent_saved,
)
from skillgate_ai.optimize.report import Label
from skillgate_ai.optimize.scoring import CaseRun

__all__ = ["run_ladder", "finish_ladder_goal"]


def _rung_not_worse(
    state,
    *,
    train_ids: list[str],
    held_ids: list[str],
    tr: Sequence[CaseRun],
    hr: Sequence[CaseRun],
) -> tuple[bool, bool, bool]:
    ok_train, _ = all_not_worse(
        case_confidence(cast(Sequence[ConfidenceRun], _train_baseline_runs(state))),
        case_confidence(cast(Sequence[ConfidenceRun], tr)),
        train_ids,
        state.bars["train"],
    )
    ref_held_p = {
        i: state.ref_conf["primary"][i] for i in held_ids if i in state.ref_conf["primary"]
    }
    ok_held, _ = all_not_worse(
        ref_held_p,
        case_confidence(cast(Sequence[ConfidenceRun], hr)),
        held_ids,
        state.bars["held_out_primary"],
    )
    ok_second, _ = all_not_worse(
        state.ref_conf["second"],
        case_confidence(cast(Sequence[ConfidenceRun], hr), verdict="second"),
        held_ids,
        state.bars["held_out_second"],
    )
    return ok_train, ok_held, ok_second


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
        rung_files: Mapping[str, str] = fixed_files
        refixed = False

        ok_t, ok_h, ok_s = _rung_not_worse(
            state, train_ids=train_ids, held_ids=held_ids, tr=train_runs, hr=held_runs
        )

        if not (ok_t and ok_h and ok_s) and cfg.refix_per_rung:
            rung_train_conf = case_confidence(cast(Sequence[ConfidenceRun], train_runs))
            rstate = dataclasses.replace(
                state,
                accepted=[],
                rejected=[],
                rounds_log=[],
                failure_runs=[],
                phase_rung=rung,
                fix_reference_runs=list(train_runs),
                confidence_targets=rank_targets(rung_train_conf, state.cfg.kinds),
            )
            rstate.editable = dataclasses.replace(state.editable, files=dict(fixed_files))
            try:
                run_agent_loop(rstate, agent=agent, scorer=scorer, judge2=judge2, echo=echo)
            except BudgetStop:
                row["status"] = "budget_stopped"
                models_rows.append(row)
                stopped_reason = "budget"
                state.warnings.append(f"Ladder stopped by budget after {len(models_rows)} rungs.")
                break
            if rstate.accepted:
                refixed_files = dict(rstate.accepted[-1][0].files)
                from skillgate_ai.optimize.report import output_files
                from skillgate_ai.optimize.sweep import final_sweep, sibling_guard_cases

                siblings = sibling_guard_cases(
                    cfg.pack,
                    lambda _path: cfg.roles,
                    skip={cfg.out.resolve()},
                )
                sweep = final_sweep(
                    scorer,
                    judge2,
                    original=state.editable.files,
                    candidate=refixed_files,
                    records=state.all_records,
                    siblings=siblings,
                    cfg=cfg,
                    adaptive=cfg.adaptive_repeats,
                )
                if sweep.accepted:
                    import re

                    slug = re.sub(r"[^a-z0-9]+", "-", rung.label.lower()).strip("-")
                    pending: dict[str, str] = getattr(state, "pending_rung_writes", {}) or {}
                    for rel, text in output_files(state.editable, refixed_files).items():
                        pending[f"rungs/{slug}/{rel}"] = text
                    state.pending_rung_writes = pending
                    try:
                        runs = scorer.score(
                            refixed_files,
                            authored,
                            model=rung.model,
                            harness=rung.harness,
                            run_usd=pricing.per_run_usd,
                        )
                        for run in runs:
                            if run.case_id not in set(_authored_held_ids(state)):
                                continue
                            rec = next(r for r in state.all_records if r.id == run.case_id)
                            judge_and_charge(judge2, rec, run, state.ledger)
                    except BudgetStop:
                        row["status"] = "budget_stopped"
                        models_rows.append(row)
                        stopped_reason = "budget"
                        state.warnings.append(
                            f"Ladder stopped by budget after {len(models_rows)} rungs."
                        )
                        break
                    train_runs = [r for r in runs if r.case_id in train_ids]
                    held_runs = [r for r in runs if r.case_id in held_ids]
                    rung_files = refixed_files
                    refixed = True
                    row["skill"] = "refixed"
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
                    ok_t, ok_h, ok_s = _rung_not_worse(
                        state,
                        train_ids=train_ids,
                        held_ids=held_ids,
                        tr=train_runs,
                        hr=held_runs,
                    )

        gap_v = "PASS"
        of: dict[str, object] | None = None
        if ok_t and ok_h and ok_s:
            of = overfitting_check(
                state,
                scorer,
                judge2,
                files=rung_files,
                runs_train=train_runs,
                runs_held=held_runs,
                harness=rung.harness,
                model=rung.model,
                label=rung.label,
                run_leakage_scan=refixed,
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
        if ok_t and ok_h and ok_s and gap_v == "FAIL":
            fail_reasons.append("overfitting")
        row["fail_reasons"] = fail_reasons
        models_rows.append(row)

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
    train_ids = {x.id for x in state.split.train}
    held_ids = {x.id for x in state.split.held_out}
    if state.accepted and state.after_runs:
        runs_train = [r for r in state.after_runs if r.case_id in train_ids]
        runs_held = [r for r in state.after_runs if r.case_id in held_ids]
        of_files = files
    else:
        runs_train = _train_baseline_runs(state)
        runs_held = [r for r in state.baseline if r.case_id in held_ids]
        of_files = dict(state.editable.files)
    of = overfitting_check(
        state,
        scorer,
        judge2,
        files=of_files,
        runs_train=runs_train,
        runs_held=runs_held,
        model=cfg.agent_model,
        harness=cfg.harness,
        label=ref_label,
        run_leakage_scan=True,
    )
    state.overfitting = of
    raw_per = of.get("per_model")
    per = dict(cast(dict[str, object], raw_per)) if isinstance(raw_per, dict) else {}
    per[ref_label] = {
        "verdict": of.get("verdict"),
        "reasons": list(cast(list[object], of.get("reasons")))
        if isinstance(of.get("reasons"), list)
        else [],
    }
    of["per_model"] = per
    if state.accepted and of.get("verdict") == "FAIL":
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
