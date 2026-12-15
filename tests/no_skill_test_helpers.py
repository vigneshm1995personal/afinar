"""Shared fakes for CHOE-74 no-skill baseline tests."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from afinar.engine.models import SuiteReport, TaskReport
from afinar.gate import CheckResult
from afinar.metrics import TaskMetrics
from afinar.no_skill_cache import NO_SKILL_CACHE_REL, build_key_parts, cache_key


def make_pack(tmp_path: Path, *, cases_yaml: str | None = None) -> Path:
    pack = tmp_path / "pack"
    pack.mkdir(parents=True, exist_ok=True)
    (pack / "SKILL.md").write_text("---\nname: test-pack\n---\n# Pack\n", encoding="utf-8")
    (pack / "evals").mkdir(exist_ok=True)
    (pack / "evals" / "fixtures").mkdir(parents=True, exist_ok=True)
    (pack / "evals" / "goldens").mkdir(parents=True, exist_ok=True)
    text = cases_yaml or (
        "schema: 1\nskill: test-pack\ncases:\n"
        "  - id: c1\n    status: pinned\n    prompt: do one\n"
        "  - id: c2\n    status: pinned\n    prompt: do two\n"
    )
    (pack / "evals" / "cases.yaml").write_text(text, encoding="utf-8")
    return pack


def default_config(**overrides: object) -> dict[str, object]:
    cfg: dict[str, object] = {
        "harness": "fake",
        "model": "test-model",
        "temperature": 0.0,
        "reasoning_effort": None,
        "timeout_effective": 30,
        "judge": {"provider": "openai", "backend": "api", "model": "judge-m"},
    }
    cfg.update(overrides)
    return cfg


def task(
    case_id: str,
    *,
    passed: bool = True,
    usage: dict[str, object] | None = None,
) -> TaskReport:
    use = usage or {
        "tokens_in": 100,
        "tokens_out": 20,
        "tokens_total": 120,
        "cost_usd": 0.01,
    }
    return TaskReport(
        task_id=case_id,
        prompt="p",
        expect_skill=None,
        passed=passed,
        scores=[],
        selected_skill=None,
        usage=use,
    )


def suite_report(
    *,
    tasks: list[TaskReport],
    passed: bool = True,
    config: dict[str, object] | None = None,
    incomplete: bool = False,
) -> SuiteReport:
    cfg = default_config() if config is None else config
    return SuiteReport(
        suite="s",
        title="t",
        skill="test-pack",
        harness=str(cfg.get("harness") or "fake"),
        sandbox="local",
        passed=passed,
        tasks=tasks,
        config=cfg,
        incomplete=incomplete,
    )


def check_result(
    *,
    tasks: list[TaskReport] | None = None,
    passed: bool = True,
    exit_code: int | None = None,
    config: dict[str, object] | None = None,
    run_id: str = "skill-run-1",
    error: dict[str, str | None] | None = None,
) -> CheckResult:
    if error is not None:
        return CheckResult(report=None, exit_code=exit_code or 2, error=error, run_id=run_id)
    tlist = tasks or [task("c1"), task("c2")]
    report = suite_report(tasks=tlist, passed=passed, config=config)
    code = exit_code if exit_code is not None else (0 if passed else 1)
    return CheckResult(report=report, exit_code=code, run_id=run_id)


def blocking_metrics() -> TaskMetrics:
    return TaskMetrics(
        path={"steps": 1, "errors": 0, "had_path": True},
        budgets={"tokens_total": 100, "max_steps": None},
        status="fail",
        reasons=["over budget"],
        blocking=True,
    )


def patch_skill_and_control(
    monkeypatch: Any,
    *,
    skill: CheckResult,
    control: CheckResult | None = None,
    on_skill: Callable[..., CheckResult] | None = None,
    on_control: Callable[..., CheckResult] | None = None,
) -> dict[str, list[dict[str, object]]]:
    calls: dict[str, list[dict[str, object]]] = {"skill": [], "control": []}

    def skill_fn(_pack: Path, **kwargs: object) -> CheckResult:
        calls["skill"].append(dict(kwargs))
        return on_skill(_pack, **kwargs) if on_skill else skill

    def control_fn(_pack: Path, **kwargs: object) -> CheckResult:
        calls["control"].append(dict(kwargs))
        if on_control:
            return on_control(_pack, **kwargs)
        assert control is not None
        return control

    monkeypatch.setattr("afinar.cli.cmd_gate.run_check", skill_fn)
    monkeypatch.setattr("afinar.no_skill_baseline.run_check", control_fn)
    return calls


def default_control_result(
    *,
    tasks: list[TaskReport] | None = None,
    passed: bool = True,
    run_id: str = "control-run-1",
    usage: dict[str, object] | None = None,
) -> CheckResult:
    tlist = tasks or [task("c1", passed=passed), task("c2", passed=passed)]
    if usage:
        tlist = [
            TaskReport(
                task_id=t.task_id,
                prompt=t.prompt,
                expect_skill=t.expect_skill,
                passed=t.passed,
                scores=t.scores,
                selected_skill=t.selected_skill,
                usage=usage,
            )
            for t in tlist
        ]
    return check_result(tasks=tlist, passed=passed, run_id=run_id)


def cache_path(pack: Path) -> Path:
    return pack / NO_SKILL_CACHE_REL


def key_for_report(pack: Path, report: SuiteReport, *, sandbox: str = "local") -> str | None:
    parts, _unc = build_key_parts(pack, report, sandbox=sandbox)
    return cache_key(parts) if parts else None
