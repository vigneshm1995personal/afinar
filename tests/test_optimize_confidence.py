from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from skillgate_ai.optimize.confidence import (
    NOISE_K,
    all_not_worse,
    case_confidence,
    case_not_worse,
    edit_decision,
    key_scores_from_judge,
    noise_bar,
    range_stats,
    rank_targets,
    run_score,
)


@dataclass
class _FakeRun:
    case_id: str
    run_index: int
    passed: bool
    errored: bool = False
    confidence_score: float = 0.0
    confidence_source: str = "binary"
    key_scores: tuple[dict[str, Any], ...] = ()
    judge_reasons: tuple[str, ...] = ()
    second: Any = None


def _runs(case_id: str, scores: list[float], *, passed: bool | None = None) -> list[_FakeRun]:
    out: list[_FakeRun] = []
    for i, sc in enumerate(scores):
        p = passed if passed is not None else sc > 0.5
        out.append(
            _FakeRun(
                case_id,
                i,
                p,
                confidence_score=sc,
                confidence_source="jev",
            )
        )
    return out


def test_range_stats_computed_correctly() -> None:
    s = range_stats([1.0, 0.4, 0.7])
    assert s.n == 3
    assert s.min == pytest.approx(0.4)
    assert s.mean == pytest.approx(0.7)
    assert s.max == pytest.approx(1.0)
    assert s.range == pytest.approx(0.6)
    assert s.sd == pytest.approx(0.3)
    empty = range_stats([])
    assert empty.n == 0
    assert empty.sd == 0.0


def test_key_scores_and_run_score_from_jev_answers() -> None:
    judge = {
        "answers": {
            "task_completion": {"choice": "fully completed", "confidence": 0.9, "reason": "ok"},
            "correctness": {"choice": "correct", "confidence": 0.85, "reason": "ok"},
            "instruction_adherence": {
                "choice": "fully followed",
                "confidence": 0.8,
                "reason": "ok",
            },
            "evidence_action_validity": {
                "choice": "fully supported",
                "confidence": 0.75,
                "reason": "ok",
            },
            "result_quality": {"choice": "clear and complete", "confidence": 0.95, "reason": "ok"},
        }
    }
    ks = key_scores_from_judge(judge)
    assert len(ks) == 5
    for row in ks:
        assert row["passed"] is True
        assert row["p"] == pytest.approx(float(row["confidence"]))
    score, source = run_score(True, False, ks)
    assert source == "jev"
    assert score == pytest.approx(sum(r["p"] for r in ks) / len(ks))
    fail_judge = {
        "answers": {
            "correctness": {"choice": "not met", "confidence": 0.1, "reason": "wrong"},
        }
    }
    fks = key_scores_from_judge(fail_judge)
    score2, _ = run_score(False, False, fks)
    assert score2 == 0.0


def test_missing_confidence_falls_back_to_binary() -> None:
    judge = {"answers": {"correctness": {"choice": "correct", "reason": "ok"}}}
    ks = key_scores_from_judge(judge)
    score, source = run_score(True, False, ks)
    assert source == "binary"
    assert score in (0.0, 1.0)
    partial = {
        "answers": {
            "correctness": {"choice": "correct", "confidence": 0.9, "reason": "ok"},
            "task_completion": {"choice": "fully completed", "reason": "ok"},
        }
    }
    pks = key_scores_from_judge(partial)
    _, src2 = run_score(True, False, pks)
    assert src2 == "mixed"


def test_noise_margin_from_pooled_sd() -> None:
    conf = case_confidence(_runs("a", [1.0, 0.4, 0.7]) + _runs("b", [1.0, 0.4, 0.7]))
    bar = noise_bar(conf, n=3, k=NOISE_K)
    assert bar.sigma_source == "pooled_run_sd"
    assert bar.sigma == pytest.approx(0.3, abs=1e-6)
    assert bar.margin_mean == pytest.approx(2 * 0.3 * (2 / 3) ** 0.5, rel=1e-3)
    assert bar.margin_floor == pytest.approx(2 * 0.3 * (2**0.5), rel=1e-3)


def test_noise_margin_zero_variance_floor() -> None:
    same = case_confidence(_runs("a", [0.7, 0.7, 0.7]))
    bar_q = noise_bar(same, n=3)
    assert bar_q.sigma_source == "quantization"
    assert bar_q.sigma == pytest.approx(1 / 3)
    assert bar_q.margin_mean > 0
    jitter_keys = [
        _FakeRun(
            "a",
            0,
            True,
            confidence_score=0.9,
            confidence_source="jev",
            key_scores=({"key": "correctness", "p": 0.9},),
        ),
        _FakeRun(
            "a",
            1,
            True,
            confidence_score=0.9,
            confidence_source="jev",
            key_scores=({"key": "correctness", "p": 0.85},),
        ),
    ]
    conf_j = case_confidence(jitter_keys)
    bar_j = noise_bar(conf_j, n=2)
    assert bar_j.sigma_source == "pooled_key_sd"


def test_not_worse_mean_and_floor() -> None:
    from skillgate_ai.optimize.confidence import NoiseBar

    ref = case_confidence(_runs("a", [0.7, 0.7, 0.7]))["a"]
    bar = NoiseBar(
        k=2,
        n=3,
        cases=1,
        df=2,
        sigma=0.3,
        sigma_source="pooled_run_sd",
        margin_mean=0.2,
        margin_floor=0.5,
    )
    cand_ok = case_confidence(_runs("a", [0.65, 0.7, 0.7]))["a"]
    ok, reason = case_not_worse(ref, cand_ok, bar)
    assert ok and reason == "ok"
    cand_mean = case_confidence(_runs("a", [0.2, 0.2, 0.2], passed=True))["a"]
    ok2, reason2 = case_not_worse(ref, cand_mean, bar)
    assert not ok2 and reason2 == "mean_drop"
    ref2 = case_confidence(_runs("a", [1.0, 0.6, 0.9]))["a"]
    cand_floor = case_confidence(_runs("a", [1.0, 0.05, 0.9], passed=True))["a"]
    ok3, reason3 = case_not_worse(ref2, cand_floor, bar)
    assert not ok3 and reason3 == "floor_drop"


def test_not_worse_binary_fail_override() -> None:
    from skillgate_ai.optimize.confidence import NoiseBar

    ref = case_confidence(_runs("a", [1.0, 1.0, 1.0], passed=True))["a"]
    bar = NoiseBar(
        k=2,
        n=3,
        cases=1,
        df=2,
        sigma=0.01,
        sigma_source="quantization",
        margin_mean=0.01,
        margin_floor=0.01,
    )
    cand_runs = [
        _FakeRun("a", 0, True, confidence_score=1.0, confidence_source="jev"),
        _FakeRun("a", 1, True, confidence_score=1.0, confidence_source="jev"),
        _FakeRun("a", 2, False, confidence_score=0.99, confidence_source="jev"),
    ]
    cand = case_confidence(cand_runs)["a"]
    ok, reason = case_not_worse(ref, cand, bar)
    assert not ok and reason == "binary_fail"


def test_rank_targets_kind_tiebreaker_failure_before_edge() -> None:
    from skillgate_ai.optimize.confidence import rank_targets

    tie_min, tie_range, tie_mean = 0.5, 0.4, 0.7
    conf = case_confidence(
        _runs("edge_case", [tie_mean, tie_min, tie_mean + tie_range])
        + _runs("fail_case", [tie_mean, tie_min, tie_mean + tie_range])
    )
    kinds = {"edge_case": "edge", "fail_case": "failure"}
    targets = rank_targets(conf, kinds)
    assert [t.case_id for t in targets] == ["fail_case", "edge_case"]


def test_flaky_case_ranks_above_steady_same_mean() -> None:
    conf = case_confidence(
        _runs("flaky", [1.0, 0.4, 0.7])
        + _runs("steady", [0.7, 0.7, 0.7])
        + _runs("perfect", [1.0, 1.0, 1.0])
    )
    kinds = {"flaky": "failure", "steady": "normal", "perfect": "normal"}
    targets = rank_targets(conf, kinds)
    ids = [t.case_id for t in targets]
    assert "perfect" not in ids
    assert ids[0] == "flaky"
    assert targets[0].rank == 1


def test_edit_raising_mean_but_lowering_floor_rejected() -> None:

    ref = case_confidence(_runs("a", [0.6, 0.6, 0.6]))
    cand = case_confidence(_runs("a", [1.0, 1.0, 0.3]))
    bar = noise_bar(ref, n=3)
    d = edit_decision(ref, cand, ["a"], bar)
    assert not d.accepted and d.reason == "no_floor_or_range_gain"


def test_edit_raising_floor_accepted() -> None:
    ref = case_confidence(
        _runs("a", [1.0, 0.2, 0.6]) + _runs("b", [1.0, 0.2, 0.6]) + _runs("c", [1.0, 0.2, 0.6])
    )
    cand = case_confidence(
        _runs("a", [1.0, 0.9, 0.95]) + _runs("b", [1.0, 0.9, 0.95]) + _runs("c", [1.0, 0.9, 0.95])
    )
    bar = noise_bar(ref, n=3)
    d = edit_decision(ref, cand, ["a", "b", "c"], bar)
    assert d.accepted


def test_edit_lowering_mean_beyond_noise_rejected() -> None:
    ref = case_confidence(
        _runs("a", [0.5, 0.6, 0.9]) + _runs("b", [0.5, 0.6, 0.9]) + _runs("c", [0.5, 0.6, 0.9])
    )
    cand = case_confidence(
        _runs("a", [0.5, 0.6, 0.2]) + _runs("b", [0.5, 0.6, 0.2]) + _runs("c", [0.5, 0.6, 0.2])
    )
    bar = noise_bar(ref, n=3)
    d = edit_decision(ref, cand, ["a", "b", "c"], bar)
    assert not d.accepted and d.reason == "mean_drop"


def test_second_bar_binary_agreeing_runs_uses_quantization() -> None:
    from types import SimpleNamespace

    from skillgate_ai.optimize.second_judge import SecondVerdict

    verdict = SecondVerdict(True, "ok", False, 0.0, 0, False)
    runs = []
    for case in ("a", "b"):
        for i in range(3):
            runs.append(
                SimpleNamespace(
                    case_id=case,
                    run_index=i,
                    second=verdict,
                    passed=True,
                    errored=False,
                    confidence_score=1.0,
                    confidence_source="binary",
                    key_scores=(),
                )
            )
    conf = case_confidence(runs, verdict="second")
    assert all(c.source == "binary" for c in conf.values())
    bar = noise_bar(conf, n=3)
    assert bar.sigma_source == "quantization"
    assert bar.sigma == pytest.approx(1 / 3)


def test_all_not_worse_rows() -> None:
    ref = case_confidence(_runs("a", [0.7, 0.7, 0.7]))
    cand = case_confidence(_runs("a", [0.7, 0.7, 0.7]))
    bar = noise_bar(ref, n=3)
    ok, rows = all_not_worse(ref, cand, ["a"], bar)
    assert ok and rows[0]["ok"] is True
