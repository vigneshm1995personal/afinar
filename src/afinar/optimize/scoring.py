"""Evaluate candidate skills through Afinar's current run_check gate (harness + guard + judge)."""

from __future__ import annotations

import shutil
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

from afinar.allow_root import set_cli_allow_root
from afinar.compat_paths import state_dir_under
from afinar.errors import AfinarError
from afinar.gate import CheckResult, run_check
from afinar.optimize.models import CaseOutcome, OptimizeConfig, SuiteEvalRun
from afinar.pack_edit import tryout_checks
from afinar.report import report_to_dict


class Scorer(Protocol):
    def evaluate(
        self,
        candidate_files: Mapping[str, str],
        *,
        case_ids: Sequence[str] | None = None,
        arm: str | None = None,
    ) -> SuiteEvalRun: ...


def _write_candidate_dir(
    dest: Path,
    source_pack: Path,
    candidate_files: Mapping[str, str],
) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for rel, text in candidate_files.items():
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    # Preserve scripts/ or assets/ if the skill references them during execution.
    for extra_dir in ("scripts", "assets"):
        src_dir = source_pack / extra_dir
        if src_dir.is_dir():
            shutil.copytree(src_dir, dest / extra_dir, dirs_exist_ok=True)


def _outcomes_from_check(result: CheckResult) -> SuiteEvalRun:
    report = result.report
    if report is None:
        err = result.error or {"message": "Check failed before producing a report."}
        return SuiteEvalRun(
            run_id=result.run_id or uuid.uuid4().hex[:12],
            passed=False,
            outcomes=(),
            error=err,
        )
    payload = report_to_dict(report)
    cfg_dict = dict(report.config) if isinstance(report.config, Mapping) else {}
    outcomes: list[CaseOutcome] = []
    for task in report.tasks:
        judge_reasons: list[str] = []
        judge_dict = task.judge if isinstance(task.judge, Mapping) else {}
        reason_val = judge_dict.get("reason")
        if isinstance(reason_val, str) and reason_val.strip():
            judge_reasons.append(reason_val.strip())
        outputs: list[dict[str, str]] = []
        for out in task.outputs:
            if isinstance(out, Mapping):
                outputs.append(
                    {
                        "path": str(out.get("path") or ""),
                        "content": str(out.get("body") or "")[:2000],
                    }
                )
        errored = bool(task.skipped) or judge_dict.get("status") == "error"
        usage_dict = task.usage if isinstance(task.usage, Mapping) else {}
        raw_cost = usage_dict.get("cost_usd")
        task_cost = float(raw_cost) if isinstance(raw_cost, (int, float)) else None
        raw_tokens = usage_dict.get("tokens_total")
        task_tokens = int(raw_tokens) if isinstance(raw_tokens, (int, float)) else 0
        outcomes.append(
            CaseOutcome(
                case_id=task.task_id,
                passed=bool(task.passed) and not errored,
                errored=errored,
                failures=tuple(task.failures),
                judge_reasons=tuple(judge_reasons),
                outputs=tuple(outputs),
                model=task.model,
                cost_usd=task_cost,
                tokens_total=task_tokens,
                run_id=result.run_id,
            )
        )
    used_model = next((t.model for t in report.tasks if t.model), None)
    if not used_model:
        raw_model = cfg_dict.get("model")
        used_model = str(raw_model) if raw_model else None
    judge_info = cfg_dict.get("judge")
    judge_label: str | None = None
    if isinstance(judge_info, Mapping):
        j_prov = str(judge_info.get("provider") or "").strip()
        j_model = str(judge_info.get("model") or "").strip()
        judge_label = f"{j_prov}:{j_model}" if j_prov and j_model else (j_model or j_prov or None)
    report_cost_raw = payload.get("cost_usd")
    report_cost = float(report_cost_raw) if isinstance(report_cost_raw, (int, float)) else None
    return SuiteEvalRun(
        run_id=result.run_id or uuid.uuid4().hex[:12],
        passed=bool(report.passed) and all(o.passed and not o.errored for o in outcomes),
        outcomes=tuple(outcomes),
        model=used_model,
        harness=report.harness,
        judge_label=judge_label,
        cost_usd=report_cost,
        raw_report=payload,
        raw_config=cfg_dict,
    )


class GateScorer:
    """Runs candidates against the source pack's cases via afinar.gate.run_check."""

    def __init__(self, cfg: OptimizeConfig) -> None:
        self.cfg = cfg

    def evaluate(
        self,
        candidate_files: Mapping[str, str],
        *,
        case_ids: Sequence[str] | None = None,
        arm: str | None = None,
    ) -> SuiteEvalRun:
        checks: list[dict[str, object]] | None = None
        tryout = False
        if case_ids is not None:
            checks = [c for cid in case_ids for c in tryout_checks(self.cfg.pack, cid)]
            tryout = True
        staging_base = state_dir_under(self.cfg.root) / "tmp"
        staging_base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="opt-eval-", dir=staging_base) as tmp:
            tmp_path = Path(tmp).resolve()
            skill_dir = tmp_path / self.cfg.pack.name
            _write_candidate_dir(skill_dir, self.cfg.pack, candidate_files)
            # Ensure pack dir is readable if pack is outside cfg.root.
            set_cli_allow_root(self.cfg.pack.parent.resolve())
            extra = {"arm": arm} if arm in ("before", "after") else None
            result = run_check(
                self.cfg.pack,
                skill=skill_dir,
                harness=self.cfg.harness,
                sandbox=self.cfg.sandbox,
                model=self.cfg.model,
                timeout=self.cfg.timeout,
                source="cli",
                root=self.cfg.root,
                checks=checks,
                tryout=tryout,
                no_judge=self.cfg.no_judge,
                eval_config_extra=extra,
            )
            if result.exit_code == 2 and result.report is None:
                err = result.error or {}
                raise AfinarError(
                    str(err.get("message") or "Check failed with exit code 2."),
                    hint=str(err.get("hint") or "") or None,
                    exit_code=2,
                )
            return _outcomes_from_check(result)
