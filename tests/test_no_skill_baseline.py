from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from no_skill_test_helpers import (
    blocking_metrics,
    check_result,
    default_config,
    default_control_result,
    make_pack,
    suite_report,
    task,
)

from afinar.engine.models import TaskReport
from afinar.errors import AGENT_TIMEOUT_MESSAGE
from afinar.gate import CheckResult
from afinar.no_skill_baseline import (
    format_no_skill_block,
    run_default_baseline,
)
from afinar.no_skill_cache import NO_SKILL_CACHE_REL, read_entry
from afinar.usage.model import SUBSCRIPTION_COST_LABEL


def _run_baseline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    skill: CheckResult,
    control: CheckResult | None = None,
    on_control=None,
) -> tuple[dict, object]:
    pack = make_pack(tmp_path)
    calls = {"n": 0}

    def control_fn(_pack, **kwargs):
        calls["n"] += 1
        if on_control:
            return on_control(_pack, **kwargs)
        assert control is not None
        return control

    monkeypatch.setattr("afinar.no_skill_baseline.run_check", control_fn)
    block = run_default_baseline(
        pack,
        skill,
        skill_wall_sec=1.0,
        harness="fake",
        sandbox="local",
        model=None,
        timeout=30,
        temperature=0.0,
        reasoning_effort=None,
        no_judge=False,
        refresh=False,
    )
    return calls, block


def test_skill_improves_positive_quality_and_metric_deltas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage_skill = {
        "tokens_in": 200,
        "tokens_out": 40,
        "tokens_total": 240,
        "cost_usd": 0.02,
    }
    usage_none = {
        "tokens_in": 100,
        "tokens_out": 20,
        "tokens_total": 120,
        "cost_usd": 0.01,
    }
    skill = check_result(
        tasks=[
            task("c1", passed=True, usage=usage_skill),
            task("c2", passed=True, usage=usage_skill),
        ],
        passed=True,
    )
    control = default_control_result(
        tasks=[
            task("c1", passed=False, usage=usage_none),
            task("c2", passed=False, usage=usage_none),
        ],
        passed=False,
        usage=usage_none,
    )
    _, block = _run_baseline(monkeypatch, tmp_path, skill=skill, control=control)
    assert block["status"] == "ok"
    assert block["deltas"]["quality_pts"] == 100.0
    assert block["deltas"]["tokens_in"] == 200
    assert block["deltas"]["tokens_out"] == 40
    assert block["deltas"]["cost_usd"] == pytest.approx(0.02)
    assert block["warning"] is None


def test_zero_token_provider_shows_na(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zero = {"tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0}
    skill = check_result(tasks=[task("c1", usage=zero), task("c2", usage=zero)])
    control = default_control_result(tasks=[task("c1"), task("c2")], usage=zero)
    _, block = _run_baseline(monkeypatch, tmp_path, skill=skill, control=control)
    none = block["no_skill"]
    assert none["metrics"]["tokens_in"] is None
    assert none["metrics"]["cost_usd"] is None
    assert none["metrics"]["cost_note"] == "unknown price"
    assert block["deltas"]["tokens_in"] is None
    assert block["deltas"]["cost_usd"] is None
    text = format_no_skill_block(block)
    assert "n/a" in text


def test_missing_price_shows_na_not_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = {"tokens_in": 50, "tokens_out": 10, "cost_unknown": True}
    skill = check_result(tasks=[task("c1", usage=usage), task("c2", usage=usage)])
    control = default_control_result(tasks=[task("c1"), task("c2")], usage=usage)
    _, block = _run_baseline(monkeypatch, tmp_path, skill=skill, control=control)
    assert block["no_skill"]["metrics"]["cost_usd"] is None
    assert block["deltas"]["cost_usd"] is None
    assert "$0.0000" not in format_no_skill_block(block)


def test_subscription_cost_label_passthrough(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = {
        "tokens_in": 10,
        "tokens_out": 5,
        "agent_cost_label": SUBSCRIPTION_COST_LABEL,
    }
    skill = check_result(tasks=[task("c1", usage=usage), task("c2", usage=usage)])
    control = default_control_result(tasks=[task("c1"), task("c2")], usage=usage)
    _, block = _run_baseline(monkeypatch, tmp_path, skill=skill, control=control)
    note = block["no_skill"]["metrics"]["cost_note"]
    assert block["no_skill"]["metrics"]["cost_usd"] is None
    assert note == SUBSCRIPTION_COST_LABEL
    assert SUBSCRIPTION_COST_LABEL in format_no_skill_block(block)


def test_metrics_use_existing_usage_totals_only() -> None:
    text = (
        Path(__file__)
        .resolve()
        .parents[1]
        .joinpath("src/afinar/no_skill_baseline.py")
        .read_text(encoding="utf-8")
    )
    assert "_MODEL_USD_PER_MILLION" not in text
    assert "estimate_usage_cost_usd" not in text


def test_control_provider_error_reports_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill = check_result()
    control = CheckResult(
        report=None,
        exit_code=2,
        error={"message": "boom", "hint": None},
        run_id="ctrl",
    )
    _, block = _run_baseline(monkeypatch, tmp_path, skill=skill, control=control)
    assert block["status"] == "unavailable"
    assert block["reason"] == "error"
    assert read_entry(tmp_path / "pack", "anything") is None


def test_control_timeout_reports_unavailable_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill = check_result()
    control = CheckResult(
        report=None,
        exit_code=2,
        error={"message": AGENT_TIMEOUT_MESSAGE, "hint": None},
        run_id="ctrl",
    )
    _, block = _run_baseline(monkeypatch, tmp_path, skill=skill, control=control)
    assert block["reason"] == "timeout"
    assert not (tmp_path / "pack" / NO_SKILL_CACHE_REL).exists()


def test_control_raised_timeoutexpired_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill = check_result()

    def boom(_pack, **_kw):
        raise subprocess.TimeoutExpired(cmd="x", timeout=1)

    _, block = _run_baseline(monkeypatch, tmp_path, skill=skill, on_control=boom)
    assert block["status"] == "unavailable"
    assert block["reason"] == "timeout"


def test_control_not_scored_exit2_with_report_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill = check_result()
    report = suite_report(tasks=[task("c1")])
    control = CheckResult(report=report, exit_code=2, run_id="ctrl")
    _, block = _run_baseline(monkeypatch, tmp_path, skill=skill, control=control)
    assert block["reason"] == "not_scored"
    assert not (tmp_path / "pack" / NO_SKILL_CACHE_REL).exists()


def test_control_token_budget_fail_does_not_change_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_tasks = [task("c1", passed=True), task("c2", passed=True)]
    skill = check_result(tasks=skill_tasks, passed=True, exit_code=0)
    m = blocking_metrics()
    control_tasks = [
        TaskReport(
            task_id="c1",
            prompt="p",
            expect_skill=None,
            passed=False,
            scores=[],
            selected_skill=None,
            metrics=m,
        ),
        TaskReport(
            task_id="c2",
            prompt="p",
            expect_skill=None,
            passed=True,
            scores=[],
            selected_skill=None,
        ),
    ]
    control = check_result(tasks=control_tasks, passed=False, exit_code=1, run_id="bud")
    _, block = _run_baseline(monkeypatch, tmp_path, skill=skill, control=control)
    assert block["status"] == "ok"
    assert skill.exit_code == 0


def test_extra_cost_reported_for_fresh_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = {"tokens_in": 10, "tokens_out": 5, "cost_usd": 0.0123}
    skill = check_result()
    control = default_control_result(usage=usage)
    _, block = _run_baseline(monkeypatch, tmp_path, skill=skill, control=control)
    assert block["extra_cost_usd_this_run"] == pytest.approx(0.0246)

    pack2 = make_pack(tmp_path / "unknown-cost")
    usage2 = {"tokens_in": 10, "tokens_out": 5, "cost_unknown": True}
    skill2 = check_result(run_id="s2")
    control2 = default_control_result(usage=usage2, run_id="c2")

    def control_fn2(_pack, **_kw):
        return control2

    monkeypatch.setattr("afinar.no_skill_baseline.run_check", control_fn2)
    block2 = run_default_baseline(
        pack2,
        skill2,
        skill_wall_sec=0.5,
        harness="fake",
        sandbox="local",
        model=None,
        timeout=30,
        temperature=0.0,
        reasoning_effort=None,
        no_judge=False,
        refresh=False,
    )
    assert block2["extra_cost_usd_this_run"] is None


def test_compare_models_does_not_run_default_baseline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from afinar.compare import parse_arm_spec, run_models_compare
    from afinar.engine.models import SuiteReport

    pack = make_pack(tmp_path)
    counts = {"n": 0}

    def counting(*_a, **_k):
        counts["n"] += 1
        t = task("c1")
        rep = SuiteReport(
            suite="s",
            title="t",
            skill="test-pack",
            harness="cursor-agent",
            sandbox="local",
            passed=True,
            tasks=[t],
            skill_path=str(pack),
            config=default_config(harness="cursor-agent"),
        )
        return CheckResult(report=rep, exit_code=0, run_id=f"r{counts['n']}")

    default_calls: list[int] = []

    def track_default(*_a, **_k):
        default_calls.append(1)
        raise AssertionError("run_default_baseline should not run")

    monkeypatch.setattr("afinar.no_skill_baseline.run_default_baseline", track_default)
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    run_models_compare(
        pack,
        arms=[
            parse_arm_spec("A:cursor-agent", arm_id="a", index=0),
            parse_arm_spec("B:codex", arm_id="b", index=1),
        ],
        root=tmp_path,
        run_check_fn=counting,
        max_spend_usd=5.0,
    )
    assert counts["n"] == 2
    assert not default_calls


def test_run_default_baseline_logs_full_traceback_on_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import errno
    import logging

    pack = make_pack(tmp_path)
    skill_res = check_result(tasks=[task("c1", passed=True)], passed=True)

    def boom(*_a, **_k):
        raise OSError(errno.ENOTEMPTY, "Directory not empty")

    monkeypatch.setattr("afinar.no_skill_baseline.run_check", boom)
    with caplog.at_level(logging.ERROR, logger="afinar.no_skill_baseline"):
        block = run_default_baseline(
            pack,
            skill_res,
            skill_wall_sec=1.0,
            harness="cursor-agent",
            sandbox="local",
            model="claude-sonnet-4",
            timeout=60,
            temperature=0.0,
            reasoning_effort=None,
            no_judge=False,
            refresh=True,
        )
    assert block["status"] == "unavailable"
    assert block["reason"] == "error"
    assert any(
        r.exc_info is not None and "Directory not empty" in r.getMessage() for r in caplog.records
    )
