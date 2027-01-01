"""A codex whose sandboxed file helper never starts must not look like a skill failure."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_judge import _cfg

from afinar import proc_tree
from afinar.engine.models import infra_lost_sec
from afinar.errors import HarnessError, HarnessStallError, error_payload
from afinar.harness import codex_stall
from afinar.harness.agents import CodexCliHarness
from afinar.proc_tree import Proc
from afinar.sandbox import LocalSandbox

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process trees")

FLAG = codex_stall.FS_HELPER_FLAG

# Stands in for codex: edits the workspace, then waits on a helper that never exits while
# attempts remain in `stalls`. The helper's pid goes to `helpers`.
FAKE_CODEX = """#!{python}
import json, pathlib, subprocess, sys
if "--version" in sys.argv:
    print("codex-cli 9.9.9"); raise SystemExit(0)
state = pathlib.Path({state!r})
left = int((state / "stalls").read_text())
seen = sorted(p.name for p in pathlib.Path.cwd().iterdir() if not p.name.startswith("."))
with (state / "seen").open("a") as fh:
    fh.write(json.dumps(seen) + "\\n")
pathlib.Path("half-written.txt").write_text("partial")
pathlib.Path("input.txt").write_text("clobbered")
if left:
    print((state / "says").read_text(), flush=True)
    (state / "stalls").write_text(str(left - 1))
    helper = subprocess.Popen(
        [sys.executable, "-c", (state / "helper.py").read_text(), {flag!r}], stdin=subprocess.PIPE
    )
    with (state / "helpers").open("a") as fh:
        fh.write(f"{{helper.pid}}\\n")
    helper.stdin.close()
    helper.wait()
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 3, "output_tokens": 2}}}}))
"""


DEAD_HELPER = "import time; time.sleep(60)"
# What macOS does to the real one: suspended after each of two denied lookups, never resumed.
SUSPENDED_HELPER = "import os, signal; [os.kill(os.getpid(), signal.SIGSTOP) for _ in range(2)]"


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "state"
    folder.mkdir()
    (folder / "helper.py").write_text(DEAD_HELPER, encoding="utf-8")
    (folder / "says").write_text("{}", encoding="utf-8")
    fake = tmp_path / "codex"
    fake.write_text(
        FAKE_CODEX.format(python=sys.executable, state=str(folder), flag=FLAG), encoding="utf-8"
    )
    fake.chmod(0o755)
    monkeypatch.setattr("afinar.harness.bins._resolve_codex_bin", lambda _p: str(fake))
    monkeypatch.setattr("afinar.harness.auth._codex_ready", lambda _c: True)
    monkeypatch.setattr(codex_stall, "WAKE_SEC", 0.3)
    monkeypatch.setattr(codex_stall, "STALL_SEC", 0.9)
    monkeypatch.setattr(codex_stall, "POLL_SEC", 0.1)
    monkeypatch.setattr(codex_stall, "detection_supported", lambda: True)
    if sys.platform != "darwin":
        monkeypatch.setattr(codex_stall, "stdin_at_eof", lambda _pid: True)
    return folder


def _run(state: Path, stalls: int, *, timeout: int = 30, sink: object | None = None):
    (state / "stalls").write_text(str(stalls), encoding="utf-8")
    sandbox = LocalSandbox()
    sandbox.output_sink = sink  # type: ignore[assignment]
    (sandbox.workspace / "input.txt").write_text("original", encoding="utf-8")
    try:
        return CodexCliHarness(_cfg(codex_api_key="codex-test")).run(
            sandbox, "secret prompt text", [], timeout
        )
    finally:
        sandbox.close()


def _assert_helpers_dead(state: Path) -> None:
    for pid in map(int, (state / "helpers").read_text().split()):
        deadline = time.monotonic() + 5
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _alive(pid), f"helper {pid} survived"


def _alive(pid: int) -> bool:
    proc = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return bool(proc.stdout.strip()) and not proc.stdout.strip().startswith("Z")


def test_suspended_helper_is_woken_and_the_run_carries_on(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codex_stall, "STALL_SEC", 20.0)
    (state / "helper.py").write_text(SUSPENDED_HELPER, encoding="utf-8")
    result = _run(state, 1)
    assert result.returncode == 0
    assert len((state / "seen").read_text().splitlines()) == 1, "no retry was needed"
    (event,) = result.infra_events
    assert (event["action"], event["attempt"]) == ("resumed", 1)
    assert event["lost_sec"] == event["blocked_sec"] >= 0.3


def test_one_stall_is_voided_and_retried_in_a_clean_workspace(state: Path) -> None:
    result = _run(state, 1)
    assert result.returncode == 0
    _assert_helpers_dead(state)
    first, second = map(json.loads, (state / "seen").read_text().splitlines())
    assert first == second, "the retry must not see files from the voided attempt"
    (event,) = result.infra_events
    assert event["kind"] == "codex_fs_helper_suspended"
    assert (event["action"], event["attempt"]) == ("voided", 1)
    assert event["codex_version"] == "codex-cli 9.9.9"
    assert event["lost_sec"] >= event["blocked_sec"] >= 0.9


def test_second_stall_is_cannot_run_not_a_skill_failure(state: Path) -> None:
    with pytest.raises(HarnessStallError) as caught:
        _run(state, 2)
    _assert_helpers_dead(state)
    assert caught.value.exit_code == 2
    payload = error_payload(caught.value)
    assert [v["attempt"] for v in payload["infra_events"]] == [1, 2]
    dumped = json.dumps(payload)
    assert "secret prompt text" not in dumped
    assert str(Path.home()) not in dumped


def test_healthy_run_records_nothing(state: Path) -> None:
    result = _run(state, 0)
    assert result.returncode == 0
    assert result.infra_events == []


def test_timeout_leaves_no_orphan_helper(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_stall, "STALL_SEC", 60.0)
    with pytest.raises(HarnessError) as caught:
        _run(state, 1, timeout=5)
    assert not isinstance(caught.value, HarnessStallError)
    _assert_helpers_dead(state)


def test_live_sink_run_recovers_too(state: Path) -> None:
    from afinar.live import RunControl

    result = _run(state, 1, sink=RunControl("run1"))
    assert result.returncode == 0
    assert len(result.infra_events) == 1
    _assert_helpers_dead(state)


@pytest.mark.parametrize("live", [False, True])
def test_escape_in_a_voided_attempt_still_voids_the_check(state: Path, live: bool) -> None:
    """A clean retry must not hide that the first attempt left its workspace."""
    from afinar.errors import WorkspaceEscapeError
    from afinar.live import RunControl
    from afinar.workspace_guard import guard_harness_run

    outside = Path.home() / "private-notes" / "a.txt"
    command = {"type": "command_execution", "command": f"cat {outside}", "status": "completed"}
    event = {"type": "item.completed", "item": command}
    (state / "says").write_text(json.dumps(event), encoding="utf-8")
    result = _run(state, 1, sink=RunControl("run1") if live else None)
    assert str(outside) not in result.stdout
    sandbox = LocalSandbox()
    try:
        with pytest.raises(WorkspaceEscapeError):
            guard_harness_run(
                CodexCliHarness(_cfg()), result, sandbox, protected_roots=[outside.parent]
            )
    finally:
        sandbox.close()


def test_no_retry_while_a_process_of_the_frozen_run_survives(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("afinar.proc_tree.kill_tree", lambda proc: proc.kill() or False)
    with pytest.raises(HarnessStallError) as caught:
        _run(state, 1)
    assert [event["attempt"] for event in caught.value.infra_events] == [1]
    assert len((state / "seen").read_text().splitlines()) == 1
    for pid in map(int, (state / "helpers").read_text().split()):
        os.kill(pid, signal.SIGKILL)


def test_snapshot_is_invisible_and_restores_exactly(tmp_path: Path) -> None:
    workspace = tmp_path / "parent" / "ws"
    (workspace / "sub").mkdir(parents=True)
    (workspace / "sub" / "a.txt").write_text("a", encoding="utf-8")
    os.utime(workspace / "sub" / "a.txt", ns=(1_700_000_000_123_456_789, 1_700_000_000_123_456_789))
    (workspace / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (workspace / "run.sh").chmod(0o755)
    (workspace / "shared").mkdir()
    (workspace / "shared" / "b.txt").write_text("b", encoding="utf-8")
    (workspace / "shared" / "b.txt").chmod(0o666)
    (workspace / "shared").chmod(0o777)
    (workspace / "link").symlink_to("sub")
    (workspace / "outside").symlink_to("/etc/hosts")

    def state_of() -> dict[str, tuple[int, int, int]]:
        found = {}
        for path in sorted(workspace.rglob("*")):
            stat = path.lstat()
            found[str(path.relative_to(workspace))] = (
                stat.st_mode,
                0 if path.is_dir() else stat.st_mtime_ns,
                0 if path.is_dir() else stat.st_size,
            )
        return found

    before = state_of()
    with codex_stall.WorkspaceSnapshot(workspace) as snapshot:
        assert [p.name for p in workspace.parent.iterdir()] == ["ws"], (
            "the agent must not see a copy"
        )
        shutil.rmtree(workspace / "sub")
        (workspace / "run.sh").write_text("changed", encoding="utf-8")
        (workspace / "new.txt").write_text("x", encoding="utf-8")
        assert snapshot.restore()
    assert state_of() == before


def test_restore_never_follows_a_swapped_workspace(tmp_path: Path) -> None:
    """The agent can replace the folder itself; restoring must not empty what it points at."""
    workspace, precious = tmp_path / "ws", tmp_path / "precious"
    for folder in (workspace, precious):
        folder.mkdir()
        (folder / "keep.txt").write_text("x", encoding="utf-8")
    with codex_stall.WorkspaceSnapshot(workspace) as snapshot:
        shutil.rmtree(workspace)
        workspace.symlink_to(precious)
        assert not snapshot.restore()
        workspace.unlink()
        assert not snapshot.restore()
    assert [p.name for p in precious.iterdir()] == ["keep.txt"]


def test_no_retry_when_the_workspace_cannot_be_restored(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codex_stall.WorkspaceSnapshot, "restore", lambda _self: False)
    with pytest.raises(HarnessStallError) as caught:
        _run(state, 1)
    assert [event["attempt"] for event in caught.value.infra_events] == [1]
    _assert_helpers_dead(state)


def test_docker_runs_are_not_snapshotted(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Remote:
        workspace = state

        def run(self, command, **_kw):
            return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(codex_stall, "WorkspaceSnapshot", None)
    proc, events = codex_stall.run_codex(Remote(), ["x"], env=None, timeout=1)  # type: ignore[arg-type]
    assert (proc.returncode, events.infra, events.voided_stdout) == (0, [], [])


class TestWatch:
    """Helpers are `codex --codex-run-as-fs-helper`; codex itself is pid 10."""

    def _watch(
        self, monkeypatch: pytest.MonkeyPatch, *, eof: bool = True
    ) -> tuple[codex_stall.CodexStallWatch, list[float], dict[int, Proc]]:
        now = [0.0]
        procs: dict[int, Proc] = {
            1: Proc(1, 0, "S", "0:01.00", "launchd"),
            10: Proc(10, 1, "S", "0:02.00", f"codex exec explain {FLAG}"),
            11: Proc(11, 10, "S", "0:00.02", f"/x/codex {FLAG}"),
            99: Proc(99, 1, "S", "0:00.02", f"/x/codex {FLAG}"),
        }
        monkeypatch.setattr(codex_stall, "list_processes", lambda: dict(procs))
        monkeypatch.setattr(codex_stall, "stdin_at_eof", lambda pid: eof and pid == 11)
        self.woken: list[tuple[int, int]] = []
        monkeypatch.setattr(codex_stall.os, "kill", lambda pid, sig: self.woken.append((pid, sig)))
        return codex_stall.CodexStallWatch(clock=lambda: now[0]), now, procs

    def test_flags_a_helper_with_closed_stdin_and_no_cpu(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        watch, now, _procs = self._watch(monkeypatch)
        assert watch.check(10) is None
        now[0] = codex_stall.WAKE_SEC - 1
        assert watch.check(10) is None
        assert self.woken == []
        now[0] = codex_stall.WAKE_SEC
        assert watch.check(10) is None
        assert self.woken == [(11, signal.SIGCONT)], "only the stuck one"
        now[0] = codex_stall.STALL_SEC
        evidence = watch.check(10)
        assert evidence is not None
        assert evidence.blocked_sec == codex_stall.STALL_SEC

    def test_keeps_waking_a_helper_that_is_suspended_again(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Real helpers use a little CPU after the first SIGCONT, then are suspended once more."""
        watch, now, procs = self._watch(monkeypatch)
        watch.check(10)
        now[0] = codex_stall.WAKE_SEC
        watch.check(10)
        procs[11] = procs[11]._replace(cpu="0:00.03")
        now[0] += codex_stall.POLL_SEC
        assert watch.check(10) is None
        assert self.woken == [(11, signal.SIGCONT)] * 2
        assert watch.woken[11].blocked_sec == now[0], "all the lost time is counted"
        now[0] = codex_stall.STALL_SEC
        assert watch.check(10) is not None

    def test_woken_helper_that_works_is_left_alone(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A long write after the wake is progress: not a stall, and not lost time."""
        watch, now, procs = self._watch(monkeypatch)
        watch.check(10)
        now[0] = codex_stall.WAKE_SEC
        watch.check(10)
        for cpu in ("0:03.00", "0:06.00", "0:15.00", "1:02.00"):
            now[0] += 10
            procs[11] = procs[11]._replace(cpu=cpu)
            assert watch.check(10) is None
        assert self.woken == [(11, signal.SIGCONT)]
        assert watch.woken[11].blocked_sec == codex_stall.WAKE_SEC

    def test_reused_pid_starts_a_new_clock(self, monkeypatch: pytest.MonkeyPatch) -> None:
        watch, now, procs = self._watch(monkeypatch)
        watch.check(10)
        now[0] = codex_stall.WAKE_SEC
        watch.check(10)
        procs[11] = procs[11]._replace(cpu="0:00.01")
        now[0] = codex_stall.STALL_SEC
        assert watch.check(10) is None

    @pytest.mark.parametrize(
        ("text", "seconds"),
        [("0:00.02", 0.02), ("1:02.50", 62.5), ("0:00,02", 0.02), ("01:00:02", 3602)],
    )
    def test_cpu_time_is_read_in_any_locale(self, text: str, seconds: float) -> None:
        assert codex_stall.cpu_seconds(text) == pytest.approx(seconds)

    def test_idle_pooled_helper_is_healthy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """codex 0.177+ keeps read helpers alive with stdin open, waiting for work."""
        watch, now, _procs = self._watch(monkeypatch, eof=False)
        watch.check(10)
        now[0] = 10 * codex_stall.STALL_SEC
        assert watch.check(10) is None
        assert self.woken == []

    def test_working_helper_is_healthy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        watch, now, procs = self._watch(monkeypatch)
        watch.check(10)
        now[0] = codex_stall.STALL_SEC + 1
        procs[11] = Proc(11, 10, "S", "0:07.00", f"/x/codex {FLAG}")
        assert watch.check(10) is None

    def test_threshold_is_well_under_the_task_timeout(self) -> None:
        from afinar.suite import DEFAULT_TASK_TIMEOUT_SEC

        assert codex_stall.STALL_SEC * 3 <= DEFAULT_TASK_TIMEOUT_SEC


@pytest.mark.skipif(sys.platform != "darwin", reason="reads macOS lsof pipe peers")
def test_stdin_at_eof_tells_closed_from_open_pipes() -> None:
    procs = [subprocess.Popen(["/bin/sleep", "30"], stdin=subprocess.PIPE) for _ in range(2)]
    try:
        closed, held = procs
        assert closed.stdin is not None
        closed.stdin.close()
        assert codex_stall.stdin_at_eof(closed.pid) is True
        assert codex_stall.stdin_at_eof(held.pid) is False
    finally:
        for proc in procs:
            proc.kill()
            proc.wait()


def test_descendants_cross_generations_and_skip_strangers() -> None:
    procs = {
        pid: Proc(pid, ppid, "S", "0:00.00", "x")
        for pid, ppid in ((1, 0), (10, 1), (11, 10), (12, 11))
    }
    procs[50] = Proc(50, 1, "S", "0:00.00", "x")
    assert {p.pid for p in proc_tree.descendants(10, procs)} == {11, 12}


def test_kill_tree_reports_survivors_when_ps_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proc_tree, "list_processes", dict)
    proc = subprocess.Popen(["sleep", "30"])
    assert proc_tree.kill_tree(proc) is False
    assert proc.wait(timeout=5) != 0


def test_kill_tree_cannot_vouch_for_children_of_a_dead_root() -> None:
    """They now belong to launchd or init, so nothing ties them to this run."""
    spawn = "import subprocess; print(subprocess.Popen(['sleep', '30'], stdout=-3).pid)"
    proc = subprocess.Popen([sys.executable, "-c", spawn], stdout=subprocess.PIPE, text=True)
    assert proc.stdout is not None
    child = int(proc.stdout.read())
    proc.wait(timeout=10)
    try:
        assert _alive(child)
        assert proc_tree.kill_tree(proc) is False
    finally:
        os.kill(child, signal.SIGKILL)
        proc.stdout.close()


def test_list_processes_rejects_a_failed_ps(monkeypatch: pytest.MonkeyPatch) -> None:
    partial = subprocess.CompletedProcess([], 1, "  1 0 S 0:00.01 launchd\n", "")
    monkeypatch.setattr(proc_tree.subprocess, "run", lambda *_a, **_k: partial)
    assert proc_tree.list_processes() == {}


def test_list_processes_keeps_long_command_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "40")
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "x" * 300, FLAG])
    try:
        assert proc_tree.list_processes()[proc.pid].command.endswith(FLAG)
    finally:
        proc.kill()
        proc.wait()


def test_list_processes_sees_this_process() -> None:
    me = proc_tree.list_processes()[os.getpid()]
    assert me.ppid == os.getppid()


def test_report_shows_the_void_and_excludes_its_time() -> None:
    from afinar.engine.models import TaskReport
    from afinar.report.dicts import _task_to_dict
    from afinar.report.lines import _infra_event_lines

    void = {
        "kind": "codex_fs_helper_suspended",
        "action": "voided",
        "attempt": 1,
        "lost_sec": 61.5,
        "blocked_sec": 45.0,
        "helper_cpu": "0:00.02",
        "codex_version": "codex-cli 9.9.9",
        "platform": "Darwin 25",
    }
    task = TaskReport("t1", "p", None, True, [], None, infra_events=[void])  # type: ignore[list-item]
    assert _task_to_dict(task)["infra_events"] == [void]
    (line,) = _infra_event_lines(task)
    assert "62s, not counted" in line and "attempt 1" in line
    woken = TaskReport(
        "t1", "p", None, True, [], None, infra_events=[{**void, "action": "resumed"}]
    )  # type: ignore[list-item]
    assert "woken up" in _infra_event_lines(woken)[0]
    assert infra_lost_sec([task]) == 61.5


def test_check_json_reports_voids_when_it_cannot_run(
    state: Path, tmp_path: Path, project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from afinar.cli import app

    (state / "stalls").write_text("2", encoding="utf-8")
    monkeypatch.setattr(
        "afinar.gate.live_harness_or_error",
        lambda *_a, **_k: CodexCliHarness(_cfg(codex_api_key="codex-test")),
    )
    pack = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", pack)
    args = ["check", str(pack), "--no-judge", "--no-baseline", "--json"]
    result = CliRunner().invoke(app, [*args, "--allow-root", str(tmp_path)])
    payload = json.loads(result.stdout)
    assert result.exit_code == 2, payload
    assert [void["attempt"] for void in payload["infra_events"]] == [1, 2], payload
    assert "attempt 1" in payload["hint"] and "attempt 2" in payload["hint"]
