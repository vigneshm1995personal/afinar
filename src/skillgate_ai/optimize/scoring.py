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
from skillgate_ai.workspace_guard import WorkspaceEscapeError

RunCheckFn = Callable[..., CheckResult]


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
    second: Any | None = None


@dataclass
class Scorer:
    layout: OptimizeLayout
    cfg: OptimizeConfig
    ledger: SpendLedger
    runs: int
    source: Any
    runner: RunCheckFn = run_check
    clock: Callable[[], float] = time.monotonic
    cache: dict[tuple[str, str, str | None, int], CaseRun] = field(default_factory=dict)

    def score(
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
                key = (sha, rec.id, model, run_index)
                if key in self.cache:
                    out.append(self.cache[key])
                    continue
                self.ledger.check("agent_run")
                started = self.clock()
                pack = self.layout.eval_root / "skills" / rec.skill
                write_eval_pack(
                    pack,
                    source=self.source,
                    files=files,
                    cases=[rec],
                    extra_files={},
                )
                with eval_env(self.layout):
                    result = self.runner(
                        pack,
                        harness=self.cfg.harness,
                        model=model or self.cfg.agent_model,
                        root=self.layout.eval_root,
                        source="cli",
                        run_id=uuid.uuid4().hex[:12],
                        timeout=self.cfg.timeout,
                    )
                latency = self.clock() - started
                run = _case_run_from_result(rec.id, run_index, result, latency, model)
                self._charge_run(run)
                if result.error and result.error.get("escaped_paths"):
                    raise WorkspaceEscapeError("agent escape")
                self.cache[key] = run
                out.append(run)
        self._abort_if_unreliable(out)
        return out

    def score_sibling(
        self,
        files: Mapping[str, str],
        sibling: Any,
        cases: Sequence[CaseRecord],
    ) -> list[CaseRun]:
        del files
        from skillgate_ai.optimize.editable import load_editable_set

        sib_files = load_editable_set(sibling).files
        prev_source = self.source
        self.source = sibling
        try:
            return self.score(sib_files, cases)
        finally:
            self.source = prev_source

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


def _case_run_from_result(
    case_id: str,
    run_index: int,
    result: CheckResult,
    latency: float,
    model: str | None,
) -> CaseRun:
    errored = result.exit_code == 2
    passed = result.exit_code == 0 and not errored
    det_passed = passed
    failures: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    outputs: tuple[Mapping[str, Any], ...] = ()
    tin = tout = ttot = None
    cost = None
    if result.report:
        rep = result.report
        raw_tasks = rep.get("tasks", []) if isinstance(rep, dict) else (rep.tasks or [])
        tasks = raw_tasks or []
        if tasks:
            t = tasks[0]
            u = getattr(t, "usage", None) if not isinstance(t, dict) else t.get("usage")
            if u:
                tin = u.get("tokens_in") if isinstance(u, dict) else getattr(u, "tokens_in", None)
                tout = (
                    u.get("tokens_out") if isinstance(u, dict) else getattr(u, "tokens_out", None)
                )
                ttot = (
                    u.get("tokens_total")
                    if isinstance(u, dict)
                    else getattr(u, "tokens_total", None)
                )
                cost = u.get("cost_usd") if isinstance(u, dict) else getattr(u, "cost_usd", None)
    return CaseRun(
        case_id=case_id,
        run_index=run_index,
        passed=passed,
        det_passed=det_passed,
        errored=errored,
        failures=failures,
        judge_reasons=reasons,
        outputs=outputs,
        transcript_tail="",
        tokens_in=tin,
        tokens_out=tout,
        tokens_total=ttot,
        agent_cost_usd=cost,
        judge_cost_usd=None,
        latency_sec=latency,
        model=model,
        second=None,
    )
