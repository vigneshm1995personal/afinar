"""With/without-skill baseline comparison and skill-version deltas."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

from afinar.engine.models import infra_lost_sec
from afinar.errors import AfinarError
from afinar.gate import CheckResult, run_check
from afinar.no_skill_types import ArmMetricsDict

ArmId = Literal["none", "skill", "baseline"]


@dataclass(frozen=True)
class BaselineArm:
    id: ArmId
    label: str
    skill_path: Path | None
    skill_arm: str


@dataclass
class CaseBaselineRow:
    case_id: str
    by_arm: dict[str, bool | None]

    def pass_rate(self, arms: list[BaselineArm]) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for arm in arms:
            passed = self.by_arm.get(arm.id)
            if passed is None:
                out[arm.id] = None
            else:
                out[arm.id] = 1.0 if passed else 0.0
        return out


@dataclass
class BaselineComparison:
    pack: Path
    arms: list[BaselineArm]
    rows: list[CaseBaselineRow]
    exit_code: int
    regression: bool
    activation_pct: float
    message: str | None = None
    arm_metrics: dict[str, object] = field(default_factory=dict)
    deltas: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "pack": str(self.pack),
            "arms": [
                {
                    "id": arm.id,
                    "label": arm.label,
                    "skill_path": str(arm.skill_path) if arm.skill_path else None,
                }
                for arm in self.arms
            ],
            "cases": [
                {
                    "id": row.case_id,
                    "passed": dict(row.by_arm),
                }
                for row in self.rows
            ],
            "exit_code": self.exit_code,
            "regression": self.regression,
            "activation_pct": self.activation_pct,
            "message": self.message,
            "summary_table": format_baseline_table(self),
            "arm_metrics": dict(self.arm_metrics),
            "deltas": dict(self.deltas),
        }


def build_arms(
    pack: Path,
    *,
    baseline_skill: Path | None = None,
    skill_version: Path | None = None,
    skill_label: str = "skill",
    baseline_label: str = "baseline skill",
) -> list[BaselineArm]:
    pack = pack.expanduser().resolve()
    skill_path = (skill_version or pack).expanduser().resolve()
    arms: list[BaselineArm] = [
        BaselineArm("none", "no skill", None, "none"),
    ]
    if baseline_skill is not None:
        arms.append(
            BaselineArm(
                "baseline",
                baseline_label,
                baseline_skill.expanduser().resolve(),
                "with",
            )
        )
    arms.append(
        BaselineArm(
            "skill",
            skill_label,
            skill_path,
            "with",
        )
    )
    return arms


def _task_pass_map(result: CheckResult) -> dict[str, bool | None]:
    if result.report is None:
        return {}
    return {task.task_id: task.passed for task in result.report.tasks}


def run_baseline_comparison(
    pack: Path,
    *,
    baseline_skill: Path | None = None,
    skill_version: Path | None = None,
    harness: str | None = None,
    sandbox: str = "local",
    model: str | None = None,
    timeout: int | None = None,
    no_judge: bool = False,
    source: str = "cli",
    skill_label: str = "skill",
    baseline_label: str = "baseline skill",
    case_id: str | None = None,
    checks: Sequence[Mapping[str, object]] | None = None,
) -> BaselineComparison:
    """Run each arm on the pack and return per-case pass rates.

    ``checks`` runs these rows as a tryout (never a gate run).
    """
    pack = pack.expanduser().resolve()
    if case_id is not None and checks is not None:
        raise AfinarError("Pass case_id or checks, not both.", exit_code=2)
    run_checks: list[Mapping[str, object]] | None = None
    tryout = False
    if checks is not None:
        if not checks:
            raise AfinarError("Need at least one check to run.", exit_code=2)
        run_checks = list(checks)
        tryout = True
    if case_id is not None:
        from afinar.pack_edit import tryout_checks

        text = case_id.strip()
        if not text:
            raise AfinarError("No check named .", exit_code=2)
        try:
            run_checks = cast(
                "list[Mapping[str, object]]",
                tryout_checks(pack, text),
            )
        except AfinarError as exc:
            raise AfinarError(exc.message, hint=exc.hint, exit_code=2) from exc
        tryout = True
    arms = build_arms(
        pack,
        baseline_skill=baseline_skill,
        skill_version=skill_version,
        skill_label=skill_label,
        baseline_label=baseline_label,
    )
    case_ids: list[str] = []
    arm_results: dict[str, dict[str, bool | None]] = {arm.id: {} for arm in arms}
    metrics_by_arm: dict[str, object] = {}

    from afinar.no_skill_baseline import arm_metrics, compare_pass_maps, compute_deltas

    for arm in arms:
        cfg_patch = {"skill_arm": arm.skill_arm, "baseline_arm": arm.id}
        skill_path = arm.skill_path if arm.id != "none" else None
        started = time.monotonic()
        result = run_check(
            pack,
            skill=skill_path,
            harness=harness,
            sandbox=sandbox,
            model=model,
            timeout=timeout,
            source=source,
            no_judge=no_judge,
            eval_config_extra=cfg_patch,
            checks=run_checks,
            tryout=tryout,
        )
        lost_sec = infra_lost_sec(result.report.tasks) if result.report else 0.0
        wall_sec = round(time.monotonic() - started - lost_sec, 3)
        usage = result.report.usage_totals if result.report else None
        metrics_by_arm[arm.id] = arm_metrics(usage, wall_sec=wall_sec)
        if result.exit_code == 2 or (result.report is None and result.error is not None):
            message = result.error.get("message") if result.error else "Cannot run checks."
            hint = (result.error or {}).get("hint")
            if hint:
                message = f"{message}\n\n{hint}"
            return BaselineComparison(
                pack=pack,
                arms=arms,
                rows=[],
                exit_code=2,
                regression=False,
                activation_pct=0.0,
                message=message,
            )
        passed_map = _task_pass_map(result)
        if not case_ids:
            case_ids = list(passed_map.keys())
        arm_results[arm.id] = passed_map

    rows = [
        CaseBaselineRow(case_id=cid, by_arm={arm.id: arm_results[arm.id].get(cid) for arm in arms})
        for cid in case_ids
    ]
    regression, activation_pct = _analyze(rows, arms)
    exit_code = 1 if regression or activation_pct <= 0.0 else 0
    message = None
    if regression:
        message = (
            "Regression: the skill arm is worse than no skill or the baseline skill on a case."
        )
    elif activation_pct <= 0.0:
        message = "0% activation: the skill never changed outcomes versus no skill."
    skill_map = arm_results.get("skill", {})
    none_map = arm_results.get("none", {})
    _matched, skill_pct, none_pct, _ = compare_pass_maps(skill_map, none_map)
    quality_none = None
    if skill_pct is not None and none_pct is not None:
        quality_none = round(skill_pct - none_pct, 1)
    skill_m = metrics_by_arm.get("skill")
    none_m = metrics_by_arm.get("none")
    deltas_out: dict[str, object] = {}
    if isinstance(skill_m, dict) and isinstance(none_m, dict):
        deltas_out["skill_vs_none"] = compute_deltas(
            cast(ArmMetricsDict, skill_m),
            cast(ArmMetricsDict, none_m),
            quality_none,
        )
    baseline_m = metrics_by_arm.get("baseline")
    if isinstance(skill_m, dict) and isinstance(baseline_m, dict):
        # Both rates come from the cases these two arms share, not the no-skill match.
        _, on_base_pct, base_pct, _ = compare_pass_maps(skill_map, arm_results.get("baseline", {}))
        q_base = None
        if on_base_pct is not None and base_pct is not None:
            q_base = round(on_base_pct - base_pct, 1)
        deltas_out["skill_vs_baseline"] = compute_deltas(
            cast(ArmMetricsDict, skill_m),
            cast(ArmMetricsDict, baseline_m),
            q_base,
        )
    return BaselineComparison(
        pack=pack,
        arms=arms,
        rows=rows,
        exit_code=exit_code,
        regression=regression,
        activation_pct=activation_pct,
        message=message,
        arm_metrics=metrics_by_arm,
        deltas=deltas_out,
    )


def _analyze(rows: list[CaseBaselineRow], arms: list[BaselineArm]) -> tuple[bool, float]:
    skill_id = "skill"
    none_id = "none"
    baseline_id = "baseline" if any(a.id == "baseline" for a in arms) else None
    trigger_rows = [r for r in rows if r.by_arm.get(skill_id) is not None]
    if not trigger_rows:
        return False, 0.0
    improved = 0
    regression = False
    for row in trigger_rows:
        with_skill = row.by_arm.get(skill_id)
        without = row.by_arm.get(none_id)
        if with_skill is True and without is not True:
            improved += 1
        if with_skill is False and without is True:
            regression = True
        if baseline_id:
            base = row.by_arm.get(baseline_id)
            if with_skill is False and base is True:
                regression = True
    activation = (improved / len(trigger_rows)) * 100.0
    return regression, activation


def format_baseline_table(comp: BaselineComparison) -> str:
    if not comp.rows:
        return ""
    arm_labels = [arm.label for arm in comp.arms]
    header = ["case"] + arm_labels + ["delta (skill − none)"]
    lines = [" | ".join(header), " | ".join("---" for _ in header)]
    for row in comp.rows:
        cells = [row.case_id]
        none_pass = row.by_arm.get("none")
        skill_pass = row.by_arm.get("skill")
        for arm in comp.arms:
            val = row.by_arm.get(arm.id)
            cells.append(_pass_cell(val))
        cells.append(_delta_cell(none_pass, skill_pass))
        lines.append(" | ".join(cells))
    lines.append("")
    lines.append(
        f"Activation: {comp.activation_pct:.0f}% of cases improved with skill vs no skill."
    )
    from afinar.no_skill_format import format_metrics_line

    for arm in comp.arms:
        raw = comp.arm_metrics.get(arm.id)
        if isinstance(raw, dict):
            lines.append(format_metrics_line(arm.label, cast(ArmMetricsDict, raw)))
    if comp.message:
        lines.append(comp.message)
    return "\n".join(lines)


def _pass_cell(passed: bool | None) -> str:
    if passed is True:
        return "pass"
    if passed is False:
        return "fail"
    return "—"


def _delta_cell(none_pass: bool | None, skill_pass: bool | None) -> str:
    if none_pass is None or skill_pass is None:
        return "—"
    none_v = 1 if none_pass else 0
    skill_v = 1 if skill_pass else 0
    delta = skill_v - none_v
    if delta > 0:
        return f"+{delta}"
    return str(delta)


def merge_baseline_into_report(
    report_dict: dict[str, object], comp: BaselineComparison
) -> dict[str, object]:
    out = dict(report_dict)
    out["baseline"] = comp.to_dict()
    return out


def load_recorded_baseline(path: Path) -> BaselineComparison:
    import json

    data = json.loads(path.read_text(encoding="utf-8"))
    arms = [
        BaselineArm(
            cast(ArmId, str(a["id"])),
            str(a["label"]),
            Path(a["skill_path"]) if a.get("skill_path") else None,
            "none" if a["id"] == "none" else "with",
        )
        for a in data["arms"]
    ]
    rows = [
        CaseBaselineRow(case_id=str(row["id"]), by_arm=dict(row["passed"])) for row in data["cases"]
    ]
    regression, activation_pct = _analyze(rows, arms)
    arm_metrics_raw = data.get("arm_metrics")
    arm_metrics = dict(arm_metrics_raw) if isinstance(arm_metrics_raw, dict) else {}
    deltas_raw = data.get("deltas")
    deltas = dict(deltas_raw) if isinstance(deltas_raw, dict) else {}
    return BaselineComparison(
        pack=Path(data["pack"]),
        arms=arms,
        rows=rows,
        exit_code=int(data.get("exit_code", 0)),
        regression=bool(data.get("regression", regression)),
        activation_pct=float(data.get("activation_pct", activation_pct)),
        message=data.get("message"),
        arm_metrics=arm_metrics,
        deltas=deltas,
    )
