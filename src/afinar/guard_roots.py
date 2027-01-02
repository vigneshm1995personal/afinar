"""Extra folders the workspace guard protects for the length of one operation."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import Path

EXTRA_PROTECTED: ContextVar[tuple[Path, ...]] = ContextVar("extra_protected", default=())


@contextlib.contextmanager
def extra_protected_roots(*paths: Path) -> Iterator[None]:
    """Also void runs that read these folders, for as long as the block lasts."""
    token = EXTRA_PROTECTED.set((*EXTRA_PROTECTED.get(), *paths))
    try:
        yield
    finally:
        EXTRA_PROTECTED.reset(token)
