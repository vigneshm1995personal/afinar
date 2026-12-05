from __future__ import annotations

import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_judge import _cfg

from skillgate_ai.engine import task_timeout_sec
from skillgate_ai.engine.task import stage_claude_native_for_harness
from skillgate_ai.errors import HarnessError
from skillgate_ai.harness import (
    AUTH_LOCAL,
    OllamaHarness,
    _claude_code_exec_command,
    claude_native_skills_enabled,
    local_child_env,
    require_local_model,
    validate_local_endpoint,
)
from skillgate_ai.harness.local import LOCAL_AUTH_TOKEN, list_local_models, local_model_present
from skillgate_ai.ingest import Skill
from skillgate_ai.sandbox import _sandbox_env, prepare_workspace


@pytest.mark.parametrize(
    "raw",
    [
        "http://127.0.0.1:11434",
        "http://localhost:11434/",
        "http://[::1]:11434",
    ],
)
def test_validate_endpoint_accepts_loopback(raw: str) -> None:
    out = validate_local_endpoint(raw)
    assert not out.endswith("/")


@pytest.mark.parametrize(
    "raw",
    [
        "http://192.168.1.5:11434",
        "http://example.com",
        "http://127.0.0.1.evil.com:11434",
        "http://user:pw@127.0.0.1:11434",
        "http://@127.0.0.1:11434",
        "http://:@127.0.0.1:11434",
        "ftp://127.0.0.1",
        "http://127.0.0.1:11434/v1",
        "http://0.0.0.0:11434",
    ],
)
def test_validate_endpoint_rejects_non_loopback(raw: str) -> None:
    with pytest.raises(HarnessError) as caught:
        validate_local_endpoint(raw)
    err = caught.value
    assert err.exit_code == 2
    blob = f"{err.message} {err.hint or ''}"
    assert "pw" not in blob


def test_probe_lists_models(fake_ollama: tuple[str, object, list]) -> None:
    url, _set, hits = fake_ollama
    assert list_local_models(url) == ["qwen3.5:9b"]
    assert any(item.get("path") == "/api/tags" for item in hits)


def test_probe_ignores_proxy_env(
    fake_ollama: tuple[str, object, list], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, _set, _hits = fake_ollama
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    assert list_local_models(url) == ["qwen3.5:9b"]


def test_probe_does_not_follow_redirect() -> None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/api/tags":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:9/evil")
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    base_url = f"http://{host}:{port}"
    try:
        with pytest.raises(HarnessError) as caught:
            list_local_models(base_url)
        blob = f"{caught.value.message} {caught.value.hint or ''}"
        assert "evil" not in blob
        assert "127.0.0.1:9" not in blob
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_require_model_unreachable_hint() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    cfg = _cfg(local_endpoint=f"http://127.0.0.1:{port}", local_model="qwen3.5:9b")
    with pytest.raises(HarnessError) as caught:
        require_local_model(cfg)
    assert "ollama serve" in (caught.value.hint or "")


def test_require_model_missing_hint(fake_ollama: tuple[str, object, list]) -> None:
    url, _set, _hits = fake_ollama
    cfg = _cfg(local_endpoint=url, local_model="llama9:1b")
    with pytest.raises(HarnessError) as caught:
        require_local_model(cfg)
    assert "ollama pull llama9:1b" in (caught.value.hint or "")


def test_model_latest_tag_match() -> None:
    assert local_model_present("qwen3.5", ["qwen3.5:latest"])


def test_require_model_needs_explicit_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    cfg = _cfg(local_model=None)
    with pytest.raises(HarnessError) as caught:
        require_local_model(cfg)
    assert "--model" in (caught.value.hint or "")


def test_local_child_env_contents(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    env = local_child_env(ws, endpoint="http://127.0.0.1:11434", model="qwen3.5:9b", task="do it")
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:11434"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "ollama"
    assert env["ANTHROPIC_MODEL"] == "qwen3.5:9b"
    assert env["ANTHROPIC_SMALL_FAST_MODEL"] == "qwen3.5:9b"
    assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
    assert env["CLAUDE_CODE_DISABLE_BUNDLED_SKILLS"] == "1"
    assert "127.0.0.1" in env["NO_PROXY"]
    assert "ANTHROPIC_API_KEY" not in env
    assert str(ws) in env["HOME"]
    assert str(ws) in env["CLAUDE_CONFIG_DIR"]


def test_no_ambient_anthropic_key_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_ollama: tuple[str, object, list],
    caplog: pytest.LogCaptureFixture,
) -> None:
    url, _set, hits = fake_ollama
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-REAL-ambient-123")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "sk-ant-REAL-token-456")
    cfg = _cfg(
        anthropic_api_key="sk-ant-STORE-789",
        local_endpoint=url,
        local_model="qwen3.5:9b",
    )
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_claude_bin", lambda _p: "/bin/claude")
    seen: dict[str, object] = {}

    class _Sandbox:
        workspace = tmp_path / "ws"

        def run(self, command, *, env=None, timeout=0, cwd=None):
            merged = _sandbox_env(env)
            seen["merged"] = merged
            seen["command"] = list(command)
            return subprocess.CompletedProcess(command, 0, stdout='{"type":"result"}\n', stderr="")

    _Sandbox.workspace.mkdir(parents=True, exist_ok=True)
    result = OllamaHarness(cfg).run(_Sandbox(), "task", [], timeout_sec=5)
    merged = seen["merged"]
    assert isinstance(merged, dict)
    secrets = ("sk-ant-REAL-ambient-123", "sk-ant-STORE-789", "sk-ant-REAL-token-456")
    for value in merged.values():
        for secret in secrets:
            assert secret not in str(value)
    command = seen["command"]
    assert isinstance(command, list)
    for secret in secrets:
        assert secret not in " ".join(str(part) for part in command)
    for secret in secrets:
        assert secret not in result.stdout
        assert secret not in result.transcript
        assert secret not in caplog.text
    for item in hits:
        headers = item.get("headers") or {}
        for secret in secrets:
            assert secret not in str(headers)
    assert merged["ANTHROPIC_AUTH_TOKEN"] == LOCAL_AUTH_TOKEN


def test_ollama_harness_command_and_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_ollama: tuple[str, object, list]
) -> None:
    url, _set, _hits = fake_ollama
    cfg = _cfg(local_endpoint=url, local_model="qwen3.5:9b")
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_claude_bin", lambda _p: "/bin/claude")
    monkeypatch.setattr(
        "skillgate_ai.harness.selection._resolve_trigger_evidence", lambda *a, **k: (None, [])
    )
    monkeypatch.setattr("skillgate_ai.harness.selection._write_selection", lambda *a, **k: None)
    seen: dict[str, object] = {}

    class _Sandbox:
        workspace = tmp_path / "ws"

        def run(self, command, *, env=None, timeout=0, cwd=None):
            seen["command"] = list(command)
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    _Sandbox.workspace.mkdir(parents=True, exist_ok=True)
    result = OllamaHarness(cfg).run(_Sandbox(), "task", [], timeout_sec=5)
    command = seen["command"]
    assert isinstance(command, list)
    assert "qwen3.5:9b" in command
    assert "--tools" in command
    assert "--output-format" in command
    assert command[command.index("--output-format") + 1] == "stream-json"
    assert result.auth_mode == AUTH_LOCAL


def test_ollama_harness_model_not_found_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_ollama: tuple[str, object, list]
) -> None:
    url, _set, _hits = fake_ollama
    cfg = _cfg(local_endpoint=url, local_model="qwen3.5:9b")
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_claude_bin", lambda _p: "/bin/claude")
    monkeypatch.setattr(
        "skillgate_ai.harness.selection._resolve_trigger_evidence", lambda *a, **k: (None, [])
    )
    monkeypatch.setattr("skillgate_ai.harness.selection._write_selection", lambda *a, **k: None)

    class _Sandbox:
        workspace = tmp_path / "ws"

        def run(self, command, *, env=None, timeout=0, cwd=None):
            return subprocess.CompletedProcess(
                command,
                0,
                stdout='model "qwen3.5:9b" not found, try pulling it first\n',
                stderr="",
            )

    _Sandbox.workspace.mkdir(parents=True, exist_ok=True)
    with pytest.raises(HarnessError) as caught:
        OllamaHarness(cfg).run(_Sandbox(), "task", [], timeout_sec=5)
    assert "ollama pull" in (caught.value.hint or "")


def test_claude_exec_command_unchanged_without_tools() -> None:
    cmd = _claude_code_exec_command("/bin/claude", "x")
    assert "--tools" not in cmd


def test_stage_native_skills_for_ollama(tmp_path: Path) -> None:
    if not claude_native_skills_enabled():
        pytest.skip("native skills disabled")
    pack = tmp_path / "payroll-prep"
    pack.mkdir()
    (pack / "SKILL.md").write_text(
        "---\nname: payroll-prep\ndescription: x\n---\n# x\n", encoding="utf-8"
    )
    skill = Skill(path=pack, name="payroll-prep", description="x", body="# x\n")
    ws = tmp_path / "ws"
    harness = SimpleNamespace(name="ollama")
    prepare_workspace(ws, [skill], [], stage_claude_native=stage_claude_native_for_harness(harness))
    assert (ws / ".claude" / "skills" / "payroll-prep" / "SKILL.md").is_file()


def test_timeout_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    from skillgate_ai.scorers import ScorerSpec
    from skillgate_ai.suite import SuiteSpec, TaskSpec

    task = TaskSpec(
        id="t1",
        prompt="go",
        scorers=[ScorerSpec(type="skill_trigger")],
        timeout_sec=None,
    )
    spec = SuiteSpec(suite="s", skill="demo", timeout_sec=300, tasks=[task])
    assert task_timeout_sec(task, spec, harness_floor=900) == 900
    assert task_timeout_sec(task, spec, timeout_override=120, harness_floor=900) == 120
    monkeypatch.setenv("SKILLGATE_TASK_TIMEOUT_SEC", "60")
    assert task_timeout_sec(task, spec, harness_floor=900) == 60
    monkeypatch.delenv("SKILLGATE_TASK_TIMEOUT_SEC", raising=False)
    assert task_timeout_sec(task, spec) == 300
