"""Keyless tests for integration/_live.py."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from _live import (
    harness_binary,
    live_child_env,
    live_smoke_enabled,
    live_smoke_root,
    parse_live_harnesses,
    write_smoke_pack,
)

from afinar.case_pack.pins import load_case_pack
from afinar.compat_env import legacy_name, new_name

pytestmark = pytest.mark.integration


def test_live_smoke_enabled_either_env() -> None:
    assert live_smoke_enabled({"AFINAR_LIVE_SMOKE": "1"}) is True
    assert live_smoke_enabled({legacy_name("LIVE_SMOKE"): "1"}) is True
    assert live_smoke_enabled({}) is False
    assert live_smoke_enabled({"AFINAR_LIVE_SMOKE": "true"}) is False


def test_parse_live_harnesses_default_all() -> None:
    assert parse_live_harnesses(None) == ["cursor-agent", "claude", "codex"]
    assert parse_live_harnesses("") == ["cursor-agent", "claude", "codex"]


def test_parse_live_harnesses_aliases_and_order() -> None:
    assert parse_live_harnesses("codex, cursor ,claude-code,codex") == [
        "cursor-agent",
        "claude",
        "codex",
    ]


def test_parse_live_harnesses_unknown_raises() -> None:
    with pytest.raises(ValueError, match="gemini"):
        parse_live_harnesses("gemini")


def test_live_smoke_root_prefers_afinar(tmp_path: Path) -> None:
    a = tmp_path / "afinar"
    b = tmp_path / "skill"
    a.mkdir()
    b.mkdir()
    env = {new_name("LIVE_SMOKE_ROOT"): str(a), legacy_name("LIVE_SMOKE_ROOT"): str(b)}
    assert live_smoke_root(env) == a
    assert live_smoke_root({"AFINAR_LIVE_SMOKE_ROOT": str(tmp_path / "missing")}) is None


def test_harness_binary_resolves_from_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    claude = bindir / "claude"
    claude.write_text("#!/bin/sh\n", encoding="utf-8")
    claude.chmod(claude.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert harness_binary("claude", {}).endswith("claude")
    assert harness_binary("codex", {}) is None


def test_live_child_env_uses_snapshot_home(tmp_path: Path) -> None:
    env = live_child_env(
        {"HOME": "/real", "PATH": "/p", "CURSOR_API_KEY": "x", "USERPROFILE": "/real"},
        root=tmp_path,
    )
    assert env["HOME"] == "/real"
    assert env["USERPROFILE"] == "/real"
    assert "CURSOR_API_KEY" not in env
    assert env[new_name("ROOT")] == str(tmp_path)
    assert env[legacy_name("ROOT")] == str(tmp_path)
    assert "CODEX_HOME" not in env


def test_write_smoke_pack_is_valid(tmp_path: Path) -> None:
    dest = write_smoke_pack(tmp_path / "smoke-echo")
    assert load_case_pack(dest).cases[0].id == "smoke-echo-write"
    baseline = write_smoke_pack(tmp_path / "baseline" / "smoke-echo", with_instructions=False)
    assert not (baseline / "evals" / "cases.yaml").is_file()
