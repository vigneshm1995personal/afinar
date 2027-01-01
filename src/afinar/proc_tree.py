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
T = TypeVar("T")


class Proc(NamedTuple):
    pid: int
    ppid: int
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
    """A `StallWatch` proved the run can never finish. Its process tree is already dead."""

    def __init__(self, evidence: StallEvidence) -> None:
        super().__init__("process tree stalled")
        self.evidence = evidence


def list_processes() -> dict[int, Proc]:
    """Every visible process by pid; empty when `ps` is missing or fails."""
    try:
        out = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,time=,command="],  # noqa: S607 - ps resolved from PATH by design
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_PS_TIMEOUT_SEC,
            check=False,
            stdin=subprocess.DEVNULL,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    procs: dict[int, Proc] = {}
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[0].isdigit() and parts[1].isdigit():
            pid = int(parts[0])
            procs[pid] = Proc(pid, int(parts[1]), parts[2], parts[3].rstrip())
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


def kill_tree(proc: subprocess.Popen[Any]) -> None:
    """Kill `proc` and every descendant, including ones outside its process group."""
    if POSIX and proc.poll() is None:
        # Freeze the root first, so it cannot start a replacement while its children die.
        with contextlib.suppress(OSError):
            os.kill(proc.pid, signal.SIGSTOP)
        for child in descendants(proc.pid, list_processes()):
            with contextlib.suppress(OSError):
                os.kill(child.pid, signal.SIGKILL)
        with contextlib.suppress(OSError):
            os.kill(proc.pid, signal.SIGKILL)
        return
    kill_group(proc)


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
    except BaseException:
        kill_tree(proc)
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
        stdout, stderr = wait_watched(
            proc, lambda sec: proc.communicate(timeout=sec), timeout=timeout, watch=watch
        )
    return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)
