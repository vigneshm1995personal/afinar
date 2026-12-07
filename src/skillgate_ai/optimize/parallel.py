"""Bounded parallelism for optimize case scoring."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

from skillgate_ai.optimize.config import OptimizeConfig

T = TypeVar("T")
R = TypeVar("R")

PARALLEL_MAX = 4
SERIAL_HARNESSES = frozenset({"demo"})


def effective_parallel(cfg: OptimizeConfig, *, harness: str | None, fresh: bool) -> int:
    if fresh:
        return 1
    h = (harness or cfg.harness or "").strip().lower()
    if h in SERIAL_HARNESSES:
        return 1
    requested = max(1, int(cfg.parallel))
    return min(requested, PARALLEL_MAX)


def run_parallel(
    items: Sequence[T],
    workers: int,
    fn: Callable[[T], R],
) -> list[R]:
    n = max(1, int(workers))
    if n == 1 or len(items) <= 1:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(max_workers=min(n, len(items))) as pool:
        return list(pool.map(fn, items))
