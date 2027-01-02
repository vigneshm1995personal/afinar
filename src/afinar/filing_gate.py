"""Filing readiness: is there enough clean before/after evidence to file upstream?

Read-only over pack history. Never runs an agent, never writes history.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict

import yaml

from afinar.case_pack.models import CASES_REL
from afinar.case_pack.store import load_case_pack
from afinar.deploy_gate import row_is_tryout
from afinar.errors import WORKSPACE_ESCAPE_MESSAGE, AfinarError
from afinar.history import latest_human_verdicts, load_all_history
from afinar.pack_io import is_pack_file, read_pack_text
from afinar.paths import is_skill_pack
from afinar.regressions import case_regressions
from afinar.safeguards import SafeguardVerdict

ARMS: tuple[str, str] = ("before", "after")
RUN_BUCKET = "__run__"
ESCAPE_MARKER = "files outside its workspace"
_REF_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[0-9]+$")
_VALID_TASK_STATUS = frozenset({"pass", "fail", "unsure"})

HistoryRow = Mapping[str, object]
TaskRow = Mapping[str, object]
HumanVerdict = Mapping[str, object]


class _ExcludedDict(TypedDict):
    empty: int
    escaped: int
    error: int


class _ArmCaseDict(TypedDict):
    counted: int
    passed: int
    failed: int
    excluded: _ExcludedDict


class _UnassignedDict(TypedDict):
    run_id: str
    case_id: str | None
    ts: str | None
    reason: str


class _GuardDict(TypedDict):
    cases: list[str]
    ok: bool


class _TrapDict(TypedDict):
    cases: list[str]
    before_passed: int
    after_passed: int
    already_passed_before: list[str]
    before_counted: int
    after_counted: int


class FilingReportDict(TypedDict):
    ready: bool
    reasons: list[str]
    arms: dict[str, dict[str, _ArmCaseDict]]
    guard: _GuardDict
    trap: _TrapDict
    unassigned_runs: list[_UnassignedDict]
    human_verdicts_used: int
    warnings: list[str]
    min_runs: int
    ref: str | None


@dataclass
class ExcludedCounts:
    empty: int = 0
    escaped: int = 0
    error: int = 0


@dataclass
class CaseArmCounts:
    counted: int = 0
    passed: int = 0
    failed: int = 0
    excluded: ExcludedCounts = field(default_factory=ExcludedCounts)


@dataclass(frozen=True)
class GuardSummary:
    cases: list[str]
    ok: bool


@dataclass(frozen=True)
class TrapSummary:
    cases: list[str]
    before_passed: int
    after_passed: int
    before_counted: int
    after_counted: int
    already_passed_before: list[str]


@dataclass(frozen=True)
class UnassignedRun:
    run_id: str
    case_id: str | None
    ts: str | None
    reason: str


@dataclass(frozen=True)
class FilingReport:
    ready: bool
    reasons: list[str]
    arms: dict[str, dict[str, CaseArmCounts]]
    guard: GuardSummary
    trap: TrapSummary
    unassigned_runs: list[UnassignedRun]
    human_verdicts_used: int
    warnings: list[str]
    min_runs: int
    ref: str | None

    def to_dict(self) -> FilingReportDict:
        def _arm_case(_case_id: str, counts: CaseArmCounts) -> _ArmCaseDict:
            return {
                "counted": counts.counted,
                "passed": counts.passed,
                "failed": counts.failed,
                "excluded": {
                    "empty": counts.excluded.empty,
                    "escaped": counts.excluded.escaped,
                    "error": counts.excluded.error,
                },
            }

        arms_out: dict[str, dict[str, _ArmCaseDict]] = {}
        for arm in ARMS:
            arms_out[arm] = {
                cid: _arm_case(cid, counts)
                for cid, counts in sorted(self.arms.get(arm, {}).items())
            }
        return {
            "ready": self.ready,
            "reasons": list(self.reasons),
            "arms": arms_out,
            "guard": {"cases": list(self.guard.cases), "ok": self.guard.ok},
            "trap": {
                "cases": list(self.trap.cases),
                "before_passed": self.trap.before_passed,
                "after_passed": self.trap.after_passed,
                "already_passed_before": list(self.trap.already_passed_before),
                "before_counted": self.trap.before_counted,
                "after_counted": self.trap.after_counted,
            },
            "unassigned_runs": [
                {
                    "run_id": u.run_id,
                    "case_id": u.case_id,
                    "ts": u.ts,
                    "reason": u.reason,
                }
                for u in self.unassigned_runs
            ],
            "human_verdicts_used": self.human_verdicts_used,
            "warnings": list(self.warnings),
            "min_runs": self.min_runs,
            "ref": self.ref,
        }


def _human_verdict_index(pack_root: Path) -> dict[tuple[str, str | None], HumanVerdict]:
    """Adapter over history.latest_human_verdicts (Item 1). Single place that knows its shape."""
    return {key: dict(val) for key, val in latest_human_verdicts(pack_root).items()}


def _raw_case_tags(pack_root: Path) -> dict[str, frozenset[str]]:
    if not is_pack_file(pack_root, CASES_REL):
        return {}
    load_case_pack(pack_root)
    raw = yaml.safe_load(read_pack_text(pack_root, CASES_REL)) or {}
    tags: dict[str, frozenset[str]] = {}
    for item in raw.get("cases") or []:
        if not isinstance(item, dict):
            continue
        cid = item.get("id")
        if not isinstance(cid, str) or not cid.strip():
            continue
        raw_tags = item.get("tags")
        norm: set[str] = set()
        if isinstance(raw_tags, str):
            norm.add(raw_tags.strip().lower())
        elif isinstance(raw_tags, list):
            for t in raw_tags:
                if isinstance(t, str) and t.strip():
                    norm.add(t.strip().lower())
        tags[cid] = frozenset(norm)
    return tags


def _case_ids_from_history(run_rows: Sequence[HistoryRow]) -> set[str]:
    ids: set[str] = set()
    for row in run_rows:
        report = row.get("report")
        if not isinstance(report, dict):
            continue
        tasks = report.get("tasks")
        if not isinstance(tasks, list):
            continue
        for task in tasks:
            if isinstance(task, dict) and task.get("id") is not None:
                ids.add(str(task["id"]))
    return ids


def _validate_inputs(
    pack_root: Path,
    *,
    ref: str | None,
    min_runs: int,
    guard_cases: Sequence[str],
    trap_cases: Sequence[str],
    before_runs: Sequence[str],
    after_runs: Sequence[str],
    all_run_ids: set[str],
) -> None:
    if not is_skill_pack(pack_root) and not is_pack_file(pack_root, "SKILL.md"):
        raise AfinarError(
            f"Not a skill pack: {pack_root}",
            hint="Pass the folder that holds evals/ and SKILL.md.",
            exit_code=2,
        )
    if min_runs < 1:
        raise AfinarError("--min-runs must be at least 1.", exit_code=2)
    if ref is not None and not _REF_RE.match(ref):
        raise AfinarError(
            f"Invalid --ref {ref!r}",
            hint="Use owner/repo#N, for example acme/skills#42.",
            exit_code=2,
        )
    overlap = set(before_runs) & set(after_runs)
    if overlap:
        raise AfinarError(
            f"Run id(s) appear in both --before-run and --after-run: {', '.join(sorted(overlap))}",
            exit_code=2,
        )
    for rid in before_runs:
        if rid not in all_run_ids:
            raise AfinarError(
                f"Unknown --before-run {rid!r}",
                hint="Pass a run id from evals/history.",
                exit_code=2,
            )
    for rid in after_runs:
        if rid not in all_run_ids:
            raise AfinarError(
                f"Unknown --after-run {rid!r}",
                hint="Pass a run id from evals/history.",
                exit_code=2,
            )
    yaml_ids = set(_raw_case_tags(pack_root))
    hist_ids = _case_ids_from_history(
        [r for r in load_all_history(pack_root) if r.get("kind", "run") == "run"]
    )
    known_cases = yaml_ids | hist_ids
    for cid in guard_cases:
        if cid not in known_cases:
            raise AfinarError(f"Unknown --guard-case {cid!r}", exit_code=2)
    for cid in trap_cases:
        if cid not in known_cases:
            raise AfinarError(f"Unknown --trap-case {cid!r}", exit_code=2)


def _is_escape(row: HistoryRow, task: TaskRow | None) -> bool:
    raw_err = row.get("error")
    err: Mapping[str, object] = raw_err if isinstance(raw_err, dict) else {}
    if err.get("escaped_paths"):
        return True
    text = " ".join(str(err.get(k) or "") for k in ("message", "hint"))
    if WORKSPACE_ESCAPE_MESSAGE in text or ESCAPE_MARKER in text:
        return True
    if task is not None:
        failures = task.get("failures")
        if isinstance(failures, list):
            for f in failures:
                if ESCAPE_MARKER in str(f):
                    return True
    return False


def _effective_verdict(
    task: TaskRow | None,
    hv_case: HumanVerdict | None,
    hv_run: HumanVerdict | None,
) -> tuple[str | None, bool]:
    if hv_case is not None:
        v = hv_case.get("verdict")
        if v in ("pass", "fail"):
            return v, True
    elif hv_run is not None:
        v = hv_run.get("verdict")
        if v in ("pass", "fail"):
            return v, True
    if task is None:
        return None, False
    passed = task.get("passed")
    if passed is True:
        return "pass", False
    if passed is False:
        return "fail", False
    return None, False


def _resolve_arm(
    run_id: str,
    case_id: str | None,
    row: HistoryRow,
    hv_index: dict[tuple[str, str | None], HumanVerdict],
    before_runs: set[str],
    after_runs: set[str],
) -> str | None:
    if case_id is not None:
        hv_case = hv_index.get((run_id, case_id))
        if hv_case is not None:
            arm = hv_case.get("arm")
            if arm in ARMS:
                return arm
    hv_run = hv_index.get((run_id, None))
    if hv_run is not None:
        arm = hv_run.get("arm")
        if arm in ARMS:
            return arm
    arm = row.get("arm")
    if arm not in ARMS:
        cfg = row.get("config")
        if isinstance(cfg, dict):
            arm = cfg.get("arm")
    if arm in ARMS:
        return arm
    if run_id in before_runs:
        return "before"
    if run_id in after_runs:
        return "after"
    return None


def _bucket_for(
    row: HistoryRow,
    task: TaskRow | None,
    hv_case: HumanVerdict | None,
    hv_run: HumanVerdict | None,
) -> tuple[str, str | None, bool]:
    """Return bucket name, effective verdict, from_human for counted rows."""
    if _is_escape(row, task):
        return "escaped", None, False
    err = row.get("error")
    if isinstance(err, dict) and err:
        return "error", None, False
    if task is None:
        return "error", None, False
    if task.get("skipped"):
        return "error", None, False
    status = task.get("status")
    if status == "not scored" or (status is not None and status not in _VALID_TASK_STATUS):
        return "error", None, False
    judge = task.get("judge")
    if isinstance(judge, dict) and judge.get("status") == "error":
        return "error", None, False
    if "outputs" in task:
        raw_outputs = task.get("outputs")
        outputs = raw_outputs if isinstance(raw_outputs, list) else []
        has_output = any(
            isinstance(o, dict)
            and o.get("present")
            and ((o.get("size") or 0) > 0 or str(o.get("body") or "").strip())
            for o in outputs
        )
        raw_files = task.get("files")
        files = raw_files if isinstance(raw_files, list) else []
        if not has_output and not files:
            return "empty", None, False
    verdict, from_human = _effective_verdict(task, hv_case, hv_run)
    if verdict is None:
        return "error", None, False
    return "counted", verdict, from_human


def _role_label(case_id: str, guard_ids: list[str], trap_ids: list[str]) -> str:
    is_g = case_id in guard_ids
    is_t = case_id in trap_ids
    if is_g and is_t:
        return "guard/trap"
    if is_g:
        return "guard"
    return "trap"


def _dedupe_run_rows(run_rows: Sequence[HistoryRow]) -> list[HistoryRow]:
    latest: dict[str, HistoryRow] = {}
    for row in run_rows:
        rid = row.get("run_id")
        if isinstance(rid, str):
            latest[rid] = row
    return list(latest.values())


def evaluate_filing_readiness(
    pack_root: str | Path,
    *,
    ref: str | None = None,
    min_runs: int = 3,
    guard_cases: Sequence[str] = (),
    trap_cases: Sequence[str] = (),
    before_runs: Sequence[str] = (),
    after_runs: Sequence[str] = (),
    safeguards: SafeguardVerdict | None = None,
) -> FilingReport:
    root = Path(pack_root)
    rows = load_all_history(root, require_readable=True)
    all_runs = [r for r in rows if r.get("kind", "run") == "run"]
    skipped_previews = sum(1 for r in all_runs if row_is_tryout(r))
    raw_run_rows = [
        r
        for r in all_runs
        if not row_is_tryout(r)
        and not (
            isinstance(r.get("report"), dict) and r["report"].get("comparison_arm") == "no_skill"
        )
    ]
    all_run_ids = {str(r["run_id"]) for r in raw_run_rows if r.get("run_id")}
    before_set = set(before_runs)
    after_set = set(after_runs)
    _validate_inputs(
        root,
        ref=ref,
        min_runs=min_runs,
        guard_cases=guard_cases,
        trap_cases=trap_cases,
        before_runs=before_runs,
        after_runs=after_runs,
        all_run_ids=all_run_ids,
    )
    run_rows = _dedupe_run_rows(raw_run_rows)
    hv_index = _human_verdict_index(root)
    tags = _raw_case_tags(root)
    guard_ids = sorted({c for c, t in tags.items() if "guard" in t} | set(guard_cases))
    trap_ids = sorted({c for c, t in tags.items() if "trap" in t} | set(trap_cases))

    arms: dict[str, dict[str, CaseArmCounts]] = {arm: {} for arm in ARMS}
    for cid in sorted(set(guard_ids) | set(trap_ids)):
        for arm in ARMS:
            arms[arm][cid] = CaseArmCounts()

    unassigned: list[UnassignedRun] = []
    human_used = 0

    for row in run_rows:
        run_id = str(row["run_id"])
        report = row.get("report")
        units: list[tuple[str | None, TaskRow | None]] = []
        if isinstance(report, dict) and isinstance(report.get("tasks"), list):
            for task in report["tasks"]:
                if isinstance(task, dict) and task.get("id") is not None:
                    units.append((str(task["id"]), task))
        else:
            units.append((None, None))

        for case_id, task in units:
            resolved_arm = _resolve_arm(run_id, case_id, row, hv_index, before_set, after_set)
            if resolved_arm is None:
                raw_ts = row.get("ts")
                ts_val = raw_ts if isinstance(raw_ts, str) else None
                unassigned.append(UnassignedRun(run_id, case_id, ts_val, "no arm"))
                continue
            arm = resolved_arm
            hv_case = hv_index.get((run_id, case_id)) if case_id is not None else None
            hv_run = hv_index.get((run_id, None))
            bucket_key = case_id if case_id is not None else RUN_BUCKET
            if bucket_key not in arms[arm]:
                arms[arm][bucket_key] = CaseArmCounts()
            counts = arms[arm][bucket_key]
            bucket, verdict, from_human = _bucket_for(row, task, hv_case, hv_run)
            if bucket == "escaped":
                counts.excluded.escaped += 1
            elif bucket == "error":
                counts.excluded.error += 1
            elif bucket == "empty":
                counts.excluded.empty += 1
            else:
                counts.counted += 1
                if verdict == "pass":
                    counts.passed += 1
                else:
                    counts.failed += 1
                if from_human:
                    human_used += 1

    reasons: list[str] = []
    warnings: list[str] = []
    if skipped_previews:
        warnings.append(
            f"Ignored {skipped_previews} preview/tryout run(s); they never count toward filing."
        )

    def _cnt(arm: str, cid: str) -> CaseArmCounts:
        return arms[arm].get(cid, CaseArmCounts())

    guard_ok = bool(guard_ids)
    if not guard_ids:
        reasons.append('no guard case: tag a case "guard" or pass --guard-case <id>')
    else:
        for g in guard_ids:
            b, a = _cnt("before", g), _cnt("after", g)
            if b.counted == 0 or a.counted == 0:
                arm_name = "before" if b.counted == 0 else "after"
                reasons.append(f"guard {g}: no counted runs in the {arm_name} arm")
                guard_ok = False
            elif a.passed * 3 < a.counted * 2:
                reasons.append(
                    f"guard {g}: after pass rate {a.passed}/{a.counted} "
                    "is below the 2/3 minimum floor"
                )
                guard_ok = False
            elif a.passed * b.counted < b.passed * a.counted:
                reasons.append(
                    f"guard {g}: after pass rate {a.passed}/{a.counted} "
                    f"is lower than before {b.passed}/{b.counted}"
                )
                guard_ok = False

    for cid in sorted(set(guard_ids) | set(trap_ids)):
        role = _role_label(cid, guard_ids, trap_ids)
        for arm in ARMS:
            if (counted := _cnt(arm, cid).counted) < min_runs:
                reasons.append(
                    f"{role} {cid}: {counted} counted run(s) in the {arm} arm, need {min_runs}"
                )

    # Guards are reported above; no other case the old skill passed may get worse either.
    others = {c for arm in ARMS for c in arms[arm]} - set(guard_ids) - {RUN_BUCKET}
    before_results, after_results = (
        {c: (_cnt(arm, c).passed, _cnt(arm, c).counted) for c in others} for arm in ARMS
    )
    reasons.extend(f"regression {line}" for line in case_regressions(before_results, after_results))
    if safeguards is not None and safeguards.status == "loosened":
        reasons.append(f"safeguards: {safeguards.summary()}")
    elif safeguards is not None and safeguards.status == "unchecked":
        warnings.append(safeguards.summary())

    trap_before_passed = sum(_cnt("before", c).passed for c in trap_ids)
    trap_before_counted = sum(_cnt("before", c).counted for c in trap_ids)
    trap_after_passed = sum(_cnt("after", c).passed for c in trap_ids)
    trap_after_counted = sum(_cnt("after", c).counted for c in trap_ids)
    already = [c for c in trap_ids if _cnt("before", c).passed > 0]
    if not trap_ids:
        reasons.append('no trap case: tag a case "trap" or pass --trap-case <id>')
    else:
        consistent_fixed = any(
            b.counted > 0
            and a.counted > 0
            and b.passed * 2 < b.counted
            and a.passed * 3 >= a.counted * 2
            for b, a in ((_cnt("before", c), _cnt("after", c)) for c in trap_ids)
        )
        if trap_before_counted == 0 or trap_after_counted == 0:
            reasons.append("trap: no counted runs in one arm")
        elif trap_after_passed * trap_before_counted <= trap_before_passed * trap_after_counted:
            reasons.append(
                f"trap: after pass rate {trap_after_passed}/{trap_after_counted} "
                f"is not higher than before {trap_before_passed}/{trap_before_counted}"
            )
        elif not consistent_fixed:
            reasons.append(
                "trap: no previously failing trap passes consistently after the fix "
                "(need at least one trap below 1/2 before and at least 2/3 after)"
            )
        warnings.extend(
            f"trap {c} already passed {arms['before'][c].passed}/{arms['before'][c].counted} "
            "in the before arm (weak evidence)"
            for c in sorted(already)
        )

    unassigned.sort(key=lambda u: (u.run_id, u.case_id or ""))
    return FilingReport(
        ready=not reasons,
        reasons=reasons,
        arms=arms,
        guard=GuardSummary(cases=guard_ids, ok=guard_ok),
        trap=TrapSummary(
            cases=trap_ids,
            before_passed=trap_before_passed,
            after_passed=trap_after_passed,
            before_counted=trap_before_counted,
            after_counted=trap_after_counted,
            already_passed_before=sorted(already),
        ),
        unassigned_runs=unassigned,
        human_verdicts_used=human_used,
        warnings=warnings,
        min_runs=min_runs,
        ref=ref,
    )
