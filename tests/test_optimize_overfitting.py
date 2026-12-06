from __future__ import annotations

from skillgate_ai.optimize.confidence import (
    RangeStats,
    kind_gap,
)


def _stat(min_v: float, mean: float, max_v: float, *, n: int = 3) -> RangeStats:
    return RangeStats(n=n, min=min_v, mean=mean, max=max_v, range=max_v - min_v, sd=0.1)


def _cc(case_id: str, *, min_v: float, mean: float, max_v: float) -> dict:
    from skillgate_ai.optimize.confidence import CaseConfidence

    st = _stat(min_v, mean, max_v)
    return CaseConfidence(
        case_id=case_id,
        stats=st,
        per_key={},
        pass_rate=1.0,
        all_passed=True,
        any_failed=False,
        source="binary",
        worst_run_index=0,
        worst_rationale=(),
    )


def test_train_only_gain_gives_fail() -> None:
    train_ref = {"t": _cc("t", min_v=0.5, mean=0.5, max_v=0.5)}
    train_new = {"t": _cc("t", min_v=0.9, mean=0.9, max_v=0.9)}
    held_ref = {"h": _cc("h", min_v=0.5, mean=0.5, max_v=0.5)}
    held_new = {"h": _cc("h", min_v=0.5, mean=0.5, max_v=0.5)}
    from skillgate_ai.optimize.confidence import noise_bar

    bar_t = noise_bar(train_ref, n=3)
    bar_h = noise_bar(held_ref, n=3)
    gap = kind_gap(train_ref, train_new, held_ref, held_new, ["t"], ["h"], bar_t, bar_h)
    assert gap["verdict"] == "FAIL"


def test_balanced_gain_gives_pass() -> None:
    train_ref = {"t": _cc("t", min_v=0.3, mean=0.3, max_v=0.3)}
    train_new = {"t": _cc("t", min_v=0.6, mean=0.6, max_v=0.6)}
    held_ref = {"h": _cc("h", min_v=0.3, mean=0.3, max_v=0.3)}
    held_new = {"h": _cc("h", min_v=0.6, mean=0.6, max_v=0.6)}
    from skillgate_ai.optimize.confidence import noise_bar

    bar_t = noise_bar(train_ref, n=3)
    bar_h = noise_bar(held_ref, n=3)
    gap = kind_gap(train_ref, train_new, held_ref, held_new, ["t"], ["h"], bar_t, bar_h)
    assert gap["verdict"] == "PASS"


def test_gap_with_held_out_improved_gives_warn() -> None:
    train_ref = {f"t{i}": _cc(f"t{i}", min_v=0.2, mean=0.2, max_v=0.2) for i in range(4)}
    train_new = {f"t{i}": _cc(f"t{i}", min_v=0.8, mean=0.8, max_v=0.8) for i in range(4)}
    held_ref = {f"h{i}": _cc(f"h{i}", min_v=0.2, mean=0.2, max_v=0.2) for i in range(4)}
    held_new = {f"h{i}": _cc(f"h{i}", min_v=0.4, mean=0.4, max_v=0.4) for i in range(4)}
    from skillgate_ai.optimize.confidence import noise_bar

    train_ids = list(train_ref)
    held_ids = list(held_ref)
    bar_t = noise_bar(train_ref, n=3)
    bar_h = noise_bar(held_ref, n=3)
    gap = kind_gap(
        train_ref, train_new, held_ref, held_new, train_ids, held_ids, bar_t, bar_h
    )
    assert gap["verdict"] == "WARN"
