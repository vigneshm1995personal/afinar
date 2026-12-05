"""Skill pack optimizer (CLI: skillgate optimize)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from skillgate_ai.optimize.run import OptimizeOutcome

__all__ = ["OptimizeOutcome", "run_optimize"]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from skillgate_ai.optimize import run as run_mod

        return getattr(run_mod, name)
    raise AttributeError(name)
