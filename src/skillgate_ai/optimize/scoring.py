"""run_check scoring for optimize."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from skillgate_ai.errors import SkillGateError
from skillgate_ai.gate import CheckResult, run_check
from skillgate_ai.optimize.budget import SpendLedger
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import OptimizeConfig
from skillgate_ai.optimize.layout import OptimizeLayout, eval_env
from skillgate_ai.optimize.pack_prep import write_eval_pack

RunCheckFn = Callable[..., CheckResult]


WORKSPACE_ESCAPE_REASON = "workspace_escape"


@dataclass
class CaseRun:
    case_id: str
    run_index: int
    passed: bool
    det_passed: bool
    errored: bool
    failures: tuple[str, ...]
    judge_reasons: tuple[str, ...]
    outputs: tuple[Mapping[str, Any], ...]
    transcript_tail: str
    tokens_in: int | None
    tokens_out: int | None
    tokens_total: int | None
    agent_cost_usd: float | None
    judge_cost_usd: float | None
    latency_sec: float
    model: str | None
    read_paths: tuple[str, ...] = ()
    judge_status: str = ""
    gate_exit_code: int | None = None
    unscored_reason: str = ""
    extra_failures: tuple[str, ...] = ()
    second: Any | None = None
    from_cache: bool = False
    key_scores: tuple[Mapping[str, Any], ...] = ()
    confidence_score: float = 0.0
    confidence_source: str = "binary"


@dataclass
class Scorer:
    layout: OptimizeLayout
    cfg: OptimizeConfig
    ledger: SpendLedger
    runs: int
    source: Any
    runner: RunCheckFn = run_check
    clock: Callable[[], float] = time.monotonic
    cache: dict[tuple[str, str, str, int], CaseRun] = field(default_factory=dict)
    store: Any | None = None
    store_sha: str = ""

    def score(
        self,
        files: Mapping[str, str],
        cases: Sequence[CaseRecord],
        *,
        model: str | None = None,
        indices: Sequence[int] | None = None,
        harness: str | None = None,
        run_usd: float | None = None,
        fresh: bool = False,
    ) -> list[CaseRun]:
        from skillgate_ai.optimize.editable import candidate_sha

        sha = candidate_sha(files)
        raw_model = model or self.cfg.agent_model or ""
        mkey = raw_model if harness is None else f"{harness}:{raw_model}"
        idxs = list(range(self.runs)) if indices is None else list(indices)
        for i in idxs:
            if i < 0 or i >= self.runs:
                raise ValueError(f"run index {i} out of range 0..{self.runs - 1}")
        out: list[CaseRun] = []
        for rec in cases:
            for run_index in idxs:
                key = (sha, rec.id, mkey, run_index)
                if not fresh:
                    if key in self.cache:
                        out.append(self.cache[key])
                        continue
                    if harness is None and self.store is not None and sha == self.store_sha:
                        hit = self.store.get(rec, run_index, model)
                        if hit is not None:
                            if (
                                self.cfg.goal == "ladder"
                                and hit.key_scores == ()
                                and not hit.errored
                            ):
                                hit = None
                            if hit is not None:
                                self.cache[key] = hit
                                out.append(hit)
                                continue
                self.ledger.check("agent_run", agent_run_usd=run_usd)
                pack = self.layout.eval_root / "skills" / rec.skill
                write_eval_pack(
                    pack,
                    source=self.source,
                    files=files,
                    cases=[rec],
                    extra_files=dict(rec.files),
                )
                run = self._execute(pack, rec.id, run_index, model, harness=harness)
                if not fresh:
                    self.cache[key] = run
                    if (
                        harness is None
                        and self.store is not None
                        and sha == self.store_sha
                        and run.unscored_reason != WORKSPACE_ESCAPE_REASON
                    ):
                        self.store.put(rec, run_index, model, run)
                out.append(run)
        self._abort_if_unreliable(out)
        return out

    def cached_runs(
        self,
        files: Mapping[str, str],
        cases: Sequence[CaseRecord],
        *,
        model: str | None = None,
    ) -> list[CaseRun]:
        from skillgate_ai.optimize.editable import candidate_sha

        sha = candidate_sha(files)
        out: list[CaseRun] = []
        for rec in cases:
            for run_index in range(self.runs):
                key = (sha, rec.id, model or "", run_index)
                cached = self.cache.get(key)
                if cached is not None:
                    out.append(cached)
        return out

    def score_sibling(
        self,
        files: Mapping[str, str],
        sibling: Any,
        cases: Sequence[CaseRecord],
        *,
        indices: Sequence[int] | None = None,
    ) -> list[CaseRun]:
        from pathlib import Path

        from skillgate_ai.optimize.editable import candidate_sha
        from skillgate_ai.optimize.pack_prep import write_sibling_suite

        sha = f"{Path(sibling).name}:{candidate_sha(files)}"
        idxs = list(range(self.runs)) if indices is None else list(indices)
        for i in idxs:
            if i < 0 or i >= self.runs:
                raise ValueError(f"run index {i} out of range 0..{self.runs - 1}")
        out: list[CaseRun] = []
        for rec in cases:
            for run_index in idxs:
                key = (sha, rec.id, "", run_index)
                if key in self.cache:
                    out.append(self.cache[key])
                    continue
                self.ledger.check("agent_run")
                target = write_sibling_suite(
                    self.layout.eval_root,
                    sibling=Path(sibling),
                    source=Path(self.source),
                    files=files,
                    rec=rec,
                )
                run = self._execute(target, rec.id, run_index, None)
                self.cache[key] = run
                out.append(run)
        self._abort_if_unreliable(out)
        return out

    def _execute(
        self,
        target: Any,
        rec_id: str,
        run_index: int,
        model: str | None,
        *,
        harness: str | None = None,
    ) -> CaseRun:
        started = self.clock()
        with eval_env(self.layout):
            result = self.runner(
                target,
                harness=harness or self.cfg.harness,
                model=model or self.cfg.agent_model,
                root=self.layout.eval_root,
                source="cli",
                run_id=uuid.uuid4().hex[:12],
                timeout=self.cfg.timeout,
            )
        latency = self.clock() - started
        run = _case_run_from_result(rec_id, run_index, result, latency, model)
        self._charge_run(run)
        escaped = None
        if isinstance(result.error, dict):
            raw = result.error.get("escaped_paths")
            if isinstance(raw, (list, tuple)) and raw:
                escaped = raw
        if escaped:
            run.passed = False
            run.errored = True
            run.unscored_reason = WORKSPACE_ESCAPE_REASON
            from skillgate_ai.optimize.confidence import run_score

            run.confidence_score, run.confidence_source = run_score(False, True, run.key_scores)
            return run
        return run

    def _charge_run(self, run: CaseRun) -> None:
        from skillgate_ai.optimize.budget import LedgerEntry

        self.ledger.charge(
            LedgerEntry(
                kind="agent_run",
                usd=float(run.agent_cost_usd or 0.0),
                tokens=int(run.tokens_total or 0),
                estimated=False,
                label=run.case_id,
            )
        )

    def _abort_if_unreliable(self, runs: list[CaseRun]) -> None:
        if not runs:
            return
        err = sum(1 for r in runs if r.errored)
        if err / len(runs) > 0.25:
            raise SkillGateError("Too many errored runs in batch.", exit_code=2)


_TRANSCRIPT_TAIL_CHARS = 4000


def append_train_failure_runs(state: Any, runs: Sequence[CaseRun]) -> None:
    train_ids = {r.id for r in state.all_records if r.split == "train"}
    seen = {(r.case_id, r.run_index) for r in state.failure_runs}
    refs: list[str] = list(getattr(state, "reference_files_read", []) or [])
    for run in runs:
        if run.case_id not in train_ids or run.passed or run.errored:
            continue
        key = (run.case_id, run.run_index)
        if key in seen:
            continue
        state.failure_runs.append(run)
        seen.add(key)
        for path in run.read_paths:
            if path not in refs:
                refs.append(path)
    state.reference_files_read = refs


def _first_task(result: CheckResult) -> Any | None:
    if not result.report:
        return None
    rep = result.report
    raw_tasks = rep.get("tasks", []) if isinstance(rep, dict) else (rep.tasks or [])
    return raw_tasks[0] if raw_tasks else None


def _task_get(task: Any, name: str, default: Any = None) -> Any:
    if isinstance(task, dict):
        return task.get(name, default)
    return getattr(task, name, default)


def _report_attr(result: CheckResult, name: str) -> bool | None:
    if not result.report:
        return None
    rep = result.report
    val = rep.get(name) if isinstance(rep, dict) else getattr(rep, name, None)
    if val is None:
        return None
    return bool(val)


def _judge_blob(task: Any | None) -> Mapping[str, object]:
    if task is None:
        return {}
    judge = _task_get(task, "judge") or {}
    return judge if isinstance(judge, dict) else {}


def _resolve_case_pass(
    result: CheckResult, task: Any | None
) -> tuple[bool, bool, str, str, int | None]:
    """Return passed, errored, judge_status, unscored_reason, gate_exit_code."""
    gate_exit = int(result.exit_code)
    judge = _judge_blob(task)
    judge_status = str(judge.get("status") or "")
    unscored_reason = ""
    if result.error and result.report is None:
        msg = ""
        if isinstance(result.error, dict):
            msg = str(result.error.get("message", ""))
        return False, True, judge_status or "error", msg, gate_exit

    task_passed = _task_get(task, "passed") if task is not None else None
    judge_passed = judge.get("passed")
    quality_unscored = bool(judge.get("quality_unscored"))
    judge_verdict = judge_passed if isinstance(judge_passed, bool) else None

    unscored = (
        judge_status == "skip" or quality_unscored or (gate_exit == 2 and judge_verdict is None)
    )
    if unscored:
        reason = str(judge.get("reason") or "")
        if not reason:
            reasons = judge.get("reasons") or []
            if isinstance(reasons, list) and reasons:
                reason = str(reasons[0])
        if not reason and isinstance(result.error, dict):
            reason = str(result.error.get("message", ""))
        unscored_reason = reason or "quality unscored"
        return False, True, judge_status or "skip", unscored_reason, gate_exit

    if task_passed is True:
        return True, False, judge_status or "completed", "", gate_exit
    if task_passed is False:
        return False, False, judge_status or "completed", "", gate_exit

    if judge_passed is True:
        return True, False, judge_status or "completed", "", gate_exit
    if judge_passed is False:
        return False, False, judge_status or "completed", "", gate_exit

    if judge_status == "error" or quality_unscored or gate_exit == 2:
        reason = str(judge.get("reason") or "")
        if not reason:
            reasons = judge.get("reasons") or []
            if isinstance(reasons, list) and reasons:
                reason = str(reasons[0])
        if not reason and isinstance(result.error, dict):
            reason = str(result.error.get("message", ""))
        unscored_reason = reason or "quality unscored"
        return False, True, judge_status or "error", unscored_reason, gate_exit

    report_passed = _report_attr(result, "passed")
    if report_passed is not None:
        return bool(report_passed), False, judge_status, "", gate_exit
    return gate_exit == 0, gate_exit == 2, judge_status, "", gate_exit


def _primary_passed(result: CheckResult, task: Any | None) -> bool:
    passed, errored, _, _, _ = _resolve_case_pass(result, task)
    return passed and not errored


def _case_run_from_result(
    case_id: str,
    run_index: int,
    result: CheckResult,
    latency: float,
    model: str | None,
) -> CaseRun:
    task = _first_task(result)
    passed, errored, judge_status, unscored_reason, gate_exit = _resolve_case_pass(result, task)
    det_passed = passed
    failures: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    extra_failures: tuple[str, ...] = ()
    outputs: tuple[Mapping[str, Any], ...] = ()
    read_paths: tuple[str, ...] = ()
    transcript_tail = ""
    tin = tout = ttot = None
    cost = None
    if task is not None:
        raw_failures = _task_get(task, "failures", []) or []
        failures = tuple(str(x) for x in raw_failures)
        judge = _task_get(task, "judge") or {}
        if isinstance(judge, dict):
            raw_reasons = judge.get("reasons") or []
            reasons = tuple(str(x) for x in raw_reasons)
            raw_extra = judge.get("extra_failures") or []
            extra_failures = tuple(str(x) for x in raw_extra if str(x).strip())
        raw_outputs = _task_get(task, "outputs", []) or []
        outputs = tuple(o for o in raw_outputs if isinstance(o, dict))
        transcript = str(_task_get(task, "transcript", "") or "")
        if len(transcript) > _TRANSCRIPT_TAIL_CHARS:
            transcript_tail = transcript[-_TRANSCRIPT_TAIL_CHARS:]
        else:
            transcript_tail = transcript
        files_read: list[str] = []
        for item in _task_get(task, "files", []) or []:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or item.get("src") or "")
            if path.startswith("reference/"):
                files_read.append(path)
        read_paths = tuple(files_read)
        scores = _task_get(task, "scores", []) or []
        det_scores = [s for s in scores if str(_task_get(s, "scorer", "") or "") != "judge"]
        if det_scores:
            det_passed = all(bool(_task_get(s, "passed", False)) for s in det_scores)
        else:
            task_passed = _task_get(task, "passed")
            det_passed = bool(task_passed) if task_passed is not None else passed
        u = _task_get(task, "usage")
        if u:
            tin = u.get("tokens_in") if isinstance(u, dict) else getattr(u, "tokens_in", None)
            tout = u.get("tokens_out") if isinstance(u, dict) else getattr(u, "tokens_out", None)
            ttot = (
                u.get("tokens_total") if isinstance(u, dict) else getattr(u, "tokens_total", None)
            )
            cost = u.get("cost_usd") if isinstance(u, dict) else getattr(u, "cost_usd", None)
    judge_blob = _judge_blob(task)
    from skillgate_ai.optimize.confidence import key_scores_from_judge, run_score

    key_scores = key_scores_from_judge(judge_blob)
    confidence_score, confidence_source = run_score(passed, errored, key_scores)
    return CaseRun(
        case_id=case_id,
        run_index=run_index,
        passed=passed,
        det_passed=det_passed,
        errored=errored,
        failures=failures,
        judge_reasons=reasons,
        outputs=outputs,
        transcript_tail=transcript_tail,
        tokens_in=tin,
        tokens_out=tout,
        tokens_total=ttot,
        agent_cost_usd=cost,
        judge_cost_usd=None,
        latency_sec=latency,
        model=model,
        second=None,
        read_paths=read_paths,
        judge_status=judge_status,
        gate_exit_code=gate_exit,
        unscored_reason=unscored_reason,
        extra_failures=extra_failures,
        key_scores=key_scores,
        confidence_score=confidence_score,
        confidence_source=confidence_source,
    )
