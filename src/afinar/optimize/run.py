"""Top-level orchestration for afinar optimize."""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Collection, Mapping, Sequence
from functools import partial
from pathlib import Path

from afinar.case_pack.store import load_case_pack
from afinar.errors import AfinarError
from afinar.guard_roots import extra_protected_roots
from afinar.optimize.cases import load_case_records, split_cases
from afinar.optimize.checkpoint import (
    Checkpoint,
    CheckpointScorer,
    checkpointed_propose,
    run_fingerprint,
)
from afinar.optimize.editable import EditableSet, load_editable_set
from afinar.optimize.leak_check import preflight_leak_check
from afinar.optimize.loop import ProbeFn, run_optimize_loop
from afinar.optimize.models import (
    OptimizeConfig,
    OptimizeOutcome,
    OptimizeStatus,
    SplitResult,
    SuiteEvalRun,
)
from afinar.optimize.proposer import HarnessOptimizerAgent, OptimizerAgent
from afinar.optimize.report import REPORT_SCHEMA, write_optimize_outputs
from afinar.optimize.scoring import GateScorer, Scorer
from afinar.pack import skill_pack_hash
from afinar.pack_schema import ArtifactProbe
from afinar.paths import is_skill_pack
from afinar.probe_sandbox import unavailable_reason
from afinar.probes import ProbeReport, RunUnit, compare_probes


def _validate_out_dir(cfg: OptimizeConfig) -> None:
    pack_resolved = cfg.pack.expanduser().resolve()
    out_resolved = cfg.out.expanduser().resolve()
    if (
        out_resolved == pack_resolved
        or out_resolved.is_relative_to(pack_resolved)
        or pack_resolved.is_relative_to(out_resolved)
    ):
        raise AfinarError(
            "Output directory must not overlap the source skill pack.",
            hint="Pass --out pointing to a separate folder outside the skill pack.",
            exit_code=2,
        )
    root_resolved = cfg.root.expanduser().resolve()
    for ancestor in (out_resolved, *out_resolved.parents):
        if (ancestor / "SKILL.md").is_file() or is_skill_pack(ancestor):
            raise AfinarError(
                "Output directory must be outside any skill pack.",
                hint="Pass --out outside skills/ and any folder containing SKILL.md.",
                exit_code=2,
            )
        if ancestor == root_resolved:
            break


def validate_config(cfg: OptimizeConfig) -> None:
    if cfg.max_rounds < 0 or cfg.max_rounds > 20:
        raise AfinarError("--max-rounds must be between 0 and 20.", exit_code=2)
    if cfg.verify_runs < 1 or cfg.verify_runs > 10:
        raise AfinarError("--verify-runs must be between 1 and 10.", exit_code=2)
    if cfg.holdout < 0.0 or cfg.holdout >= 1.0:
        raise AfinarError("--holdout must be in [0.0, 1.0).", exit_code=2)
    _validate_out_dir(cfg)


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
    blocked_here = unavailable_reason() if _declared_probes(cfg.pack) else None
    if blocked_here:
        raise AfinarError(
            f"This pack declares probes, but {blocked_here}.",
            hint="Run optimize on macOS, or remove `probes` from evals/cases.yaml.",
            exit_code=2,
        )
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


def _run_units(runs: Sequence[SuiteEvalRun], cases: Collection[str] | None) -> list[RunUnit]:
    units: list[RunUnit] = []
    for run in runs:
        errored = {o.case_id for o in run.outcomes if o.errored}
        tasks = (run.raw_report or {}).get("tasks")
        for task in tasks if isinstance(tasks, list) else []:
            case_id, outputs = str(task.get("id")), task.get("outputs")
            if cases is None or case_id in cases:
                label = f"run {run.run_id} (case {case_id})"
                rows = outputs if isinstance(outputs, list) else []
                units.append(RunUnit(label, case_id, rows, scored=task.get("id") not in errored))
    return units


def _declared_probes(pack: Path) -> list[ArtifactProbe]:
    loaded = load_case_pack(pack)
    return list(loaded.probes or []) if loaded else []


def _probe_fn(pack: Path) -> ProbeFn:
    probes = _declared_probes(pack)

    def check(
        old: Sequence[SuiteEvalRun],
        new: Sequence[SuiteEvalRun],
        cases: Collection[str] | None,
        candidate: Mapping[str, str],
    ) -> ProbeReport:
        if not probes:
            return ProbeReport()
        # A reference file can itself be a probed script, so the candidate's text wins.
        return compare_probes(
            probes,
            original_skill=pack,
            revised_skill=pack,
            original_runs=_run_units(old, cases),
            revised_runs=_run_units(new, cases),
            subset=cases is not None,
            revised_files=candidate,
        )

    return check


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

    pack_hash_before = skill_pack_hash(cfg.pack)
    out = cfg.out.expanduser().resolve()
    checkpoint = Checkpoint.open(out, run_fingerprint(cfg, split), resume=cfg.resume, pack=cfg.pack)
    base_scorer = scorer or GateScorer(cfg)
    active_agent = agent or HarnessOptimizerAgent(
        project_root=cfg.root,
        pack_root=cfg.pack,
        harness_name=cfg.optimizer_harness or cfg.harness,
        model=cfg.optimizer_model or cfg.model,
        timeout_sec=cfg.timeout or 300,
        # The checkpoint holds held-out results, which the proposer must never read.
        protected_roots=(cfg.pack.resolve(), checkpoint.path),
    )

    echo(f"Saving each step; if the run stops, continue with --resume {out}")
    try:
        active_scorer = CheckpointScorer(base_scorer, checkpoint)
        with (
            extra_protected_roots(checkpoint.path),
            tempfile.TemporaryDirectory(prefix="afinar-opt-proposer-") as tmp,
        ):
            loop_result = run_optimize_loop(
                cfg,
                editable=editable,
                split=split,
                scorer=active_scorer,
                agent=active_agent,
                proposer_ws=Path(tmp).resolve(),
                echo=echo,
                propose_fn=partial(checkpointed_propose, checkpoint),
                on_round=checkpoint.write_rounds,
                probe_fn=_probe_fn(cfg.pack),
            )

        if skill_pack_hash(cfg.pack) != pack_hash_before:
            raise AfinarError(
                "Source skill pack was modified during optimize.",
                exit_code=2,
            )

        warning = checkpoint.resume_warning()
        if warning:
            loop_result.warnings.append(warning)
        report = write_optimize_outputs(
            cfg,
            editable=editable,
            split=split,
            result=loop_result,
            resume=checkpoint.resume_summary(),
        )
    except BaseException as exc:
        checkpoint.interrupted(exc)
        if isinstance(exc, AfinarError) and checkpoint.saved_steps:
            saved = f"Finished steps are saved; continue with --resume {out}."
            exc.hint = f"{exc.hint}\n{saved}" if exc.hint else saved
        raise
    else:
        checkpoint.finish()
    finally:
        checkpoint.close()
    status: OptimizeStatus = "pass" if loop_result.passed else "fail"
    return OptimizeOutcome(
        status=status,
        exit_code=0 if loop_result.passed else 1,
        stopped_reason=loop_result.stopped_reason,
        out_dir=out,
        report=report,
    )
