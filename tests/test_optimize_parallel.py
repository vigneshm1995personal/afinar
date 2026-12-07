from __future__ import annotations

from skillgate_ai.optimize.parallel import run_parallel


def test_run_parallel_respects_worker_cap() -> None:
    seen: list[int] = []

    def fn(x: int) -> int:
        seen.append(x)
        return x * 2

    out = run_parallel([1, 2, 3, 4], 2, fn)
    assert out == [2, 4, 6, 8]
    assert seen == [1, 2, 3, 4]
