"""Recover from codex runs whose sandboxed file helper was suspended while starting.

Codex writes files through a one-shot child, `codex --codex-run-as-fs-helper`, sends the
request, closes its stdin and waits with no timeout (openai/codex#53537, open as of 0.180.0).
On macOS that child is sometimes suspended by the system right after a sandbox denial in its
start-up code and never resumed (Mach suspend count 1, `ps` state S), so codex waits until the
task timeout. SIGCONT resumes it and the run carries on unchanged. If that does not help, the
attempt is voided, its process tree killed, the workspace restored, and the run retried once.
"""

from __future__ import annotations

import contextlib
import logging
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from afinar.errors import HarnessStallError, InfraEvent
from afinar.harness.commands import _sandbox_run
from afinar.proc_tree import (
    ProcessStalledError,
    StallEvidence,
    descendants,
    list_processes,
)
from afinar.sandbox import WORKSPACE_PREFIX, Sandbox

logger = logging.getLogger(__name__)

FS_HELPER_FLAG = "--codex-run-as-fs-helper"
# Healthy one-shot helpers take about 0.2s, and 12s at worst on a loaded machine.
WAKE_SEC = 15.0
STALL_SEC = 45.0
POLL_SEC = 5.0
ATTEMPTS = 2
_LSOF = "/usr/sbin/lsof"


def detection_supported() -> bool:
    """macOS only: that is where helpers freeze, and its lsof shows pipe peers."""
    return sys.platform == "darwin" and Path(_LSOF).is_file()


def stdin_at_eof(pid: int) -> bool:
    """True when `pid` reads a pipe whose write end is closed, so no request can still come."""
    try:
        out = subprocess.run(  # noqa: S603 - fixed lsof argv with an integer pid
            [_LSOF, "-nP", "-a", "-p", str(pid), "-d", "0", "-Ftn"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            stdin=subprocess.DEVNULL,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    fields = out.splitlines()
    return "tPIPE" in fields and not any(f.startswith("n->") for f in fields)


class CodexStallWatch:
    """Wakes a helper that got its whole request but used no CPU, and reports one that stays idle.

    Age alone proves nothing: codex keeps idle read helpers for the whole run, but it holds
    their stdin open.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.poll_sec = POLL_SEC
        self.woken: dict[int, StallEvidence] = {}
        self._clock = clock
        self._idle_since: dict[int, tuple[str, float]] = {}

    def check(self, root_pid: int) -> StallEvidence | None:
        now = self._clock()
        previous, self._idle_since = self._idle_since, {}
        for helper in descendants(root_pid, list_processes()):
            if not helper.command.endswith(FS_HELPER_FLAG):
                continue
            cpu, since = previous.get(helper.pid, (helper.cpu, now))
            if cpu != helper.cpu:
                since = now
            self._idle_since[helper.pid] = (helper.cpu, since)
            idle = now - since
            if idle < WAKE_SEC or not stdin_at_eof(helper.pid):
                continue
            evidence = StallEvidence(blocked_sec=idle, helper_cpu=helper.cpu)
            if idle >= STALL_SEC:
                return evidence
            if helper.pid not in self.woken:
                self.woken[helper.pid] = evidence
                with contextlib.suppress(OSError):
                    os.kill(helper.pid, signal.SIGCONT)
        return None


def _codex_version(binary: str) -> str:
    try:
        out = subprocess.run(  # noqa: S603 - resolved codex binary, fixed argument
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            stdin=subprocess.DEVNULL,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return out.strip()[:60] or "unknown"


def _restore(workspace: Path, snapshot: Path) -> None:
    for entry in workspace.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    shutil.copytree(snapshot, workspace, symlinks=True, dirs_exist_ok=True)


def _event(
    action: Literal["resumed", "voided"],
    evidence: StallEvidence,
    *,
    attempt: int,
    lost_sec: float,
    version: str,
) -> InfraEvent:
    return InfraEvent(
        kind="codex_fs_helper_suspended",
        action=action,
        attempt=attempt,
        lost_sec=round(lost_sec, 3),
        blocked_sec=round(evidence.blocked_sec, 3),
        helper_cpu=evidence.helper_cpu,
        codex_version=version,
        platform=f"{platform.system()} {platform.release()}",
    )


def run_codex(
    sandbox: Sandbox,
    command: list[str],
    *,
    env: dict[str, str] | None,
    timeout: int,
) -> tuple[subprocess.CompletedProcess[str], list[InfraEvent]]:
    """Run codex, waking a suspended file helper; void and retry once if it stays frozen."""
    if not detection_supported():
        return _sandbox_run(sandbox, command, env=env, timeout=timeout), []
    events: list[InfraEvent] = []
    workspace = sandbox.workspace
    with tempfile.TemporaryDirectory(prefix=WORKSPACE_PREFIX, dir=workspace.parent) as tmp:
        snapshot = Path(tmp) / "start"
        shutil.copytree(workspace, snapshot, symlinks=True)
        for attempt in range(1, ATTEMPTS + 1):
            if attempt > 1:
                _restore(workspace, snapshot)
            started = time.monotonic()
            watch = CodexStallWatch()
            sandbox.stall_watch = watch
            try:
                proc = _sandbox_run(sandbox, command, env=env, timeout=timeout)
            except ProcessStalledError as stall:
                lost_sec = time.monotonic() - started
                version = _codex_version(command[0])
                events.append(
                    _event(
                        "voided",
                        stall.evidence,
                        attempt=attempt,
                        lost_sec=lost_sec,
                        version=version,
                    )
                )
                logger.warning("codex file helper stayed frozen; attempt %d voided", attempt)
                continue
            finally:
                sandbox.stall_watch = None
            if watch.woken:
                version = _codex_version(command[0])
                events.extend(
                    _event(
                        "resumed",
                        seen,
                        attempt=attempt,
                        lost_sec=seen.blocked_sec,
                        version=version,
                    )
                    for seen in watch.woken.values()
                )
            return proc, events
    raise HarnessStallError(events)
