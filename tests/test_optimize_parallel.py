from __future__ import annotations

from optimize_build_util import build_cfg

from skillgate_ai.optimize.config import OptimizeConfig
from skillgate_ai.optimize.parallel import (
    PARALLEL_MAX,
    SERIAL_HARNESSES,
    effective_parallel,
    run_parallel,
)

FIXTURES = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"


def _cfg(**extra: object) -> OptimizeConfig:
    return build_cfg(EXPANDED, {"dry_run": True, "budget_usd": 50, **extra})


def test_run_parallel_respects_worker_cap() -> None:
    seen: list[int] = []

    def fn(x: int) -> int:
        seen.append(x)
        return x * 2

    out = run_parallel([1, 2, 3, 4], 2, fn)
    assert out == [2, 4, 6, 8]
    assert seen == [1, 2, 3, 4]


def test_effective_parallel_caps_at_four() -> None:
    cfg = _cfg(parallel=4)
    assert (
        effective_parallel(cfg.parallel, harness="claude", isolate_mcp=cfg.isolate_mcp)
        == PARALLEL_MAX
    )


def test_serial_harnesses_force_parallel_one() -> None:
    cfg = _cfg(parallel=4)
    for h in SERIAL_HARNESSES:
        assert effective_parallel(cfg.parallel, harness=h, isolate_mcp=cfg.isolate_mcp) == 1
