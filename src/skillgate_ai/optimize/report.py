"""Optimize report JSON and output files."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from statistics import median
from typing import Any, Literal

from skillgate_ai import __version__
from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.budget import optimizer_turn_usd
from skillgate_ai.optimize.config import held_out_judge_confidence, held_out_judge_kind
from skillgate_ai.optimize.editable import EditableSet, changed_paths
from skillgate_ai.optimize.gates import likely_overfit, rate
from skillgate_ai.optimize.layout import eval_train_judge_display
from skillgate_ai.optimize.run_cache import cache_report_from_state, held_out_judge_label
from skillgate_ai.optimize.scoring import CaseRun

Label = Literal["RECOMMENDED", "NOT RECOMMENDED (likely overfit)", "NO IMPROVEMENT"]


def _case_stats(runs: Sequence[CaseRun], case_id: str) -> dict[str, float | int]:
    rs = [r for r in runs if r.case_id == case_id]
    if not rs:
        return {
            "passes": 0,
            "runs": 0,
            "rate": 0.0,
            "median_tokens": 0,
            "median_latency_sec": 0.0,
            "median_cost_usd": 0.0,
            "errored_runs": 0,
        }
    passed = sum(1 for r in rs if r.passed and not r.errored)
    errored = sum(1 for r in rs if r.errored)
    toks = [float(r.tokens_total or 0) for r in rs if r.tokens_total]
    lats = [float(r.latency_sec) for r in rs]
    costs = [float(r.agent_cost_usd or 0) for r in rs if r.agent_cost_usd is not None]
    return {
        "passes": passed,
        "runs": len(rs),
        "rate": passed / len(rs),
        "median_tokens": int(median(toks)) if toks else 0,
        "median_latency_sec": float(median(lats)) if lats else 0.0,
        "median_cost_usd": float(median(costs)) if costs else 0.0,
        "errored_runs": errored,
    }


def _median_run_field(runs: Sequence[CaseRun], field: str) -> float:
    vals = [float(getattr(r, field)) for r in runs if getattr(r, field, None) is not None]
    return float(median(vals)) if vals else 0.0


def build_report(state: Any) -> dict[str, object]:
    cfg = state.cfg
    train_j = eval_train_judge_display(state.layout)
    baseline = list(state.baseline)
    after = list(getattr(state, "after_runs", None) or [])
    authored = [r for r in state.all_records if r.origin == "authored"]
    traps = [r.id for r in authored if r.role == "trap"]
    train_recs = [r for r in authored if r.split == "train"]
    held_recs = [r for r in authored if r.split == "held_out"]
    train_ids = [r.id for r in train_recs]
    held_ids = [r.id for r in held_recs]
    train_before = rate(baseline, train_ids) if train_ids else 0.0
    train_after = rate(after, train_ids) if after else train_before
    trap_before = rate(baseline, traps) if traps else 0.0
    trap_after = rate(after, traps) if after else trap_before
    held_before_p = rate(baseline, held_ids) if held_ids else 0.0
    held_after_p = rate(after, held_ids) if after else held_before_p
    held_before_s = rate(baseline, held_ids, verdict="second") if held_ids else 0.0
    held_after_s = rate(after, held_ids, verdict="second") if after else held_before_s
    held_both_b = rate(baseline, held_ids, verdict="both") if held_ids else 0.0
    held_both_a = rate(after, held_ids, verdict="both") if after else held_both_b
    train_delta = trap_after - trap_before
    held_delta = held_both_a - held_both_b
    gap_val = train_delta - held_delta
    overfit = likely_overfit(train_delta, held_delta, margin=cfg.min_effect, gap=cfg.overfit_gap)
    cases_out = []

    def _primary_eval(runs: Sequence[CaseRun], case_id: str) -> dict[str, object]:
        rs = [r for r in runs if r.case_id == case_id]
        if not rs:
            return {
                "judge_status": "",
                "gate_exit_code": None,
                "errored": False,
                "unscored_reason": "",
                "extra_failures": [],
            }
        r0 = rs[0]
        return {
            "judge_status": r0.judge_status,
            "gate_exit_code": r0.gate_exit_code,
            "errored": r0.errored,
            "unscored_reason": r0.unscored_reason,
            "extra_failures": list(r0.extra_failures),
        }

    for rec in authored:
        before_s = _case_stats(baseline, rec.id)
        after_s = _case_stats(after, rec.id) if after else before_s
        cases_out.append(
            {
                "id": rec.id,
                "role": rec.role,
                "kind": rec.kind,
                "split": rec.split,
                "origin": rec.origin,
                "skill": rec.skill,
                "before": before_s,
                "after": after_s,
                "primary_eval": _primary_eval(baseline, rec.id),
                "second_judge": {
                    "before_rate": rate(baseline, [rec.id], verdict="second")
                    if rec.split == "held_out"
                    else None,
                    "after_rate": rate(after, [rec.id], verdict="second")
                    if after and rec.split == "held_out"
                    else None,
                },
            }
        )
    accepted_out = [
        {
            "candidate": cand.id,
            "sha": cand.sha,
            "changed_files": list(cand.changed),
            "hypothesis": cand.hypothesis,
            "general_rule": cand.general_rule,
            "delta": delta,
        }
        for cand, _gate, delta in state.accepted
    ]
    rejected_out = [
        {
            "candidate": cand.id,
            "sha": cand.sha,
            "changed_files": list(cand.changed),
            "gate": gate.gate,
            "reason": str(gate.reason),
            "detail": dict(gate.detail),
        }
        for cand, gate in state.rejected
    ]
    final_detail: dict[str, object] = {"accepted": True, "reason": "OK"}
    if state.final:
        final_detail = {
            "accepted": state.final.accepted,
            "reason": str(state.final.reason),
            **dict(state.final.detail),
        }
    est = state.estimate
    spent = state.ledger.spent_usd
    cache_report = cache_report_from_state(state)
    report: dict[str, object] = {
        "schema": 2,
        "tool": "skillgate optimize",
        "version": __version__,
        "status": state.status,
        "label": None,
        "exit_code": 1,
        "mode": "candidate" if cfg.candidate_path else "agent",
        "goal": cfg.goal,
        "skill": cfg.pack.name,
        "source_pack": str(cfg.pack.resolve()),
        "out_dir": str(cfg.out.resolve()),
        "out_is_default": cfg.out_is_default,
        "stopped_reason": state.stopped_reason,
        "aborted_detail": getattr(state, "aborted_detail", None),
        "runs": {
            "requested": state.runs.requested,
            "effective": state.runs.effective,
            "explicit": state.runs.explicit,
            "reduced_for_budget": state.runs.reduced_for_budget,
            "tried": list(state.runs.tried),
        },
        "settings": {
            "holdout": cfg.holdout,
            "seed": cfg.seed,
            "min_cases": cfg.min_cases,
            "max_diff_lines": cfg.max_diff_lines,
            "max_diff_ratio": cfg.max_diff_ratio,
            "min_effect": cfg.min_effect,
            "overfit_gap": cfg.overfit_gap,
            "patience": cfg.patience,
            "max_rounds": cfg.max_rounds,
            "turns_per_round": cfg.turns_per_round,
        },
        "weakened_gates": list(cfg.weakened_gates),
        "warnings": list(state.warnings)
        + (
            ["Optimizer turn spend uses estimates when CLI cost is unavailable."]
            if getattr(state, "optimizer_cost_estimated", False)
            else []
        ),
        "normalization": {
            "notes": list(state.normalization.notes),
            "excluded_dirs": list(state.normalization.excluded_dirs),
        },
        "editable_set": {
            "files": list(state.editable.files.keys()),
            "total_lines": state.editable.total_lines,
            "not_editable": list(state.editable.not_editable),
        },
        "models": {
            "optimizer": f"{cfg.optimizer.cli}:{cfg.optimizer.model}"
            if cfg.optimizer.cli
            else cfg.optimizer.model,
            "agent": {
                "harness": cfg.harness,
                "model": cfg.agent_model,
                "source": cfg.agent_model_source,
            },
            "train_judge": train_j,
            "held_out_judge": held_out_judge_label(cfg),
            "held_out_judge_kind": held_out_judge_kind(cfg.held_out_judge),
            "held_out_judge_confidence": held_out_judge_confidence(cfg.held_out_judge),
            "variant": f"{cfg.variant_model.cli}:{cfg.variant_model.model}"
            if cfg.variant_model.cli
            else cfg.variant_model.model,
            "optimizer_source": cfg.optimizer_source,
            "variant_source": cfg.variant_source,
            "optimizer_turn_usd": optimizer_turn_usd(cfg.optimizer.model),
            "recommended_model": None,
        },
        "coverage": {
            "authored": len(authored),
            "traps": sum(1 for r in authored if r.role == "trap"),
            "guards": sum(1 for r in authored if r.role == "guard"),
            "held_out": held_ids,
            "kinds": {
                kind: {
                    "train": state.split.per_kind[kind][0],
                    "held_out": state.split.per_kind[kind][1],
                }
                for kind in ("normal", "edge", "failure")
            },
            "kind_floor_added": list(state.split.floor_added),
            "generated": {
                "round": sum(1 for r in state.all_records if r.origin == "round"),
                "confirm": sum(1 for r in state.all_records if r.origin == "confirm"),
                "final": sum(1 for r in state.all_records if r.origin == "final"),
            },
        },
        "cases": cases_out,
        "per_run": {
            "before": {
                "median_tokens": _median_run_field(baseline, "tokens_total"),
                "median_latency_sec": _median_run_field(baseline, "latency_sec"),
                "median_cost_usd": _median_run_field(baseline, "agent_cost_usd"),
                "editable_chars": sum(len(t) for t in state.editable.files.values()),
            },
            "after": {
                "median_tokens": _median_run_field(after, "tokens_total"),
                "median_latency_sec": _median_run_field(after, "latency_sec"),
                "median_cost_usd": _median_run_field(after, "agent_cost_usd"),
                "editable_chars": sum(len(t) for t in state.editable.files.values()),
            },
        },
        "train": {
            "before_rate": train_before,
            "after_rate": train_after,
            "trap_before": trap_before,
            "trap_after": trap_after,
        },
        "held_out": {
            "before_rate": {
                "primary": held_before_p,
                "second": held_before_s,
                "both": held_both_b,
            },
            "after_rate": {
                "primary": held_after_p,
                "second": held_after_s,
                "both": held_both_a,
            },
        },
        "gap": {
            "train_delta": train_delta,
            "held_out_delta": held_delta,
            "gap": gap_val,
            "likely_overfit": overfit,
        },
        "accepted": accepted_out,
        "rejected": rejected_out,
        "final_sweep": final_detail,
        "fixture_soft_hits": list(getattr(state, "fixture_soft_hits", ()) or ()),
        "reference_files_read_in_failures": list(getattr(state, "reference_files_read", ()) or ()),
        "rounds": list(getattr(state, "rounds_log", ()) or ()),
        "agent_protocol": {
            "invalid_actions": int(getattr(state, "invalid_action_count", 0) or 0),
        },
        "outputs": [],
        "cache": cache_report,
        "screening": {
            "enabled": cfg.screen,
            "entries": list(state.screen_log),
            "rejected": sum(1 for e in state.screen_log if not e.get("passed")),
            "passed": sum(1 for e in state.screen_log if e.get("passed")),
        },
        "spend": {
            "cap_usd": cfg.budget_usd,
            "cap_tokens": cfg.budget_tokens,
            "spent_usd": spent,
            "spent_tokens": state.ledger.spent_tokens,
            "by_kind": state.ledger.by_kind(),
            "estimate": {
                "runs": est.runs,
                "minimum_usd": est.minimum_usd,
                "expected_usd": est.expected_usd,
                "worst_usd": est.worst_usd,
                "per_run_usd": est.per_run_usd,
                "per_run_source": est.per_run_source,
                "breakdown_usd": dict(est.breakdown_usd),
            },
            "spent_vs_minimum_estimate": spent - est.minimum_usd,
        },
        "source_unchanged": getattr(state, "source_unchanged", True),
    }
    from skillgate_ai.optimize.ladder_report import apply_ladder_report_json

    apply_ladder_report_json(report, state, goal=cfg.goal)
    return report


def render_report_md(report: Mapping[str, Any]) -> str:
    from skillgate_ai.optimize.ladder_report import fmt_models, fmt_pct, ladder_report_md_lines

    label = report.get("label")
    status = report.get("status")
    why = report.get("stopped_reason") or ""
    lines = [
        "# skillgate optimize report",
        "",
        f"**Label:** {label}",
        f"**Status:** {status}",
    ]
    if why:
        lines.append(f"**Why:** {why}")
    detail = report.get("aborted_detail")
    if isinstance(detail, dict) and detail.get("escaped_paths"):
        lines.append(
            f"**Escape:** role={detail.get('role')} "
            f"({detail.get('escaped_path_count', len(detail.get('escaped_paths') or []))} path(s))"
        )
        for p in detail.get("escaped_paths") or ():
            lines.append(f"- `{p}`")
    lines.append("")

    wg = report.get("weakened_gates") or []
    warns = report.get("warnings") or []
    runs = report.get("runs") or {}
    if isinstance(runs, dict) and runs.get("effective", 99) < 3:
        lines.append(f"Noise gate weakened (N={runs.get('effective')})")
        lines.append("")
    if wg or warns:
        lines.append("## Warnings")
        for v in wg:
            lines.append(f"- {v}")
        for v in warns:
            lines.append(f"- {v}")
        lines.append("")

    lines.append("## Models")
    models = report.get("models")
    lines.extend(fmt_models(models if isinstance(models, dict) else None))
    lines.append("")

    lines.extend(ladder_report_md_lines(report))

    scr = report.get("screening") or {}
    if isinstance(scr, dict) and scr.get("enabled"):
        lines.append(
            f"Screening: {scr.get('passed', 0)} passed / {scr.get('rejected', 0)} rejected early"
        )
        lines.append("")
    lines.append("## Runs plan and spend")
    spend = report.get("spend") or {}
    if isinstance(runs, dict):
        lines.append("| requested | effective | explicit | reduced_for_budget |")
        lines.append("| --- | --- | --- | --- |")
        lines.append(
            f"| {runs.get('requested')} | {runs.get('effective')} | {runs.get('explicit')} | "
            f"{runs.get('reduced_for_budget')} |"
        )
        lines.append("")
    if isinstance(spend, dict):
        lines.append(
            f"Spend: **${spend.get('spent_usd', 0):.2f}** / cap ${spend.get('cap_usd')} "
            f"({spend.get('spent_tokens', 0)} tokens)"
        )
        est = spend.get("estimate")
        if isinstance(est, dict):
            lines.append(
                f"Estimate (minimum): ${est.get('minimum_usd')} | "
                f"expected ${est.get('expected_usd')}"
            )
        by_kind = spend.get("by_kind")
        if isinstance(by_kind, dict) and by_kind:
            lines.append("")
            lines.append("| kind | usd |")
            lines.append("| --- | --- |")
            for kind, usd in sorted(by_kind.items()):
                lines.append(f"| {kind} | {usd:.4f} |")
    lines.append("")

    lines.append("## Per-case results")
    lines.append(
        "| case | role | kind | split | origin | before | after | "
        "judge | errored | 2nd before | 2nd after |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in report.get("cases") or ():
        if not isinstance(row, dict):
            continue
        before = row.get("before") or {}
        after = row.get("after") or {}
        sj = row.get("second_judge") or {}
        b = before.get("passes", 0)
        br = before.get("runs", 0)
        a = after.get("passes", 0)
        ar = after.get("runs", 0)
        sj_b = sj.get("before_rate")
        sj_a = sj.get("after_rate")
        pe = row.get("primary_eval") or {}
        js = pe.get("judge_status") or "—"
        er = "yes" if pe.get("errored") else "no"
        if pe.get("unscored_reason") == "workspace_escape":
            er = "unscored"
        if pe.get("unscored_reason"):
            js = f"{js} ({pe.get('unscored_reason')})"
        kind_cell = row.get("kind") if row.get("kind") is not None else "—"
        if row.get("origin") == "sibling":
            kind_cell = "—"
        lines.append(
            f"| {row.get('id')} | {row.get('role')} | {kind_cell} | {row.get('split')} | "
            f"{row.get('origin', '—')} | "
            f"{b}/{br} | {a}/{ar} | {js} | {er} | "
            f"{fmt_pct(float(sj_b)) if sj_b is not None else '—'} | "
            f"{fmt_pct(float(sj_a)) if sj_a is not None else '—'} |"
        )
    lines.append("")

    gap = report.get("gap") or {}
    if isinstance(gap, dict) and gap.get("likely_overfit"):
        lines.append("## NOT RECOMMENDED (likely overfit)")
        lines.append("")
    cov = report.get("coverage") or {}
    kinds_block = cov.get("kinds") if isinstance(cov, dict) else None
    if isinstance(kinds_block, dict) and kinds_block:
        lines.append("## Kind coverage")
        lines.append("| kind | train | held-out |")
        lines.append("| --- | --- | --- |")
        for kind in ("normal", "edge", "failure"):
            block = kinds_block.get(kind) or {}
            lines.append(f"| {kind} | {block.get('train', 0)} | {block.get('held_out', 0)} |")
        lines.append("")

    lines.append("## Train vs held-out")
    train = report.get("train") or {}
    held = report.get("held_out") or {}
    if isinstance(train, dict):
        lines.append(
            f"- Train traps: {train.get('trap_before')} → {train.get('trap_after')} "
            f"(all train {train.get('before_rate')} → {train.get('after_rate')})"
        )
    if isinstance(held, dict):
        hb = held.get("before_rate") or {}
        ha = held.get("after_rate") or {}
        if isinstance(hb, dict) and isinstance(ha, dict):
            lines.append(
                f"- Held-out both: {hb.get('both')} → {ha.get('both')} "
                f"(primary {hb.get('primary')} → {ha.get('primary')}, "
                f"second {hb.get('second')} → {ha.get('second')})"
            )
    if isinstance(gap, dict):
        lines.append(
            f"- Gap: train Δ={gap.get('train_delta')}, held-out Δ={gap.get('held_out_delta')}, "
            f"gap={gap.get('gap')}"
        )
    lines.append("")

    lines.append("## Per-run medians")
    per_run = report.get("per_run") or {}
    if isinstance(per_run, dict):
        for phase in ("before", "after"):
            block = per_run.get(phase)
            if not isinstance(block, dict):
                continue
            lines.append(
                f"- **{phase}:** tokens={block.get('median_tokens')}, "
                f"latency={block.get('median_latency_sec')}s, "
                f"cost=${block.get('median_cost_usd')}, "
                f"editable_chars={block.get('editable_chars')}"
            )
    lines.append("")

    lines.append("## Accepted edits")
    accepted = report.get("accepted") or ()
    if not accepted:
        lines.append("(none)")
    for a in accepted:
        if isinstance(a, dict):
            lines.append(
                f"- **{a.get('candidate')}** ({a.get('sha')}): "
                f"files={a.get('changed_files')} — {a.get('hypothesis')}"
            )
        else:
            lines.append(f"- {a}")
    lines.append("")

    lines.append("## Rejected candidates")
    rejected = report.get("rejected") or ()
    if not rejected:
        lines.append("(none)")
    for r in rejected:
        if isinstance(r, dict):
            lines.append(
                f"- **{r.get('candidate')}** gate={r.get('gate')} reason={r.get('reason')} "
                f"files={r.get('changed_files')}"
            )
        else:
            lines.append(f"- {r}")
    lines.append("")

    lines.append("## Final sweep")
    fs = report.get("final_sweep")
    if isinstance(fs, dict):
        lines.append(f"- accepted: {fs.get('accepted')} — {fs.get('reason')}")
    else:
        lines.append(str(fs))
    lines.append("")

    lines.append("## Rounds")
    rounds = report.get("rounds") or ()
    if not rounds:
        lines.append("(none)")
    for r in rounds:
        lines.append(f"- {json.dumps(r) if isinstance(r, dict) else r}")
    lines.append("")

    lines.append("## Edited files")
    lines.append("Unedited reference files are not copied; they are unchanged.")
    lines.append("")

    lines.append("## Normalization")
    norm = report.get("normalization") or {}
    if isinstance(norm, dict):
        notes = norm.get("notes") or []
        if notes:
            for n in notes:
                lines.append(f"- {n}")
        else:
            lines.append("(no notes)")
    lines.append("")
    lines.append("See optimized/combined.diff for the full diff.")
    lines.append("")
    return "\n".join(lines)


def output_files(original: EditableSet, final: Mapping[str, str]) -> dict[str, str]:
    out = {"optimized/SKILL.md": final["SKILL.md"]}
    for rel in changed_paths(original.files, final):
        if rel != "SKILL.md":
            out[f"optimized/{rel}"] = final[rel]
    return out


def write_outputs(
    out: Path, *, files: Mapping[str, str], diff: str, report: Mapping[str, Any]
) -> None:
    if out.exists() and any(out.iterdir()):
        raise SkillGateError(
            f"--out already exists and is not empty: {out}",
            exit_code=2,
        )
    tmp = out.parent / f"{out.name}.tmp-{uuid.uuid4().hex[:6]}"
    tmp.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        dest = tmp / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    (tmp / "optimized").mkdir(exist_ok=True)
    (tmp / "optimized/combined.diff").write_text(diff, encoding="utf-8")
    (tmp / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (tmp / "report.md").write_text(render_report_md(report), encoding="utf-8")
    os.replace(tmp, out)
