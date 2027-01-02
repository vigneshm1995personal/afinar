"""Write optimized skill, runnable pack with before/after history, diff, and report."""

from __future__ import annotations

import contextlib
import json
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path

from afinar.allow_root import temporary_allow_root
from afinar.errors import AfinarError
from afinar.filing_gate import evaluate_filing_readiness
from afinar.history import append_eval
from afinar.optimize.diff_gate import combined_diff
from afinar.optimize.editable import EditableSet, changed_paths, copy_pack_tree
from afinar.optimize.loop import LoopResult
from afinar.optimize.models import (
    ArmSummaryDict,
    OptimizeConfig,
    SplitResult,
    SuiteEvalRun,
)
from afinar.regressions import record_regressions

REPORT_SCHEMA = "afinar.optimize/v1"


def _write_files(dest: Path, files: Mapping[str, str]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _persist_arm_runs(pack_dir: Path, runs: Sequence[SuiteEvalRun], *, arm: str) -> list[str]:
    run_ids: list[str] = []
    for run in runs:
        if run.raw_report is None:
            continue
        cfg = dict(run.raw_config) if run.raw_config else {}
        cfg["arm"] = arm
        append_eval(
            pack_dir,
            run_id=run.run_id,
            passed=run.passed,
            report=run.raw_report,
            config=cfg,
            tryout=False,
        )
        run_ids.append(run.run_id)
    return run_ids


def summarize_arm(
    runs: Sequence[SuiteEvalRun],
    *,
    train_ids: Sequence[str],
    held_ids: Sequence[str],
    scored_only: bool = False,
) -> ArmSummaryDict:
    per_case: dict[str, dict[str, int]] = {}
    all_ids = [*train_ids, *held_ids]
    for cid in all_ids:
        per_case[cid] = {"passed": 0, "total": 0}
    for run in runs:
        for outcome in run.outcomes:
            if scored_only and outcome.errored:
                continue
            bucket = per_case.setdefault(outcome.case_id, {"passed": 0, "total": 0})
            bucket["total"] += 1
            if outcome.passed and not outcome.errored:
                bucket["passed"] += 1
    train_set = set(train_ids)
    held_set = set(held_ids)
    return ArmSummaryDict(
        runs=len(runs),
        cases_passed=sum(b["passed"] for b in per_case.values()),
        cases_total=sum(b["total"] for b in per_case.values()),
        train_passed=sum(b["passed"] for cid, b in per_case.items() if cid in train_set),
        train_total=sum(b["total"] for cid, b in per_case.items() if cid in train_set),
        held_out_passed=sum(b["passed"] for cid, b in per_case.items() if cid in held_set),
        held_out_total=sum(b["total"] for cid, b in per_case.items() if cid in held_set),
        per_case=per_case,
    )


def _format_markdown(report: Mapping[str, object]) -> str:
    lines = [
        f"# Afinar Optimize Report (`{report.get('status')}`)",
        "",
        f"- **Command:** `{report.get('command')}`",
        f"- **Pack:** `{report.get('pack')}`",
        f"- **Harness:** `{report.get('harness')}`",
        f"- **Agent model:** `{report.get('agent_model')}`",
        f"- **Optimizer harness:** `{report.get('optimizer_harness')}`",
        f"- **Optimizer model:** `{report.get('optimizer_model')}`",
        f"- **Judge:** `{report.get('judge')}`",
        f"- **Stopped reason:** `{report.get('stopped_reason')}`",
        f"- **Edited:** `{report.get('edited')}`",
        "",
    ]
    before = report.get("before")
    after = report.get("after")
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        lines.extend(
            [
                "## Before vs After",
                "",
                "| Arm | Runs | Total | Train | Held-out |",
                "| --- | ---: | ---: | ---: | ---: |",
                (
                    f"| Before | {before.get('runs', 0)} | "
                    f"{before.get('cases_passed', 0)}/{before.get('cases_total', 0)} | "
                    f"{before.get('train_passed', 0)}/{before.get('train_total', 0)} | "
                    f"{before.get('held_out_passed', 0)}/{before.get('held_out_total', 0)} |"
                ),
                (
                    f"| After | {after.get('runs', 0)} | "
                    f"{after.get('cases_passed', 0)}/{after.get('cases_total', 0)} | "
                    f"{after.get('train_passed', 0)}/{after.get('train_total', 0)} | "
                    f"{after.get('held_out_passed', 0)}/{after.get('held_out_total', 0)} |"
                ),
                "",
            ]
        )
    warnings = report.get("warnings")
    if isinstance(warnings, Sequence) and warnings:
        lines.extend(["## Warnings", "", *(f"- {w}" for w in warnings), ""])
    lines.extend(
        [
            "## Downstream Commands",
            "",
            "```bash",
            str(report.get("delta_command") or ""),
            str(report.get("filing_ready_command") or ""),
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def write_optimize_outputs(
    cfg: OptimizeConfig,
    *,
    editable: EditableSet,
    split: SplitResult,
    result: LoopResult,
    resume: Mapping[str, object] | None = None,
) -> dict[str, object]:
    out = cfg.out.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    skill_slug = cfg.pack.name
    orig_dir = out / "original" / skill_slug
    opt_dir = out / "optimized" / skill_slug
    pack_dir = out / "pack" / skill_slug

    copy_pack_tree(cfg.pack, orig_dir, include_evals=False)
    _write_files(orig_dir, editable.files)
    copy_pack_tree(cfg.pack, opt_dir, include_evals=False)
    _write_files(opt_dir, result.best_files)
    copy_pack_tree(cfg.pack, pack_dir, include_evals=True)
    _write_files(pack_dir, result.best_files)

    record_regressions(pack_dir, result.regressions)
    need_temp_allow = not out.is_relative_to(cfg.root.resolve())
    allow_ctx = temporary_allow_root(out) if need_temp_allow else contextlib.nullcontext()
    with allow_ctx:
        before_ids = _persist_arm_runs(pack_dir, result.before_runs, arm="before")
        after_ids = _persist_arm_runs(pack_dir, result.after_runs, arm="after")
        filing_summary: dict[str, object] | None = None
        if before_ids and after_ids:
            try:
                filing = evaluate_filing_readiness(
                    pack_dir,
                    min_runs=cfg.verify_runs,
                    guard_cases=cfg.guard,
                    trap_cases=cfg.trap,
                    original_skill=orig_dir,
                )
                filing_summary = dict(filing.to_dict())
            except AfinarError:
                filing_summary = None

    diff_stats = combined_diff(editable.files, result.best_files)
    diff_path = out / "combined.diff"
    diff_path.write_text(diff_stats.text, encoding="utf-8")

    train_ids = [r.id for r in split.train]
    held_ids = [r.id for r in split.held_out]
    # As in the regression gate: a run that was not scored says nothing about the original.
    before_summary = summarize_arm(
        result.before_runs, train_ids=train_ids, held_ids=held_ids, scored_only=True
    )
    after_summary = summarize_arm(result.after_runs, train_ids=train_ids, held_ids=held_ids)

    sample_runs = result.after_runs or result.before_runs
    sample_run = sample_runs[0] if sample_runs else None
    used_harness = (sample_run.harness if sample_run else None) or cfg.harness
    used_agent_model = (sample_run.model if sample_run else None) or cfg.model
    used_judge = sample_run.judge_label if sample_run else None
    used_opt_harness = cfg.optimizer_harness or used_harness
    used_opt_model = result.optimizer_model or cfg.optimizer_model or used_agent_model

    delta_cmd = (
        f"afinar delta {shlex.quote(str(orig_dir))} {shlex.quote(str(pack_dir))} "
        f"--skill {shlex.quote(str(opt_dir))} --allow-root {shlex.quote(str(out))}"
    )
    filing_parts = [
        f"afinar filing-ready {shlex.quote(str(pack_dir))}",
        f"--min-runs {cfg.verify_runs}",
        f"--allow-root {shlex.quote(str(out))}",
    ]
    for cid in cfg.guard:
        filing_parts.append(f"--guard-case {shlex.quote(cid)}")
    for cid in cfg.trap:
        filing_parts.append(f"--trap-case {shlex.quote(cid)}")
    filing_cmd = " ".join(filing_parts)

    report: dict[str, object] = {
        "schema": REPORT_SCHEMA,
        "status": "pass" if result.passed else "fail",
        "stopped_reason": result.stopped_reason,
        "command": cfg.command,
        "pack": str(cfg.pack),
        "out_dir": str(out),
        "original_skill_path": str(orig_dir / "SKILL.md"),
        "optimized_skill_path": str(opt_dir / "SKILL.md"),
        "pack_path": str(pack_dir),
        "diff_path": str(diff_path),
        "harness": used_harness,
        "agent_model": used_agent_model,
        "optimizer_harness": used_opt_harness,
        "optimizer_model": used_opt_model,
        "judge": used_judge,
        "edited": result.edited,
        "changed_files": list(changed_paths(editable.files, result.best_files)),
        "split": {
            "train": train_ids,
            "held_out": held_ids,
        },
        "before": dict(before_summary),
        "after": dict(after_summary),
        "before_run_ids": before_ids,
        "after_run_ids": after_ids,
        "rounds": [
            {
                "round": r.round_no,
                "status": r.status,
                "reason": r.reason,
                "hypothesis": r.hypothesis,
                "general_rule": r.general_rule,
                "changed_files": list(r.changed_files),
                "train_passed": r.train_passed,
                "train_total": r.train_total,
                "held_out_passed": r.held_out_passed,
                "held_out_total": r.held_out_total,
                "optimizer_model": r.optimizer_model,
            }
            for r in result.rounds
        ],
        "delta_command": delta_cmd,
        "filing_ready_command": filing_cmd,
        "filing_ready": filing_summary,
        "warnings": list(result.warnings),
        "regressions": list(result.regressions),
    }

    if resume is not None:
        report["resume"] = dict(resume)

    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out / "report.md").write_text(_format_markdown(report), encoding="utf-8")
    return report
