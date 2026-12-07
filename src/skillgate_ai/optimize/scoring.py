"""run_check scoring for optimize."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from skillgate_ai.errors import SkillGateError
from skillgate_ai.gate import CheckResult, run_check
from skillgate_ai.judge_openai.backend import TRANSCRIPT_TAIL_CHARS as _TRANSCRIPT_TAIL_CHARS
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import OptimizeConfig
from skillgate_ai.optimize.layout import OptimizeLayout, eval_env
from skillgate_ai.optimize.pack_prep import write_eval_pack
from skillgate_ai.optimize.spend import Spend

if TYPE_CHECKING:
    from skillgate_ai.optimize.clef_grade import ClefGrader

RunCheckFn = Callable[..., CheckResult]


WORKSPACE_ESCAPE_REASON = "workspace_escape"
CLEF_ERROR_REASON = "clef_error"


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
    jev_passed: bool | None = None
    clef_passed: bool | None = None
    clef_cost_usd: float = 0.0
    clef_tokens: int = 0
    from_cache: bool = False
    phase: str = "iter"
    round_no: int = 0
    clef_reason: str = ""
    reasoning: tuple[Mapping[str, object], ...] = ()
    trajectory: Mapping[str, object] | None = None


@dataclass
class Scorer:
    layout: OptimizeLayout
    cfg: OptimizeConfig
    spend: Spend
    runs: int
    source: Any
    runner: RunCheckFn = run_check
    clock: Callable[[], float] = time.monotonic
    cache: dict[tuple[str, str, str, str, int], CaseRun] = field(default_factory=dict)
    parallel: int = 1
    executed: dict[str, int] = field(default_factory=lambda: {"iter": 0, "final": 0})
    cache_hits: int = 0
    store: Any | None = None
    store_sha: str = ""
    grader: ClefGrader | None = None

    def score(
        self,
        files: Mapping[str, str],
        cases: Sequence[CaseRecord],
        *,
        model: str | None = None,
        harness: str | None = None,
        fresh: bool = False,
        phase: str = "iter",
        round_no: int = 0,
        repeats: int | None = None,
        parallel: int | None = None,
    ) -> list[CaseRun]:
        from skillgate_ai.optimize.editable import candidate_sha
        from skillgate_ai.optimize.models import default_llm_config
        from skillgate_ai.optimize.parallel import effective_parallel, run_parallel
        from skillgate_ai.optimize.prices import resolve_harness_name

        sha = candidate_sha(files)
        raw_model = model or self.cfg.agent_model or ""
        mkey = raw_model if harness is None else f"{harness}:{raw_model}"
        n_repeats = int(repeats if repeats is not None else 1)
        idxs = list(range(n_repeats))
        out: list[CaseRun] = []
        pending: list[tuple[CaseRecord, int, tuple[str, str, str, str, int], int]] = []
        resolved_harness = resolve_harness_name(harness or self.cfg.harness, default_llm_config())
        workers = (
            parallel
            if parallel is not None
            else effective_parallel(
                self.cfg.parallel,
                harness=resolved_harness,
                isolate_mcp=self.cfg.isolate_mcp,
            )
        )

        def finish_run(
            rec: CaseRecord,
            run_index: int,
            run: CaseRun,
            key: tuple[str, str, str, str, int],
            slot_i: int,
        ) -> None:
            run.phase = phase
            run.round_no = round_no
            self.executed[phase if phase in {"iter", "final"} else "iter"] += 1
            if not fresh:
                self.cache[key] = run
                use_store = (
                    phase == "iter"
                    and harness is None
                    and self.store is not None
                    and sha == self.store_sha
                    and run.unscored_reason not in {WORKSPACE_ESCAPE_REASON, CLEF_ERROR_REASON}
                )
                if use_store and self.store is not None:
                    self.store.put(rec, run_index, model, run)
            out.append(run)

        for rec in cases:
            for run_index in idxs:
                key = (sha, rec.id, mkey, phase, run_index)
                if not fresh:
                    if key in self.cache:
                        self.cache_hits += 1
                        hit = self.cache[key]
                        hit.from_cache = True
                        out.append(hit)
                        continue
                    if (
                        phase == "iter"
                        and harness is None
                        and self.store is not None
                        and sha == self.store_sha
                    ):
                        hit = self.store.get(rec, run_index, model)
                        if hit is not None:
                            self.cache[key] = hit
                            hit.from_cache = True
                            self.cache_hits += 1
                            out.append(hit)
                            continue
                pending.append((rec, run_index, key, 0))

        slots = self.layout.eval_slots or (self.layout.eval_root,)

        def invoke_runner(pack: Path, root: Path) -> CheckResult:
            return self.runner(
                pack,
                harness=harness or self.cfg.harness,
                model=model or self.cfg.agent_model,
                root=root,
                source="cli",
                run_id=uuid.uuid4().hex[:12],
                timeout=self.cfg.timeout,
            )

        def invoke_runner_timed(pack: Path, root: Path) -> tuple[CheckResult, float]:
            t0 = self.clock()
            result = invoke_runner(pack, root)
            return result, self.clock() - t0

        fresh_runs: list[CaseRun] = []
        if pending:
            for start in range(0, len(pending), workers):
                wave = pending[start : start + workers]
                self.spend.check()
                jobs: list[
                    tuple[CaseRecord, int, tuple[str, str, str, str, int], int, Path, Path]
                ] = []
                for i, item in enumerate(wave):
                    rec, run_index, key, _ = item
                    root = slots[i % len(slots)]
                    pack = root / "skills" / rec.skill
                    write_eval_pack(
                        pack,
                        source=self.source,
                        files=files,
                        cases=[rec],
                        extra_files=dict(rec.files),
                    )
                    jobs.append((rec, run_index, key, i, pack, root))
                with eval_env(self.layout, isolate_mcp=self.cfg.isolate_mcp):
                    if workers == 1:
                        timed = [invoke_runner_timed(pack, root) for *_, pack, root in jobs]
                    else:

                        def _run_job(
                            job: tuple[
                                CaseRecord,
                                int,
                                tuple[str, str, str, str, int],
                                int,
                                Path,
                                Path,
                            ],
                        ) -> tuple[CheckResult, float]:
                            *_, pack, root = job
                            return invoke_runner_timed(pack, root)

                        timed = run_parallel(jobs, len(jobs), _run_job)
                batch: list[CaseRun] = []
                for job, (result, runner_sec) in zip(jobs, timed, strict=True):
                    rec, run_index, key, slot_i, _pack, root = job
                    run = self._finish_run(rec, run_index, result, runner_sec, model, root=root)
                    finish_run(rec, run_index, run, key, slot_i)
                    batch.append(run)
                fresh_runs.extend(batch)
            self._abort_if_unreliable(fresh_runs)
        return out

    def _finish_run(
        self,
        rec: CaseRecord,
        run_index: int,
        result: CheckResult,
        runner_sec: float,
        model: str | None,
        *,
        root: Any | None = None,
    ) -> CaseRun:
        del root
        run = _case_run_from_result(rec.id, run_index, result, 0.0, model)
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
            run.jev_passed = False
            run.latency_sec = runner_sec
            return run
        run.jev_passed = run.passed and not run.errored
        clef_sec = 0.0
        if self.grader is not None and run.jev_passed:
            clef_start = self.clock()
            v = self.grader.grade(rec, run)
            clef_sec = self.clock() - clef_start
            self.spend.charge_clef(v.usd, v.tokens)
            run.clef_passed = v.passed
            run.clef_cost_usd = v.usd
            run.clef_tokens = v.tokens
            run.clef_reason = v.reason
            if v.reasoning:
                merged = {str(x.get("id", "")): dict(x) for x in run.reasoning}
                for row in v.reasoning:
                    rid = str(row.get("id", ""))
                    if rid in merged:
                        merged[rid].update(row)
                    else:
                        merged[rid] = dict(row)
                run.reasoning = tuple(merged.values())
            if not v.passed:
                run.passed = False
                run.judge_reasons += (f"clef: {v.reason}",)
            if v.errored:
                run.errored = True
                run.unscored_reason = CLEF_ERROR_REASON
        run.latency_sec = runner_sec + clef_sec
        return run

    def _execute(
        self,
        target: Any,
        rec: CaseRecord,
        run_index: int,
        model: str | None,
        *,
        harness: str | None = None,
        root: Any | None = None,
    ) -> CaseRun:
        eval_root = root or self.layout.eval_root
        t0 = self.clock()
        with eval_env(self.layout, isolate_mcp=self.cfg.isolate_mcp):
            result = self.runner(
                target,
                harness=harness or self.cfg.harness,
                model=model or self.cfg.agent_model,
                root=eval_root,
                source="cli",
                run_id=uuid.uuid4().hex[:12],
                timeout=self.cfg.timeout,
            )
        runner_sec = self.clock() - t0
        return self._finish_run(rec, run_index, result, runner_sec, model, root=eval_root)

    def _charge_run(self, run: CaseRun) -> None:
        self.spend.charge_agent(float(run.agent_cost_usd or 0.0), int(run.tokens_total or 0))

    def _abort_if_unreliable(self, runs: list[CaseRun]) -> None:
        if not runs:
            return
        err = sum(1 for r in runs if r.errored)
        n = len(runs)
        if n >= 2 and err == n:
            raise SkillGateError("Too many errored runs in batch.", exit_code=2)
        if n >= 4 and err / n > 0.25:
            raise SkillGateError("Too many errored runs in batch.", exit_code=2)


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
    trajectory: Mapping[str, object] | None = None
    reasoning: tuple[Mapping[str, object], ...] = ()
    if task is not None:
        from skillgate_ai.judge_context import build_agent_trajectory
        from skillgate_ai.optimize.reasoning import reasoning_results

        raw_failures = _task_get(task, "failures", []) or []
        failures = tuple(str(x) for x in raw_failures)
        judge = _task_get(task, "judge") or {}
        if isinstance(judge, dict):
            reasoning = reasoning_results(judge)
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
        traj = build_agent_trajectory(
            spans=_task_get(task, "spans") or None,
            transcript=transcript,
            path=None,
            scores=_task_get(task, "scores", []) or None,
            artifacts=[dict(o) for o in outputs],
            command_log=None,
        )
        trajectory = dict(traj)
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
        read_paths=read_paths,
        judge_status=judge_status,
        gate_exit_code=gate_exit,
        unscored_reason=unscored_reason,
        extra_failures=extra_failures,
        reasoning=reasoning,
        trajectory=trajectory,
    )
