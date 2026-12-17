"""Unit tests for tests/integration/_live.py helpers (§4.10)."""

from __future__ import annotations

import pytest
from _live import (
    LIVE_ENV,
    LIVE_ROOT_ENV,
    live_smoke_enabled,
    live_smoke_root,
    require_afinar_cli,
    require_live_smoke_root,
)


def test_live_smoke_enabled_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(LIVE_ENV, raising=False)
    assert live_smoke_enabled() is False


def test_live_smoke_enabled_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(LIVE_ENV, "1")
    assert live_smoke_enabled() is True


def test_live_smoke_root_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(LIVE_ROOT_ENV, raising=False)
    assert live_smoke_root() is None


def test_live_smoke_root_invalid_path(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    missing = tmp_path / "nope"
    monkeypatch.setenv(LIVE_ROOT_ENV, str(missing))
    assert live_smoke_root() is None


def test_require_live_smoke_root_skips(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(LIVE_ROOT_ENV, raising=False)
    with pytest.raises(pytest.skip.Exception):
        require_live_smoke_root()


def test_require_afinar_cli_skips_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    with pytest.raises(pytest.skip.Exception):
        require_afinar_cli()
