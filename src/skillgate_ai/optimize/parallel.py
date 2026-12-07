"""Bounded parallelism for optimize agent runs."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

T = TypeVar("T")
R = TypeVar("R")

PARALLEL_DEFAULT = 3
PARALLEL_MAX = 4
SERIAL_HARNESSES = frozenset({"ollama", "local"})


def effective_parallel(requested: int, *, harness: str, isolate_mcp: bool) -> int:
    h = (harness or "").strip().lower()
    if h in SERIAL_HARNESSES or not isolate_mcp:
        return 1
    return max(1, min(int(requested), PARALLEL_MAX))


def parallel_note(requested: int, *, harness: str, isolate_mcp: bool) -> str:
    h = (harness or "").strip().lower()
    if h in SERIAL_HARNESSES:
        return "ollama runs one agent at a time"
    if not isolate_mcp:
        return "MCP isolation is off"
    return ""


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
