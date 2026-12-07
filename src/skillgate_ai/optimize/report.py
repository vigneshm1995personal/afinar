"""Optimize report JSON and markdown."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from skillgate_ai import __version__
from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.bar import ModelResult, picked_label, summarize_model
from skillgate_ai.optimize.editable import EditableSet, changed_paths
from skillgate_ai.optimize.layout import eval_train_judge_display
from skillgate_ai.optimize.models import default_llm_config
from skillgate_ai.optimize.parallel import effective_parallel
from skillgate_ai.optimize.prices import resolve_harness_name
from skillgate_ai.optimize.run_cache import cache_report_from_state
from skillgate_ai.optimize.scoring import CaseRun

Label = Literal["PASS", "FAIL", "ABORTED"]


def _history_outcome(ent: Mapping[str, object]) -> str:
    if ent.get("unscored_reason") == "workspace_escape":
        return "ESC"
    if ent.get("jev_passed") and ent.get("clef_passed") is False:
        return "CLEF"
    if ent.get("passed") and not ent.get("errored"):
        return "pass"
    return "FAIL"


def _verdict_word(value: object) -> str:
    if value is True:
        return "pass"
    if value is False:
        return "fail"
    return "-"


def _old_design_estimate(state: Any) -> int:
    n_cases = len(state.cases)
    picked_rounds = 0
    if state.picked_loop is not None:
        picked_rounds = int(getattr(state.picked_loop, "rounds_evaluated", 0))
    rungs_scored = sum(1 for mr in state.model_results if not mr.skipped_reason)
    return 3 * n_cases * (1 + picked_rounds + rungs_scored)


def _model_entry(
    mr: ModelResult,
    state: Any,
    *,
    kind_map: dict[str, str],
    split_map: dict[str, str],
) -> dict[str, object]:
    cfg = state.cfg
    cases_block: list[dict[str, object]] = []
    if not mr.skipped_reason:
        final_runs = [r for r in mr.runs if getattr(r, "phase", "") == "final"]
        report_runs = (
            final_runs
            if final_runs
            else [r for r in mr.runs if getattr(r, "phase", "iter") in {"iter", "iterate"}]
        )
        by_case: dict[str, list[CaseRun]] = {}
        for run in report_runs:
            by_case.setdefault(run.case_id, []).append(run)
        for cid in sorted(by_case):
            batch = sorted(by_case[cid], key=lambda r: r.run_index)
            repeats = []
            for run in batch:
                agent_cost = run.agent_cost_usd
                repeats.append(
                    {
                        "run_index": run.run_index,
                        "phase": run.phase,
                        "passed": run.passed,
                        "errored": run.errored,
                        "unscored_reason": run.unscored_reason,
                        "jev_passed": run.jev_passed,
                        "clef_passed": run.clef_passed,
                        "jev_reasons": list(run.judge_reasons),
                        "clef_reason": run.clef_reason,
                        "reasoning": [dict(x) for x in run.reasoning],
                        "clef_cost_usd": run.clef_cost_usd,
                        "cost_usd": None if agent_cost is None else agent_cost + run.clef_cost_usd,
                        "tokens_in": run.tokens_in,
                        "tokens_out": run.tokens_out,
                        "tokens_total": (run.tokens_total or 0) + run.clef_tokens,
                        "latency_sec": run.latency_sec,
                    }
                )
            want = cfg.final_runs if any(getattr(r, "phase", "") == "final" for r in mr.runs) else 1
            case_pass = all(r.passed and not r.errored for r in batch) and len(batch) == want
            cases_block.append(
                {
                    "case_id": cid,
                    "split": split_map.get(cid, ""),
                    "kind": kind_map.get(cid, ""),
                    "all_pass": case_pass,
                    "repeats": repeats,
                }
            )
    eligible = mr.all_pass and not mr.skipped_reason
    return {
        "model": mr.label,
        "harness": mr.harness,
        "role": mr.role,
        "all_pass": mr.all_pass,
        "eligible": eligible,
        "skipped_reason": mr.skipped_reason,
        "cost_usd": mr.cost_usd,
        "cost_label": mr.cost_label,
        "tokens_total": mr.tokens_total,
        "latency_sec_total": mr.latency_sec_total,
        "latency_sec_median": mr.latency_sec_median,
        "edited": mr.edited,
        "stopped_reason": mr.stopped_reason,
        "final_check_ran": mr.final_check_ran,
        "cases": cases_block,
    }


def _trajectory_tool_count(traj: Mapping[str, object] | None) -> int:
    if not traj:
        return 0
    cmds = traj.get("commands")
    runs = traj.get("command_runs")
    n = 0
    if isinstance(cmds, (list, tuple)):
        n += len(cmds)
    if isinstance(runs, (list, tuple)):
        n += len(runs)
    return n


def build_report(
    state: Any,
    *,
    recommended: ModelResult | None = None,
    saving: Mapping[str, object] | None = None,
) -> dict[str, object]:
    cfg = state.cfg
    split = state.split
    kind_map = {r.id: (r.kind or "") for r in state.cases}
    split_map = {r.id: r.split for r in state.cases}
    opt_label = (
        f"{cfg.optimizer.cli}:{cfg.optimizer.model}" if cfg.optimizer.cli else cfg.optimizer.model
    )
    models_json = [
        _model_entry(mr, state, kind_map=kind_map, split_map=split_map)
        for mr in state.model_results
    ]
    baseline_entry = (
        _model_entry(
            summarize_model(
                picked_label(cfg),
                cfg.harness,
                cfg.agent_model,
                "picked",
                state.baseline,
                state,
            ),
            state,
            kind_map=kind_map,
            split_map=split_map,
        )
        if state.baseline
        else {}
    )
    kinds = {r.id: (r.kind or "") for r in state.cases}
    cache = cache_report_from_state(state)
    llm = default_llm_config()
    harness = resolve_harness_name(cfg.harness, llm)
    par = effective_parallel(cfg.parallel, harness=harness, isolate_mcp=cfg.isolate_mcp)
    warnings = list(state.warnings)
    for mr in state.model_results:
        if mr.skipped_reason:
            continue
        runs = list(mr.iteration_runs) + list(mr.runs)
        if runs and all(_trajectory_tool_count(r.trajectory) == 0 for r in runs):
            warnings.append(
                f"No tool calls in any {mr.label} trace; reasoning questions fail without them."
            )
    final_fail: list[str] = []
    if state.final_check_ran:
        for run in state.final_runs:
            if not run.passed or run.errored:
                final_fail.append(run.case_id)
        final_fail = sorted(set(final_fail))
    scorer = state.scorer
    runs_executed: dict[str, object] = {"iteration": 0, "final": 0, "total": 0, "cached": 0}
    if scorer is not None:
        it = int(scorer.executed.get("iter", 0))
        fin = int(scorer.executed.get("final", 0))
        old_est = _old_design_estimate(state)
        runs_executed = {
            "iteration": it,
            "final": fin,
            "total": it + fin,
            "cached": scorer.cache_hits,
            "old_design_estimate": old_est,
        }
    return {
        "schema": "skillgate.optimize/v2",
        "skillgate_version": __version__,
        "skill": cfg.pack.name,
        "status": state.status,
        "result": state.result,
        "edited": state.edited,
        "stopped_reason": state.stopped_reason,
        "aborted_detail": state.aborted_detail,
        "final_runs": cfg.final_runs,
        "parallel": par,
        "isolate_mcp": cfg.isolate_mcp,
        "picked_model": picked_label(cfg),
        "judge": eval_train_judge_display(state.layout),
        "second_judge": cfg.second_judge.label,
        "optimizer": opt_label,
        "split": {
            "train": [r.id for r in split.train],
            "held_out": [r.id for r in split.held_out],
            "kinds": kinds,
        },
        "baseline": baseline_entry,
        "rounds": state.rounds,
        "models": models_json,
        "recommended_model": recommended.label if recommended else None,
        "saving": dict(saving or {"vs": picked_label(cfg), "usd": None, "pct": None}),
        "spend": state.spend.to_dict(),
        "cache": cache,
        "final_check": {
            "ran": state.final_check_ran,
            "runs": cfg.final_runs,
            "passed": state.result == "pass" and state.final_check_ran,
            "failing_case_ids": final_fail,
        },
        "case_history": dict(state.case_history),
        "runs_executed": runs_executed,
        "warnings": warnings,
    }


def render_report_md(report: Mapping[str, Any]) -> str:
    skill = report.get("skill", "")
    result = str(report.get("result", "")).upper()
    why = report.get("stopped_reason") or ""
    lines = [f"# skillgate optimize: {skill}", f"Result: {result} ({why})"]
    rec = report.get("recommended_model")
    saving = report.get("saving") or {}
    if rec:
        usd = saving.get("usd")
        pct = saving.get("pct")
        vs = saving.get("vs", "")
        if usd is not None and pct is not None:
            lines.append(
                f"Recommended model: {rec} (saves ${float(usd):.4f}, {float(pct):.0%} vs {vs})"
            )
        else:
            lines.append(f"Recommended model: {rec}")
    else:
        lines.append("Recommended model: none")
    lines.append("")
    lines.append("## Models")
    lines.append("Model | Role | All pass | Cost USD | Cost source | Tokens | Latency s (median)")
    lines.append("--- | --- | --- | --- | --- | --- | ---")
    for row in report.get("models") or ():
        if not isinstance(row, dict):
            continue
        if row.get("skipped_reason"):
            continue
        lines.append(
            f"| {row.get('model')} | {row.get('role')} | {row.get('all_pass')} | "
            f"{row.get('cost_usd')} | {row.get('cost_label')} | {row.get('tokens_total')} | "
            f"{row.get('latency_sec_median')} |"
        )
    runs_n = int(report.get("final_runs") or 0)
    for row in report.get("models") or ():
        if not isinstance(row, dict) or row.get("skipped_reason"):
            continue
        mlabel = row.get("model")
        lines.append("")
        lines.append(f"## Cases: {mlabel}")
        hdr = "Case | Split | Kind | " + " | ".join(f"r{i + 1}" for i in range(runs_n))
        lines.append(hdr)
        lines.append(" | ".join(["---"] * (3 + runs_n)))
        for case in row.get("cases") or ():
            if not isinstance(case, dict):
                continue
            cells = [str(case.get("case_id")), str(case.get("split")), str(case.get("kind"))]
            reps = case.get("repeats") or []
            for i in range(runs_n):
                rep = reps[i] if i < len(reps) else {}
                if rep.get("unscored_reason") == "workspace_escape":
                    cells.append("ESC")
                elif rep.get("jev_passed") and rep.get("clef_passed") is False:
                    cells.append("CLEF")
                elif rep.get("passed") and not rep.get("errored"):
                    cells.append("pass")
                else:
                    cells.append("FAIL")
            lines.append(" | ".join(cells))
    fc = report.get("final_check") or {}
    lines.append("")
    lines.append("## Final check")
    lines.append(
        f"ran={fc.get('ran')} runs={fc.get('runs')} passed={fc.get('passed')} "
        f"failing={fc.get('failing_case_ids')}"
    )
    lines.append("")
    lines.append("## Rounds")
    for rnd in report.get("rounds") or ():
        if not isinstance(rnd, dict):
            lines.append(f"- {rnd}")
            continue
        n = rnd.get("round", "")
        model = rnd.get("model", "")
        status = rnd.get("status", "")
        failing = rnd.get("failing_case_ids", [])
        rerun = rnd.get("rerun_case_ids", [])
        still = rnd.get("still_failing_case_ids", [])
        reason = rnd.get("reason", "")
        lines.append(
            f"- round {n} [{model}] {status}: failing {failing} -> rerun {rerun} -> "
            f"still failing {still} {reason}"
        )
    lines.append("")
    lines.append("## Case history")
    hist = report.get("case_history") or {}
    for label, cases in hist.items():
        if not isinstance(cases, dict):
            continue
        for cid, entries in cases.items():
            for ent in entries or []:
                if not isinstance(ent, dict):
                    continue
                phase = ent.get("phase", "")
                rnd = ent.get("round", "")
                tag = _history_outcome(ent)
                lines.append(f"- {label}/{cid} round {rnd}/{phase} {tag}")
    lines.append("")
    lines.append("## Judge reasons")
    for row in report.get("models") or ():
        if not isinstance(row, dict):
            continue
        for case in row.get("cases") or ():
            if not isinstance(case, dict):
                continue
            for rep in case.get("repeats") or ():
                if not isinstance(rep, dict):
                    continue
                cid = case.get("case_id", "")
                show_jev = not (rep.get("passed") and rep.get("clef_passed") is not False)
                if show_jev:
                    for reason in rep.get("jev_reasons") or ():
                        lines.append(f"Jev: {cid} {reason}")
                    cr = rep.get("clef_reason") or ""
                    if cr:
                        lines.append(f"Clef: {cid} {cr}")
                for rq in rep.get("reasoning") or ():
                    if not isinstance(rq, dict):
                        continue
                    if rq.get("jev_passed") is not False and rq.get("clef_passed") is not False:
                        continue
                    rid = rq.get("id", "")
                    jv = _verdict_word(rq.get("jev_passed"))
                    cv = _verdict_word(rq.get("clef_passed"))
                    reason = str(rq.get("jev_reason") or rq.get("clef_reason") or "").strip()
                    lines.append(f"{rid} jev={jv} clef={cv} {reason}")
    rex = report.get("runs_executed") or {}
    lines.append("")
    lines.append("## Runs")
    lines.append(
        f"iteration={rex.get('iteration')} final={rex.get('final')} "
        f"cached={rex.get('cached')} total={rex.get('total')} "
        f"old_design_estimate={rex.get('old_design_estimate')}"
    )
    lines.append("")
    lines.append("## Warnings")
    for w in report.get("warnings") or ():
        lines.append(f"- {w}")
    lines.append("")
    return "\n".join(lines)


def model_path_slug(label: str) -> str:
    import re

    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", (label or "").strip()).strip("-").lower()
    return slug or "model"


def output_files(
    original: EditableSet,
    final: Mapping[str, str],
    *,
    model_slug: str | None = None,
) -> dict[str, str]:
    out = {"optimized/SKILL.md": final["SKILL.md"]}
    for rel in changed_paths(original.files, final):
        if rel != "SKILL.md":
            out[f"optimized/{rel}"] = final[rel]
    if model_slug:
        prefix = f"optimized/models/{model_slug}/"
        for rel in changed_paths(original.files, final):
            out[prefix + rel] = final[rel]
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
