"""Watch and kill the whole process tree of a harness CLI, not only its direct child."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple, Protocol, TypeVar

from afinar.child_io import POSIX, kill_group

_PS_TIMEOUT_SEC = 10
_KILL_WAIT_SEC = 5.0
T = TypeVar("T")


class Proc(NamedTuple):
    pid: int
    ppid: int
    stat: str
    cpu: str
    command: str


@dataclass(frozen=True)
class StallEvidence:
    blocked_sec: float
    helper_cpu: str


class StallWatch(Protocol):
    """Polled while a CLI runs; returning evidence ends the run."""

    poll_sec: float

    def check(self, root_pid: int) -> StallEvidence | None: ...


class ProcessStalledError(Exception):
    """A `StallWatch` proved the run can never finish, so its process tree was killed."""

    def __init__(self, evidence: StallEvidence) -> None:
        super().__init__("process tree stalled")
        self.evidence = evidence
        self.tree_dead = False
        self.stdout: list[str] = []


def list_processes() -> dict[int, Proc]:
    """Every visible process by pid; empty when `ps` is missing or fails."""
    try:
        ps = subprocess.run(
            # -ww: without it, ps may cut commands to the terminal width and hide the last argument.
            ["ps", "-axww", "-o", "pid=,ppid=,stat=,time=,command="],  # noqa: S607 - ps resolved from PATH by design
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_PS_TIMEOUT_SEC,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if ps.returncode != 0:
        return {}
    procs: dict[int, Proc] = {}
    for line in ps.stdout.splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5 and parts[0].isdigit() and parts[1].isdigit():
            pid = int(parts[0])
            procs[pid] = Proc(pid, int(parts[1]), parts[2], parts[3], parts[4].rstrip())
    return procs


def descendants(root_pid: int, procs: Mapping[int, Proc]) -> list[Proc]:
    """Children, grandchildren and so on of `root_pid`, parents before children."""
    children: dict[int, list[Proc]] = {}
    for proc in procs.values():
        children.setdefault(proc.ppid, []).append(proc)
    found: list[Proc] = []
    queue = [root_pid]
    while queue:
        for child in children.pop(queue.pop(0), []):
            found.append(child)
            queue.append(child.pid)
    return found


def kill_tree(proc: subprocess.Popen[Any]) -> bool:
    """Kill `proc` and every descendant, in any process group. True once all are known gone."""
    if not POSIX or proc.poll() is not None:
        kill_group(proc)
        return False  # children of a dead root have a new parent and cannot be found
    # Freeze the root first. It cannot start a replacement while its children die, and it cannot
    # reap them either, so their pids are not reused before the signals land.
    with contextlib.suppress(OSError):
        os.kill(proc.pid, signal.SIGSTOP)
    gone = _kill_descendants(proc.pid)
    with contextlib.suppress(OSError):
        if not gone and os.getpgid(proc.pid) == proc.pid:
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        os.kill(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=_KILL_WAIT_SEC)
    return gone


def _kill_descendants(root_pid: int) -> bool:
    """SIGKILL until no live descendant is left. False when that could not be confirmed."""
    targets: dict[int, str] = {}
    deadline = time.monotonic() + _KILL_WAIT_SEC
    while time.monotonic() < deadline:
        procs = list_processes()  # empty means ps failed, which proves nothing
        targets.update({p.pid: p.command for p in descendants(root_pid, procs)})
        alive = [
            pid
            for pid, command in targets.items()
            if pid in procs
            and procs[pid].command == command
            and not procs[pid].stat.startswith("Z")
        ]
        if procs and not alive:
            return True
        for pid in alive:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
        time.sleep(0.05)
    return False


def wait_watched(
    proc: subprocess.Popen[Any],
    wait: Callable[[float], T],
    *,
    timeout: float,
    watch: StallWatch | None,
) -> T:
    """`wait(timeout)`, polling `watch`. Any early exit kills the tree when watched."""
    if watch is None:
        return wait(timeout)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                return wait(max(0.0, min(watch.poll_sec, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    raise
            evidence = watch.check(proc.pid)
            if evidence is not None:
                raise ProcessStalledError(evidence)
    except BaseException as exc:
        tree_dead = kill_tree(proc)
        if isinstance(exc, ProcessStalledError):
            exc.tree_dead = tree_dead
        raise


def run_watched(
    command: list[str],
    *,
    cwd: str,
    env: dict[str, str],
    timeout: float,
    watch: StallWatch,
) -> subprocess.CompletedProcess[str]:
    """`subprocess.run(capture_output=True)` with a stall watch, in the caller's group."""
    with subprocess.Popen(  # noqa: S603 - argv list without shell; the harness CLI the sandbox runs
        command,
        cwd=cwd,
        env=env,
        text=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as proc:
        try:
            stdout, stderr = wait_watched(
                proc, lambda sec: proc.communicate(timeout=sec), timeout=timeout, watch=watch
            )
        except ProcessStalledError as stall:
            try:
                stall.stdout = [proc.communicate(timeout=_KILL_WAIT_SEC)[0]]
            except subprocess.TimeoutExpired:  # something still holds the pipe open
                stall.tree_dead = False
            raise
    return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)
