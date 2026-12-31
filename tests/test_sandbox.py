from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import pytest

from afinar.errors import HarnessError, SandboxError
from afinar.live import RunControl
from afinar.sandbox import (
    _LIVE,
    LocalSandbox,
    _sandbox_env,
    open_sandbox,
    running_python,
    safe_workspace_parent,
    with_running_python,
)


class _RecordingSink:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []
        self.proc: subprocess.Popen[str] | None = None

    def on_line(self, stream: str, text: str) -> None:
        self.lines.append((stream, text))

    def attach_process(self, process: subprocess.Popen[str]) -> None:
        self.proc = process

    def detach_process(self) -> None:
        self.proc = None

    def should_abort(self) -> str | None:
        return None


def test_with_running_python_rewrites_bare_python3() -> None:
    script = "/tmp/agent_entry.py"
    assert with_running_python(["python3", script]) == [sys.executable, script]
    assert with_running_python(["python", script]) == [sys.executable, script]
    assert with_running_python(["ls", "-l"]) == ["ls", "-l"]
    assert with_running_python([]) == []


def test_sandbox_env_allowlist_drops_unlisted_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FOO_TOKEN", "not-for-sandbox")
    env = _sandbox_env(None)
    assert "FOO_TOKEN" not in env


@pytest.mark.parametrize(
    "name,value",
    [
        ("CODEX_HOME", "/tmp/codex-home"),
        ("CLAUDE_CONFIG_DIR", "/tmp/claude-config"),
        ("HTTP_PROXY", "http://127.0.0.1:8080"),
        ("HTTPS_PROXY", "https://127.0.0.1:8443"),
        ("NO_PROXY", "localhost"),
        ("http_proxy", "http://127.0.0.1:8080"),
        ("https_proxy", "https://127.0.0.1:8443"),
        ("no_proxy", "localhost"),
        ("SSL_CERT_FILE", "/etc/ssl/cert.pem"),
        ("SSL_CERT_DIR", "/etc/ssl/certs"),
        ("REQUESTS_CA_BUNDLE", "/etc/ssl/ca-bundle.crt"),
    ],
)
def test_sandbox_env_allowlist_passes_harness_vars(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    env = _sandbox_env(None)
    assert env.get(name) == value


def test_sandbox_child_inherits_codex_home_from_pytest_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """conftest ``_isolate_codex_home`` must survive the sandbox allowlist."""
    isolated = str(tmp_path / "pytest-codex-home")
    monkeypatch.setenv("CODEX_HOME", isolated)
    work = tmp_path / "work"
    work.mkdir()
    sandbox = LocalSandbox(work)
    try:
        proc = sandbox.run(
            [
                sys.executable,
                "-c",
                "import os; print(os.environ.get('CODEX_HOME', ''), end='')",
            ],
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout == isolated
    finally:
        sandbox.close()


def test_sandbox_env_includes_extra_and_python_flags() -> None:
    env = _sandbox_env({"CUSTOM_FLAG": "1"})
    assert env["CUSTOM_FLAG"] == "1"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert env["PYTHONUNBUFFERED"] == "1"


def test_sandbox_env_puts_running_interpreter_first_on_path(tmp_path: Path) -> None:
    fake = str(tmp_path / "bin")
    env = _sandbox_env({"PATH": fake})
    first = env["PATH"].split(os.pathsep)[0]
    assert first == str(Path(running_python()).resolve().parent)
    assert fake in env["PATH"].split(os.pathsep)


def test_local_sandbox_python3_uses_running_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_py = fake_bin / "python3"
    fake_py.write_text("#!/bin/sh\necho FAKE-PYTHON\n", encoding="utf-8")
    fake_py.chmod(fake_py.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(fake_bin) + os.pathsep + os.environ.get("PATH", ""))
    work = tmp_path / "work"
    work.mkdir()
    sandbox = LocalSandbox(work)
    try:
        proc = sandbox.run(["python3", "-c", "import sys; print(sys.executable, end='')"])
        assert proc.returncode == 0, proc.stderr
        assert "FAKE-PYTHON" not in (proc.stdout or "")
        assert Path(proc.stdout).resolve() == Path(sys.executable).resolve()
    finally:
        sandbox.close()


def test_sandbox_runs_agent_entry_with_running_interpreter(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    script = work / "agent_entry.py"
    script.write_text("import sys; print(sys.executable, end='')\n", encoding="utf-8")
    sandbox = LocalSandbox(work)
    try:
        proc = sandbox.run(["python3", str(script)])
        assert proc.returncode == 0, proc.stderr
        assert Path(proc.stdout).resolve() == Path(sys.executable).resolve()
    finally:
        sandbox.close()


def test_docker_sandbox_fails_before_run_when_image_missing(monkeypatch) -> None:
    from afinar.sandbox import DockerSandbox

    monkeypatch.setattr("afinar.sandbox.shutil.which", lambda _name: "/usr/bin/docker")

    def fake_run(cmd, **_kwargs):
        del _kwargs
        if cmd[:3] == ["docker", "image", "inspect"] or (
            len(cmd) >= 3 and cmd[0] == "docker" and "inspect" in cmd
        ):

            class Proc:
                returncode = 1
                stdout = ""
                stderr = "Error: No such image: skillgate-sandbox:v0"

            return Proc()

        class Info:
            returncode = 0
            stdout = ""
            stderr = ""

        return Info()

    monkeypatch.setattr("afinar.sandbox.subprocess.run", fake_run)
    with pytest.raises(SandboxError, match="not installed|not found|image") as caught:
        DockerSandbox("skillgate-sandbox:v0")
    blob = f"{caught.value.message} {caught.value.hint or ''}".lower()
    assert "125" not in blob
    assert "sandbox local" in blob or "--sandbox local" in blob


def test_docker_sandbox_fails_clearly_when_daemon_down(monkeypatch) -> None:
    from afinar.sandbox import DockerSandbox

    monkeypatch.setattr("afinar.sandbox.shutil.which", lambda _name: "/usr/bin/docker")

    def fake_run(cmd, **_kwargs):
        del cmd, _kwargs

        class Proc:
            returncode = 1
            stdout = ""
            stderr = "Cannot connect to the Docker daemon. Is the docker daemon running?"

        return Proc()

    monkeypatch.setattr("afinar.sandbox.subprocess.run", fake_run)
    with pytest.raises(SandboxError, match="Docker") as caught:
        DockerSandbox("skillgate-sandbox:v0")
    blob = f"{caught.value.message} {caught.value.hint or ''}".lower()
    assert "125" not in blob
    assert "daemon" in blob or "reach docker" in blob or "start docker" in blob


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions")
def test_streaming_child_runs_in_new_session(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    sandbox = LocalSandbox(work)
    sandbox.output_sink = _RecordingSink()
    try:
        proc = sandbox.run(
            [
                sys.executable,
                "-c",
                "import os; print(os.getsid(0), os.getpgrp(), os.getpid())",
            ],
        )
        sid, pgrp, child_pid = map(int, proc.stdout.strip().split())
        assert sid == pgrp == child_pid
        assert sid != os.getsid(0)
        assert pgrp != os.getpgrp()
    finally:
        sandbox.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions")
def test_streaming_child_stdin_is_devnull(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    sandbox = LocalSandbox(work)
    sandbox.output_sink = _RecordingSink()
    try:
        proc = sandbox.run(
            [sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"],
        )
        assert proc.stdout.strip() == "''"
    finally:
        sandbox.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions")
def test_nonstreaming_child_stays_in_caller_group(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    sandbox = LocalSandbox(work)
    try:
        proc = sandbox.run(
            [
                sys.executable,
                "-c",
                "import os; print(os.getsid(0), os.getpgrp(), os.getpid())",
            ],
        )
        _, pgrp, _ = map(int, proc.stdout.strip().split())
        assert pgrp == os.getpgrp()
    finally:
        sandbox.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions")
def test_streaming_child_group_signal_cannot_reach_parent(tmp_path: Path) -> None:
    wrapper = textwrap.dedent(
        f"""
        import os, sys, signal
        from pathlib import Path
        from afinar.sandbox import LocalSandbox

        class _Sink:
            def on_line(self, *_a): pass
            def attach_process(self, *_a): pass
            def detach_process(self): pass
            def should_abort(self): return None

        work = Path({str(tmp_path)!r}) / "inner"
        work.mkdir(exist_ok=True)
        sandbox = LocalSandbox(work)
        sandbox.output_sink = _Sink()
        try:
            sandbox.run(
                [{sys.executable!r}, "-c",
                 "import os, signal, time; "
                 "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                 "os.killpg(0, signal.SIGTERM); print('sent')"],
                timeout=5,
            )
        finally:
            sandbox.close()
        print("survived", flush=True)
        """
    )
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    proc = subprocess.run(
        [sys.executable, "-c", wrapper],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "survived" in proc.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions")
def test_streaming_timeout_kills_process_group(tmp_path: Path) -> None:
    pid_file = tmp_path / "gc.pid"
    work = tmp_path / "work"
    work.mkdir()
    sandbox = LocalSandbox(work)
    sink = _RecordingSink()
    sandbox.output_sink = sink
    pid_path = str(pid_file)
    script = textwrap.dedent(
        f"""
        import os, sys, time
        from subprocess import Popen
        gp = Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        open({pid_path!r}, "w").write(str(gp.pid))
        time.sleep(120)
        """
    )
    try:
        with pytest.raises(HarnessError):
            sandbox.run([sys.executable, "-c", script], timeout=1)
    finally:
        sandbox.close()
    grandchild_pid = int(pid_file.read_text())
    gone = False
    for _ in range(30):
        try:
            os.kill(grandchild_pid, 0)
        except ProcessLookupError:
            gone = True
            break
        time.sleep(0.1)
    assert gone


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions")
def test_run_control_kill_terminates_process_group(tmp_path: Path) -> None:
    pid_file = tmp_path / "gc.pid"
    work = tmp_path / "work"
    work.mkdir()
    sandbox = LocalSandbox(work)
    control = RunControl("t")
    control.begin_task("x")
    sandbox.output_sink = control
    pid_path = str(pid_file)
    script = textwrap.dedent(
        f"""
        import os, sys, time
        from subprocess import Popen
        gp = Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        open({pid_path!r}, "w").write(str(gp.pid))
        time.sleep(120)
        """
    )

    import threading

    err: list[BaseException] = []

    def run() -> None:
        try:
            sandbox.run([sys.executable, "-c", script], timeout=120)
        except BaseException as exc:  # noqa: BLE001
            err.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    deadline = time.monotonic() + 5.0
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert pid_file.exists()
    control.request_kill()
    thread.join(timeout=5.0)
    sandbox.close()
    grandchild_pid = int(pid_file.read_text())
    gone = False
    for _ in range(30):
        try:
            os.kill(grandchild_pid, 0)
        except ProcessLookupError:
            gone = True
            break
        time.sleep(0.1)
    assert gone


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions")
def test_streaming_registers_and_clears_live_group(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()

    class _LiveSink(_RecordingSink):
        def attach_process(self, process: subprocess.Popen[str]) -> None:
            super().attach_process(process)
            assert process in _LIVE

    sandbox = LocalSandbox(work)
    sandbox.output_sink = _LiveSink()
    try:
        sandbox.run([sys.executable, "-c", "print('hi')"], timeout=5)
        assert not _LIVE
    finally:
        sandbox.close()


def _is_within(path: str, root: str) -> bool:
    try:
        path_c = os.path.normcase(os.path.realpath(path))
        root_c = os.path.normcase(os.path.realpath(root))
        if path_c == root_c:
            return True
        return os.path.commonpath([path_c, root_c]) == root_c
    except (ValueError, OSError):
        return False


def test_local_sandbox_workspace_not_under_protected_roots(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    tmpdir = proj / "tmp"
    tmpdir.mkdir(parents=True)
    os.environ["TMPDIR"] = str(tmpdir)
    saved_tempdir = tempfile.tempdir
    tempfile.tempdir = None
    old_skillgate_tmp = os.environ.pop("SKILLGATE_TMPDIR", None)
    sandbox = LocalSandbox(protected_roots=[proj])
    try:
        assert sandbox.workspace.is_dir()
        assert sandbox.workspace.name.startswith("skillgate-")
        proj_real = os.path.realpath(str(proj))
        ws_real = os.path.realpath(str(sandbox.workspace))
        assert not _is_within(ws_real, proj_real)
    finally:
        sandbox.close()
        tempfile.tempdir = saved_tempdir
        if old_skillgate_tmp is not None:
            os.environ["SKILLGATE_TMPDIR"] = old_skillgate_tmp
        os.environ.pop("TMPDIR", None)


def _block_posix_tmp_candidate(monkeypatch: pytest.MonkeyPatch, inner_real: str) -> None:
    """Treat the posix /tmp fallback like inner without protecting all of /tmp.

    On Linux CI, pytest tmp_path lives under /tmp; protecting Path('/tmp') would
    also block a user-cache dir under tmp_path.
    """
    orig_realpath = os.path.realpath

    def realpath(path: str | bytes | os.PathLike[str]) -> str:
        if os.fspath(path) == "/tmp":
            return inner_real
        return orig_realpath(path)

    monkeypatch.setattr(os.path, "realpath", realpath)


def test_safe_workspace_parent_falls_back_to_user_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inner = tmp_path / "proj" / "t"
    inner.mkdir(parents=True)
    cache = tmp_path / "cache" / "skillgate" / "tmp"
    cache.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(inner))
    monkeypatch.setattr(
        "afinar.sandbox._user_cache_tmp",
        lambda: cache,
    )
    inner_real = os.path.realpath(str(inner))
    _block_posix_tmp_candidate(monkeypatch, inner_real)
    protected = [Path(inner_real)]
    result = safe_workspace_parent(protected)
    assert os.path.realpath(str(result)) == os.path.realpath(str(cache))


def test_safe_workspace_parent_creates_user_cache_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inner = tmp_path / "proj" / "t"
    inner.mkdir(parents=True)
    cache = tmp_path / "cache" / "skillgate" / "tmp"
    assert not cache.exists()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(inner))
    monkeypatch.setattr("afinar.sandbox._user_cache_tmp", lambda: cache)
    inner_real = os.path.realpath(str(inner))
    _block_posix_tmp_candidate(monkeypatch, inner_real)
    protected = [Path(inner_real)]
    result = safe_workspace_parent(protected)
    assert cache.is_dir()
    assert os.path.realpath(str(result)) == os.path.realpath(str(cache))


def test_safe_workspace_parent_rejects_skillgate_tmpdir_inside_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    monkeypatch.setenv("SKILLGATE_TMPDIR", str(pack / "t"))
    with pytest.raises(SandboxError) as err:
        safe_workspace_parent([pack])
    assert err.value.exit_code == 2


def test_safe_workspace_parent_honours_skillgate_tmpdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "scratch"
    monkeypatch.setenv("SKILLGATE_TMPDIR", str(scratch))
    parent = safe_workspace_parent([tmp_path / "elsewhere"])
    assert parent == Path(os.path.realpath(str(scratch)))
    assert scratch.is_dir()


def test_safe_workspace_parent_raises_when_no_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inner = tmp_path / "proj" / "t"
    inner.mkdir(parents=True)
    cache = inner / "cache"
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(inner))
    monkeypatch.setattr("afinar.sandbox._user_cache_tmp", lambda: cache)
    protected = [inner.resolve(), Path("/tmp").resolve(), cache.resolve()]
    with pytest.raises(SandboxError) as err:
        safe_workspace_parent(protected)
    assert err.value.exit_code == 2
    blob = f"{err.value.message} {err.value.hint or ''}"
    assert "AFINAR_TMPDIR" in blob


def test_local_sandbox_child_tmpdir_moved_out_of_protected_tree(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    host_tmp = proj / "host-tmp"
    host_tmp.mkdir(parents=True)
    old = os.environ.get("TMPDIR")
    os.environ["TMPDIR"] = str(host_tmp)
    sandbox = LocalSandbox(protected_roots=[proj])
    try:
        proc = sandbox.run([sys.executable, "-c", "import os; print(os.environ['TMPDIR'], end='')"])
        assert proc.returncode == 0, proc.stderr
        printed = os.path.realpath(proc.stdout)
        proj_real = os.path.realpath(str(proj))
        assert not _is_within(printed, proj_real)
        parent = os.path.realpath(str(sandbox._scratch or sandbox.workspace.parent))
        assert printed == parent
    finally:
        sandbox.close()
        if old is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = old


def test_open_sandbox_passes_protected_roots(tmp_path: Path) -> None:
    p = tmp_path / "tree"
    inner = p / "tmp"
    inner.mkdir(parents=True)
    old = os.environ.get("TMPDIR")
    os.environ["TMPDIR"] = str(inner)
    try:
        sb = open_sandbox("local", "img", protected_roots=[p])
        try:
            assert not _is_within(os.path.realpath(str(sb.workspace)), os.path.realpath(str(p)))
        finally:
            sb.close()
    finally:
        if old is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = old


def test_docker_sandbox_exposes_work_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    from afinar.sandbox import DockerSandbox

    monkeypatch.setattr("afinar.sandbox.shutil.which", lambda _name: "/usr/bin/docker")
    monkeypatch.setattr("afinar.sandbox._ensure_docker_image", lambda _img: None)
    box = DockerSandbox("skillgate-sandbox:v0")
    assert box.workspace_aliases == ("/work",)
    box.close()


def test_local_sandbox_close_retries_and_warns_on_enotempty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import errno
    import logging
    import shutil

    monkeypatch.setattr("afinar.sandbox.time.sleep", lambda _s: None)
    sb = LocalSandbox()
    assert sb._tmp is not None
    real_cleanup = sb._tmp.cleanup
    calls = {"n": 0}

    def flaky_cleanup() -> None:
        calls["n"] += 1
        if calls["n"] < 2:
            raise OSError(errno.ENOTEMPTY, "Directory not empty")
        real_cleanup()

    monkeypatch.setattr(sb._tmp, "cleanup", flaky_cleanup)
    sb.close()
    assert calls["n"] == 2

    sb2 = LocalSandbox()
    assert sb2._tmp is not None
    leftover = Path(sb2._tmp.name)

    def always_busy() -> None:
        raise OSError(errno.EBUSY, "Device or resource busy")

    monkeypatch.setattr(sb2._tmp, "cleanup", always_busy)
    with caplog.at_level(logging.WARNING, logger="afinar.sandbox"):
        sb2.close()
    assert any("Sandbox tempdir cleanup failed" in r.message for r in caplog.records)
    shutil.rmtree(leftover, ignore_errors=True)
