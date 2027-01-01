"""Recover from codex runs whose sandboxed file helper was suspended while starting.

Codex writes files through a one-shot child, `codex --codex-run-as-fs-helper`, sends the
request, closes its stdin and waits with no timeout (openai/codex#53537, open as of 0.180.0).
On macOS that child is sometimes suspended by the system right after a sandbox denial in its
start-up code and never resumed (Mach suspend count 1, `ps` state S), so codex waits until the
task timeout. SIGCONT resumes it, but start-up makes two denied lookups and each can suspend it,
so it may take more than one. Then the run carries on unchanged. If that does not help, the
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
import tarfile
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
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
from afinar.sandbox import LocalSandbox, Sandbox

logger = logging.getLogger(__name__)

FS_HELPER_FLAG = "--codex-run-as-fs-helper"
# Healthy one-shot helpers take about 0.2s, and 12s at worst on a loaded machine.
WAKE_SEC = 15.0
STALL_SEC = 45.0
POLL_SEC = 5.0
ATTEMPTS = 2
# A woken helper uses about 0.01s before it is suspended again. More than this is real work.
_RELAPSE_CPU_SEC = 0.1
_LSOF = "/usr/sbin/lsof"


def detection_supported() -> bool:
    """macOS only: that is where helpers freeze, and its lsof shows pipe peers."""
    return sys.platform == "darwin" and Path(_LSOF).is_file()


def cpu_seconds(text: str) -> float:
    """Read `ps -o time`: [hours:]minutes:seconds, with the locale's decimal sign."""
    total = 0.0
    for part in text.replace(",", ".").split(":"):
        total = total * 60 + float(part)
    return total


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
    """Wakes a helper that got its whole request but used no CPU.

    It is reported as stalled if it still makes no progress after that.

    Age alone proves nothing: codex keeps idle read helpers for the whole run, but it holds
    their stdin open.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.poll_sec = POLL_SEC
        self.woken: dict[int, StallEvidence] = {}
        self._clock = clock
        self._idle_since: dict[int, tuple[float, float]] = {}

    def check(self, root_pid: int) -> StallEvidence | None:
        now = self._clock()
        previous, self._idle_since = self._idle_since, {}
        for helper in descendants(root_pid, list_processes()):
            if not helper.command.endswith(FS_HELPER_FLAG):
                continue
            used = cpu_seconds(helper.cpu)
            cpu, since = previous.get(helper.pid, (used, now))
            relapse = _RELAPSE_CPU_SEC if helper.pid in self.woken else 0.0
            if not 0 <= used - cpu <= relapse:  # it works, or the pid is a new helper's
                cpu, since = used, now
            self._idle_since[helper.pid] = (cpu, since)
            idle = now - since
            if idle < WAKE_SEC or not stdin_at_eof(helper.pid):
                continue
            evidence = StallEvidence(blocked_sec=idle, helper_cpu=helper.cpu)
            if idle >= STALL_SEC:
                return evidence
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


class WorkspaceSnapshot:
    """The workspace as it was before codex ran, in an unlinked file no agent can see."""

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace
        # Held open so that a replacement folder cannot be given the same inode number.
        self._root_fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
        # Tar rounds mtimes, which changed-file detection compares in nanoseconds, and its
        # extraction filter drops group and other write bits.
        self._stats = {path: path.lstat() for path in sorted(workspace.rglob("*"))}
        self._file = tempfile.TemporaryFile()  # noqa: SIM115 - closed by __exit__
        with tarfile.open(fileobj=self._file, mode="w") as tar:
            tar.add(workspace, arcname=".")

    def __enter__(self) -> WorkspaceSnapshot:
        return self

    def __exit__(self, *_exc: object) -> None:
        os.close(self._root_fd)
        self._file.close()

    def restore(self) -> bool:
        """False, touching nothing, when the agent replaced the workspace folder itself."""
        try:
            if not os.path.samestat(os.fstat(self._root_fd), self._workspace.lstat()):
                return False
        except FileNotFoundError:
            return False
        for entry in self._workspace.iterdir():
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        self._file.seek(0)
        with tarfile.open(fileobj=self._file, mode="r") as tar:
            # "data" would refuse links that point out of the workspace, which packs may have.
            tar.extractall(self._workspace, filter="tar")
        for path, stat in reversed(self._stats.items()):
            if not path.is_symlink():
                path.chmod(stat.st_mode & 0o7777)
            os.utime(path, ns=(stat.st_mtime_ns, stat.st_mtime_ns), follow_symlinks=False)
        return True


@dataclass
class RunFaults:
    infra: list[InfraEvent] = field(default_factory=list)
    voided_stdout: list[str] = field(default_factory=list)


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
) -> tuple[subprocess.CompletedProcess[str], RunFaults]:
    """Run codex, waking a suspended file helper; void and retry once if it stays frozen."""
    faults = RunFaults()
    if not (detection_supported() and isinstance(sandbox, LocalSandbox)):
        return _sandbox_run(sandbox, command, env=env, timeout=timeout), faults
    with WorkspaceSnapshot(sandbox.workspace) as snapshot:
        for attempt in range(1, ATTEMPTS + 1):
            started = time.monotonic()
            watch = CodexStallWatch()
            sandbox.stall_watch = watch
            try:
                proc = _sandbox_run(sandbox, command, env=env, timeout=timeout)
            except ProcessStalledError as stall:
                faults.infra.append(
                    _event(
                        "voided",
                        stall.evidence,
                        attempt=attempt,
                        lost_sec=time.monotonic() - started,
                        version=_codex_version(command[0]),
                    )
                )
                faults.voided_stdout.append("".join(stall.stdout))
                logger.warning("codex file helper stayed frozen; attempt %d voided", attempt)
                # A survivor could still write into the workspace of a retry.
                if stall.tree_dead and snapshot.restore():
                    continue
                break
            finally:
                sandbox.stall_watch = None
            if watch.woken:
                version = _codex_version(command[0])
                faults.infra.extend(
                    _event(
                        "resumed",
                        seen,
                        attempt=attempt,
                        lost_sec=seen.blocked_sec,
                        version=version,
                    )
                    for seen in watch.woken.values()
                )
            return proc, faults
    raise HarnessStallError(faults.infra)
