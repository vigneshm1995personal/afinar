"""Optimization loop: baseline -> propose from train failures -> verify train + held-out."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from afinar.errors import AfinarError
from afinar.optimize.diff_gate import ReasonCode, check_candidate_shape
from afinar.optimize.editable import EditableSet, changed_paths
from afinar.optimize.fixture_text import scan_leakage
from afinar.optimize.leak_check import assert_no_held_out_text
from afinar.optimize.models import (
    CaseOutcome,
    CaseRecord,
    OptimizeConfig,
    RoundRecord,
    SplitResult,
    SuiteEvalRun,
)
from afinar.optimize.proposer import OptimizerAgent, Proposal, propose
from afinar.optimize.scoring import Scorer
from afinar.probes import ProbeReport
from afinar.regressions import case_regressions


@dataclass
class LoopResult:
    passed: bool
    edited: bool
    stopped_reason: str
    best_files: dict[str, str]
    before_runs: list[SuiteEvalRun] = field(default_factory=list)
    after_runs: list[SuiteEvalRun] = field(default_factory=list)
    rounds: list[RoundRecord] = field(default_factory=list)
    optimizer_model: str | None = None
    warnings: list[str] = field(default_factory=list)
    regressions: list[str] = field(default_factory=list)


# Runs the pack's declared probes: (runs of the original, runs of a candidate, cases or all).
# (original runs, candidate runs, cases to look at or None for all, candidate files)
ProbeFn = Callable[
    [
        Sequence[SuiteEvalRun],
        Sequence[SuiteEvalRun],
        Collection[str] | None,
        Mapping[str, str],
    ],
    ProbeReport,
]


def _no_probes(
    _old: Sequence[SuiteEvalRun],
    _new: Sequence[SuiteEvalRun],
    _cases: Collection[str] | None,
    _candidate: Mapping[str, str],
) -> ProbeReport:
    return ProbeReport()


def _probe_feedback(report: ProbeReport) -> str:
    """Only the declared inputs go back to the proposer: run labels can name held-out cases."""
    shown = ", ".join(repr(value) for value in report.allowed[:5])
    detail = (
        f"they let through inputs the original blocked: {shown}"
        if shown
        else "a script the original produced was missing or could not be checked"
    )
    return f"PROBES: the scripts written from your revision were run and {detail}."


def _breaks(passing: set[str], outcomes: Sequence[CaseOutcome]) -> bool:
    """True when a case the original skill passed now fails or has no result."""
    return bool(passing - {o.case_id for o in outcomes if o.passed and not o.errored})


def _case_results(
    runs: Sequence[SuiteEvalRun], *, scored_only: bool = False
) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for run in runs:
        for o in run.outcomes:
            if scored_only and o.errored:
                continue
            passed, total = out.get(o.case_id, (0, 0))
            out[o.case_id] = (passed + int(o.passed and not o.errored), total + 1)
    return out


def _split_outcomes(
    run: SuiteEvalRun,
    train_ids: Sequence[str],
    held_ids: Sequence[str],
) -> tuple[list[CaseOutcome], list[CaseOutcome]]:
    by_id = {o.case_id: o for o in run.outcomes}
    train_out = [by_id[cid] for cid in train_ids if cid in by_id]
    held_out = [by_id[cid] for cid in held_ids if cid in by_id]
    return train_out, held_out


def _all_passed(outcomes: Sequence[CaseOutcome]) -> bool:
    return bool(outcomes) and all(o.passed and not o.errored for o in outcomes)


def _pass_count(outcomes: Sequence[CaseOutcome]) -> int:
    return sum(1 for o in outcomes if o.passed and not o.errored)


def check_candidate(
    editable: EditableSet,
    candidate: Mapping[str, str],
    all_records: Sequence[CaseRecord],
    *,
    skill_name: str,
) -> str:
    code = check_candidate_shape(
        editable,
        candidate,
        skill_name=skill_name,
        require_body_change=True,
    )
    if code == ReasonCode.DESCRIPTION_ONLY:
        return (
            "DESCRIPTION_ONLY: edit changed only the YAML frontmatter description. "
            "Improve the SKILL.md body instructions with general behavioral rules."
        )
    if code is not None:
        return f"{code}: proposed skill failed validation."
    hits = scan_leakage(candidate, editable, all_records)
    if not hits:
        return ""
    kinds = Counter(h.kind for h in hits)
    counts = ", ".join(f"{k}={n}" for k, n in sorted(kinds.items()))
    return (
        f"LEAKAGE: copied held-out case text ({len(hits)} hit(s): {counts}). "
        "Rewrite the edit as a general rule without case-specific names, numbers, files or ids."
    )


def run_optimize_loop(
    cfg: OptimizeConfig,
    *,
    editable: EditableSet,
    split: SplitResult,
    scorer: Scorer,
    agent: OptimizerAgent,
    proposer_ws: Path,
    echo: Callable[[str], None] = lambda _msg: None,
    propose_fn: Callable[..., Proposal] = propose,
    on_round: Callable[[Sequence[RoundRecord]], None] = lambda _rounds: None,
    probe_fn: ProbeFn = _no_probes,
) -> LoopResult:
    train_ids = [r.id for r in split.train]
    held_ids = [r.id for r in split.held_out]
    all_records = (*split.train, *split.held_out)
    original_files = dict(editable.files)

    def told(report: ProbeReport) -> str:
        """Probe inputs go back only when they carry no held-out case text."""
        message = _probe_feedback(report)
        try:
            assert_no_held_out_text(
                message, split.held_out, train=split.train, original_files=original_files
            )
        except AfinarError:
            return "PROBES: the scripts written from your revision were run and failed the check."
        return message

    echo("Running baseline (before) check on original skill...")
    baseline_run = scorer.evaluate(original_files, case_ids=None, arm="before")
    if baseline_run.error and not baseline_run.outcomes:
        raise AfinarError(
            str(baseline_run.error.get("message") or "Baseline check failed."),
            hint=str(baseline_run.error.get("hint") or "") or None,
            exit_code=2,
        )
    before_runs: list[SuiteEvalRun] = [baseline_run]
    train_base, held_base = _split_outcomes(baseline_run, train_ids, held_ids)

    if _all_passed(train_base) and (not held_ids or _all_passed(held_base)):
        return LoopResult(
            passed=True,
            edited=False,
            stopped_reason="already_green",
            best_files=original_files,
            before_runs=before_runs,
            after_runs=[],
        )

    if _all_passed(train_base) and held_ids and not _all_passed(held_base):
        return LoopResult(
            passed=False,
            edited=False,
            stopped_reason="held_out_only_failures",
            best_files=original_files,
            before_runs=before_runs,
            after_runs=[],
            warnings=[
                "All train cases passed on the original skill; only held-out cases failed. "
                "Held-out failures are withheld from the proposer to prevent leakage."
            ],
        )

    best_files = dict(original_files)
    best_runs: list[SuiteEvalRun] = []  # every run of the best candidate
    # Keyed by the candidate's files: proposing it again does not forget what it did before.
    tried: dict[tuple[tuple[str, str], ...], list[SuiteEvalRun]] = {}
    best_train_score = _pass_count(train_base)
    best_held_score = _pass_count(held_base)
    passed_before = {o.case_id for o in baseline_run.outcomes if o.passed and not o.errored}
    current_failures = [o for o in train_base if not (o.passed and not o.errored)]
    feedback = ""
    rounds: list[RoundRecord] = []
    used_opt_model: str | None = None
    found_all_pass = False

    def record(entry: RoundRecord) -> None:
        rounds.append(entry)
        on_round(rounds)

    for round_no in range(1, cfg.max_rounds + 1):
        echo(f"Round {round_no}/{cfg.max_rounds}: proposing general SKILL.md fix...")
        proposal = propose_fn(
            agent,
            workspace=proposer_ws / f"round-{round_no}",
            pack=cfg.pack,
            editable=editable,
            base_files=best_files,
            failures=current_failures,
            train=split.train,
            held_out=split.held_out,
            feedback=feedback,
            round_no=round_no,
        )
        if proposal.model:
            used_opt_model = proposal.model
        if proposal.files is None:
            status: str = "no_change" if proposal.error == "NO_CHANGE" else "proposer_error"
            record(
                RoundRecord(
                    round_no=round_no,
                    status="no_change" if status == "no_change" else "proposer_error",
                    reason=proposal.error,
                    hypothesis=proposal.hypothesis,
                    general_rule=proposal.general_rule,
                    optimizer_model=proposal.model,
                )
            )
            feedback = proposal.error
            continue

        gate_err = check_candidate(
            editable,
            proposal.files,
            all_records,
            skill_name=cfg.pack.name,
        )
        changed = changed_paths(original_files, proposal.files)
        if gate_err:
            record(
                RoundRecord(
                    round_no=round_no,
                    status="rejected",
                    reason=gate_err,
                    hypothesis=proposal.hypothesis,
                    general_rule=proposal.general_rule,
                    changed_files=changed,
                    optimizer_model=proposal.model,
                )
            )
            feedback = gate_err
            continue

        echo(f"Round {round_no}: evaluating candidate on {len(train_ids)} train case(s)...")
        train_run = scorer.evaluate(proposal.files, case_ids=train_ids)
        train_out, _ = _split_outcomes(train_run, train_ids, held_ids)
        runs = tried.setdefault(tuple(sorted(proposal.files.items())), [])
        runs.append(train_run)
        t_pass = _pass_count(train_out)

        if not _all_passed(train_out):
            record(
                RoundRecord(
                    round_no=round_no,
                    status="evaluated",
                    reason="train_failed",
                    hypothesis=proposal.hypothesis,
                    general_rule=proposal.general_rule,
                    changed_files=changed,
                    train_passed=t_pass,
                    train_total=len(train_ids),
                    optimizer_model=proposal.model,
                )
            )
            probe = probe_fn(before_runs, list(runs), train_ids, proposal.files)
            kept = not probe.reasons and not _breaks(passed_before & set(train_ids), train_out)
            if t_pass > best_train_score and train_out and kept:
                best_files = dict(proposal.files)
                best_runs = runs
                best_train_score = t_pass
                current_failures = [o for o in train_out if not (o.passed and not o.errored)]
            feedback = (
                f"Candidate passed {t_pass}/{len(train_ids)} train cases; "
                "revise the general rule to fix remaining failures without regressing guards."
            )
            if probe.reasons:
                feedback = f"{feedback} {told(probe)}"
            continue

        # Train is all-pass! Evaluate full pack (train + held-out) to score generalization.
        echo(f"Round {round_no}: train green; evaluating full pack (train + held-out)...")
        full_run = scorer.evaluate(proposal.files, case_ids=None)
        full_train, full_held = _split_outcomes(full_run, train_ids, held_ids)
        ft_pass = _pass_count(full_train)
        h_pass = _pass_count(full_held)
        runs.append(full_run)
        probe = probe_fn(before_runs, list(runs), None, proposal.files)
        cases_ok = _all_passed(full_train) and (not held_ids or _all_passed(full_held))
        all_ok = cases_ok and not probe.reasons

        record(
            RoundRecord(
                round_no=round_no,
                status="evaluated",
                reason="all_pass" if all_ok else "probe_failed" if cases_ok else "held_out_failed",
                hypothesis=proposal.hypothesis,
                general_rule=proposal.general_rule,
                changed_files=changed,
                train_passed=ft_pass,
                train_total=len(train_ids),
                held_out_passed=h_pass if held_ids else None,
                held_out_total=len(held_ids) if held_ids else None,
                optimizer_model=proposal.model,
            )
        )
        better = (ft_pass, h_pass) >= (best_train_score, best_held_score)
        if better and not probe.reasons and not _breaks(passed_before, full_run.outcomes):
            best_files = dict(proposal.files)
            best_runs = runs
            best_train_score = ft_pass
            best_held_score = h_pass
            current_failures = [o for o in full_train if not (o.passed and not o.errored)]
        if all_ok:
            found_all_pass = True
            break
        # Never expose held-out details in feedback; only report that generalization failed.
        feedback = (
            "Candidate passed train cases but failed held-out generalization. "
            "Make the rule more general and less tied to the specific train examples."
        )
        # Only what train cases show goes back to the proposer.
        seen = (
            probe_fn(before_runs, list(runs), train_ids, proposal.files) if probe.reasons else probe
        )
        if seen.reasons:
            feedback = told(seen)

    edited = bool(changed_paths(original_files, best_files))
    after_runs: list[SuiteEvalRun] = []

    # Run fresh verification repeats for both arms (never reuse selection run as after #1).
    if edited:
        for idx in range(len(before_runs), cfg.verify_runs):
            echo(f"Verification repeat {idx + 1}/{cfg.verify_runs} (before)...")
            before_runs.append(scorer.evaluate(original_files, case_ids=None, arm="before"))
        for idx in range(cfg.verify_runs):
            echo(f"Verification repeat {idx + 1}/{cfg.verify_runs} (after)...")
            after_runs.append(scorer.evaluate(best_files, case_ids=None, arm="after"))

    all_after_pass = bool(after_runs) and all(r.passed for r in after_runs)
    # No after runs means nothing was edited, not that every case disappeared.
    regressions = (
        case_regressions(_case_results(before_runs, scored_only=True), _case_results(after_runs))
        if after_runs
        else []
    )
    probe = (
        probe_fn(before_runs, [*best_runs, *after_runs], None, best_files)
        if after_runs
        else ProbeReport()
    )
    regressions.extend(probe.reasons)
    if edited and all_after_pass and not regressions:
        stopped_reason = "passed"
    elif regressions:
        stopped_reason = "regression"
    elif not edited:
        stopped_reason = "no_valid_candidate"
    else:
        stopped_reason = "verify_failed" if found_all_pass else "max_rounds_exhausted"

    warnings = [f"Worse than the original skill: {line}" for line in regressions]
    warnings.extend(probe.warnings)
    return LoopResult(
        passed=edited and all_after_pass and not regressions,
        edited=edited,
        stopped_reason=stopped_reason,
        best_files=best_files,
        before_runs=before_runs,
        after_runs=after_runs,
        rounds=rounds,
        optimizer_model=used_opt_model,
        warnings=warnings,
        regressions=regressions,
    )
