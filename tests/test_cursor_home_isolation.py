"""CHOE-76: cursor-agent HOME isolation for API-key runs."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from test_harness_auth import _FakeSandbox, _stub_run
from test_judge import _cfg

from afinar.compat_paths import WORKSPACE_STATE_DIRNAME
from afinar.harness import AUTH_API_KEY, CursorAgentHarness
from afinar.harness.cursor_env import cursor_runner_child_env
from afinar.sandbox import _sandbox_env


@pytest.fixture(autouse=True)
def _cursor_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("afinar.harness.auth._cursor_ready", lambda _c: True)
    monkeypatch.setattr("afinar.harness.bins._resolve_agent_bin", lambda _p: "/bin/agent")
    _stub_run(monkeypatch)


def test_api_key_run_isolates_home_inside_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    sandbox = _FakeSandbox(ws)
    CursorAgentHarness(_cfg(cursor_api_key="cur-test")).run(sandbox, "task", [], timeout_sec=5)
    fake = Path(sandbox.env["HOME"])
    assert fake == ws / WORKSPACE_STATE_DIRNAME / "cursor-home"
    assert fake.is_dir()
    assert fake.is_relative_to(ws)


def test_api_key_run_preserves_auth_and_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    real_home = Path(os.environ["HOME"])
    ws = tmp_path / "ws"
    ws.mkdir()
    sandbox = _FakeSandbox(ws)
    result = CursorAgentHarness(_cfg(cursor_api_key="cur-test")).run(
        sandbox, "task", [], timeout_sec=5
    )
    assert sandbox.env["CURSOR_API_KEY"] == "cur-test"
    assert sandbox.env["AGENT_CLI_CREDENTIAL_STORE"] == "memory"
    assert sandbox.env["CURSOR_CONFIG_DIR"] == str(real_home / ".cursor")
    assert sandbox.env["CURSOR_DATA_DIR"] == str(real_home / ".cursor")
    assert "--workspace" in sandbox.command and str(ws) in sandbox.command
    assert "--trust" in sandbox.command
    assert result.auth_mode == AUTH_API_KEY


def test_config_dir_follows_xdg_config_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    ws = tmp_path / "ws"
    ws.mkdir()
    sandbox = _FakeSandbox(ws)
    CursorAgentHarness(_cfg(cursor_api_key="cur-test")).run(sandbox, "task", [], timeout_sec=5)
    assert sandbox.env["CURSOR_CONFIG_DIR"] == str(xdg / "cursor")


def test_isolated_home_has_no_global_skill_dirs(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    sandbox = _FakeSandbox(ws)
    CursorAgentHarness(_cfg(cursor_api_key="cur-test")).run(sandbox, "task", [], timeout_sec=5)
    fake = Path(sandbox.env["HOME"])
    for sub in (
        ".claude/skills",
        ".codex/skills",
        ".cursor/skills",
        ".agents/skills",
    ):
        assert not (fake / sub).exists()


def test_real_global_skill_dirs_untouched(tmp_path: Path) -> None:
    real_home = Path(os.environ["HOME"])
    sentinels: dict[Path, bytes] = {}
    listings: dict[Path, list[str]] = {}
    mtimes: dict[Path, int] = {}
    for vendor, name in (("claude", "a"), ("codex", "b"), ("cursor", "c")):
        skill_dir = real_home / f".{vendor}" / "skills" / name
        skill_dir.mkdir(parents=True, exist_ok=True)
        path = skill_dir / "SKILL.md"
        path.write_bytes(f"sentinel-{vendor}-{name}".encode())
        parent = skill_dir.parent
        listings[parent] = sorted(os.listdir(parent))
        sentinels[path] = path.read_bytes()
        mtimes[path] = path.stat().st_mtime_ns
    ws = tmp_path / "ws"
    ws.mkdir()
    sandbox = _FakeSandbox(ws)
    CursorAgentHarness(_cfg(cursor_api_key="cur-test")).run(sandbox, "task", [], timeout_sec=5)
    for vendor in ("claude", "codex", "cursor"):
        parent = real_home / f".{vendor}" / "skills"
        assert sorted(os.listdir(parent)) == listings[parent]
        assert not any(
            p.name.endswith("-hidden") or "round-" in p.name
            for p in (real_home / f".{vendor}").iterdir()
        )
    for path, data in sentinels.items():
        assert path.read_bytes() == data
        assert path.stat().st_mtime_ns == mtimes[path]


def test_cli_login_run_keeps_host_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("afinar.harness.auth._probe_cursor_login_status", lambda *_a, **_k: True)
    ws = tmp_path / "ws"
    ws.mkdir()
    sandbox = _FakeSandbox(ws)
    CursorAgentHarness(_cfg(cursor_api_key=None)).run(sandbox, "task", [], timeout_sec=5)
    assert "HOME" not in sandbox.env
    assert "AGENT_CLI_CREDENTIAL_STORE" not in sandbox.env
    assert not (ws / WORKSPACE_STATE_DIRNAME / "cursor-home").exists()


def test_docker_sandbox_skips_home_isolation(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    class _AliasSandbox(_FakeSandbox):
        workspace_aliases = ("/work",)

    sandbox = _AliasSandbox(ws)
    CursorAgentHarness(_cfg(cursor_api_key="cur-test")).run(sandbox, "task", [], timeout_sec=5)
    assert "HOME" not in sandbox.env
    assert "AGENT_CLI_CREDENTIAL_STORE" not in sandbox.env


def test_sandbox_env_keeps_home_override() -> None:
    out = _sandbox_env({"HOME": "/x/fake", "AGENT_CLI_CREDENTIAL_STORE": "memory"})
    assert out["HOME"] == "/x/fake"
    assert out["AGENT_CLI_CREDENTIAL_STORE"] == "memory"


def test_runner_env_unchanged_for_diagnostics() -> None:
    assert cursor_runner_child_env(_cfg(cursor_api_key="cur-test"))["HOME"] == os.environ["HOME"]
