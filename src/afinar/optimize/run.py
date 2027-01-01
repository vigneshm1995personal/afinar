"""Top-level orchestration for afinar optimize."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

from afinar.errors import AfinarError
from afinar.optimize.cases import load_case_records, split_cases
from afinar.optimize.editable import EditableSet, load_editable_set
from afinar.optimize.leak_check import preflight_leak_check
from afinar.optimize.loop import run_optimize_loop
from afinar.optimize.models import OptimizeConfig, OptimizeOutcome, OptimizeStatus, SplitResult
from afinar.optimize.proposer import HarnessOptimizerAgent, OptimizerAgent
from afinar.optimize.report import REPORT_SCHEMA, write_optimize_outputs
from afinar.optimize.scoring import GateScorer, Scorer


def validate_config(cfg: OptimizeConfig) -> None:
    if cfg.max_rounds < 0 or cfg.max_rounds > 20:
        raise AfinarError("--max-rounds must be between 0 and 20.", exit_code=2)
    if cfg.verify_runs < 1 or cfg.verify_runs > 10:
        raise AfinarError("--verify-runs must be between 1 and 10.", exit_code=2)
    if cfg.holdout < 0.0 or cfg.holdout >= 1.0:
        raise AfinarError("--holdout must be in [0.0, 1.0).", exit_code=2)


def preflight(cfg: OptimizeConfig) -> tuple[EditableSet, SplitResult]:
    validate_config(cfg)
    editable = load_editable_set(cfg.pack)
    if "SKILL.md" not in editable.files:
        raise AfinarError(f"No readable SKILL.md in {cfg.pack}.", exit_code=2)
    _pack, records = load_case_records(
        cfg.pack,
        guard_overrides=cfg.guard,
        trap_overrides=cfg.trap,
    )
    split = split_cases(records, holdout=cfg.holdout, seed=cfg.seed)
    preflight_leak_check(
        train=split.train,
        held_out=split.held_out,
        editable_files=editable.files,
    )
    return editable, split


def build_plan(cfg: OptimizeConfig, editable: EditableSet, split: SplitResult) -> dict[str, object]:
    return {
        "schema": REPORT_SCHEMA,
        "dry_run": True,
        "command": cfg.command,
        "pack": str(cfg.pack),
        "out_dir": str(cfg.out),
        "harness": cfg.harness,
        "agent_model": cfg.model,
        "optimizer_harness": cfg.optimizer_harness or cfg.harness,
        "optimizer_model": cfg.optimizer_model or cfg.model,
        "max_rounds": cfg.max_rounds,
        "verify_runs": cfg.verify_runs,
        "holdout": cfg.holdout,
        "seed": cfg.seed,
        "editable_files": sorted(editable.files),
        "split": {
            "train": [r.id for r in split.train],
            "held_out": [r.id for r in split.held_out],
        },
        "preflight_leak_check": "passed",
    }


def run_optimize(
    cfg: OptimizeConfig,
    *,
    scorer: Scorer | None = None,
    agent: OptimizerAgent | None = None,
    echo: Callable[[str], None] = lambda _msg: None,
) -> OptimizeOutcome:
    editable, split = preflight(cfg)
    if cfg.dry_run:
        plan = build_plan(cfg, editable, split)
        return OptimizeOutcome(
            status="dry_run",
            exit_code=0,
            stopped_reason="dry_run",
            out_dir=cfg.out,
            plan=plan,
        )

    active_scorer = scorer or GateScorer(cfg)
    active_agent = agent or HarnessOptimizerAgent(
        project_root=cfg.root,
        harness_name=cfg.optimizer_harness or cfg.harness,
        model=cfg.optimizer_model or cfg.model,
        timeout_sec=cfg.timeout or 300,
        protected_roots=(cfg.pack.resolve(),),
    )

    with tempfile.TemporaryDirectory(prefix="afinar-opt-proposer-") as tmp:
        loop_result = run_optimize_loop(
            cfg,
            editable=editable,
            split=split,
            scorer=active_scorer,
            agent=active_agent,
            proposer_ws=Path(tmp).resolve(),
            echo=echo,
        )

    report = write_optimize_outputs(
        cfg,
        editable=editable,
        split=split,
        result=loop_result,
    )
    status: OptimizeStatus = "pass" if loop_result.passed else "fail"
    return OptimizeOutcome(
        status=status,
        exit_code=0 if loop_result.passed else 1,
        stopped_reason=loop_result.stopped_reason,
        out_dir=cfg.out.expanduser().resolve(),
        report=report,
    )
