"""Live OTLP / Kubit smoke helpers (tests/integration only)."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

LIVE_ENV = "SKILLGATE_LIVE_SMOKE"
LIVE_ROOT_ENV = "SKILLGATE_LIVE_SMOKE_ROOT"


def live_smoke_enabled() -> bool:
    return os.environ.get(LIVE_ENV) == "1"


def live_smoke_root() -> Path | None:
    raw = os.environ.get(LIVE_ROOT_ENV, "")
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_dir() else None


def require_live_smoke_root() -> Path:
    root = live_smoke_root()
    if root is None:
        pytest.skip(f"set {LIVE_ROOT_ENV} to a workspace with keys")
    return root


def require_afinar_cli() -> str:
    binary = shutil.which("afinar", path=str(Path(sys.executable).parent))
    if binary is None:
        pytest.skip("afinar not installed in venv")
    return binary
