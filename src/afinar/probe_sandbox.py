"""Run one untrusted script on one input, with no network and no writes outside a temp folder."""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

from afinar.child_io import isolated_kwargs, kill_group

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
TIMEOUT_SEC = 20.0
_PATH = "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"
_SUFFIXES = {".py": "python3", ".sh": "bash", ".js": "node", ".rb": "ruby"}
_INTERPRETERS = ("python3", "bash", "node", "ruby", "zsh", "sh")


def unavailable_reason() -> str | None:
    """Scripts come from agents and third-party skills, so they never run unconfined."""
    if sys.platform != "darwin" or not Path(SANDBOX_EXEC).is_file():
        return "running a skill's scripts needs the macOS sandbox (sandbox-exec)"
    return None


def interpreter(name: str, body: str) -> str | None:
    """The interpreter a script asks for in its first line, else by its file suffix."""
    first = body.split("\n", 1)[0]
    if first.startswith("#!"):
        words = [Path(word).name for word in first[2:].split()]
        for word in words:
            for known in _INTERPRETERS:
                if word == known or word.startswith(f"{known}."):
                    return shutil.which(known, path=_PATH)
        return None
    known_name = _SUFFIXES.get(Path(name).suffix)
    return shutil.which(known_name, path=_PATH) if known_name else None


def _quote(path: str) -> str:
    return path.replace("\\", "\\\\").replace('"', '\\"')


def _profile(workdir: Path) -> str:
    home = _quote(os.path.realpath(Path.home()))
    parent = _quote(str(workdir.parent))
    work = _quote(str(workdir))
    return "".join(
        (
            "(version 1)(allow default)(deny network*)(deny file-write*)",
            f'(deny file-read-data (subpath "{home}"))',
            '(deny file-read-data (subpath "/Users") (subpath "/Volumes"))',
            '(deny file-read-data (subpath "/private/tmp"))',
            f'(deny file-read-data (subpath "{parent}"))',
            f'(allow file-read-data (subpath "{work}"))',
            f'(allow file-write* (literal "/dev/null") (subpath "{work}"))',
            "(deny mach-lookup)(deny appleevent-send)(deny job-creation)",
            "(deny signal)(allow signal (target same-sandbox))",
        )
    )


class Sandbox:
    """Scripts are written once into a private folder and run from there."""

    def __init__(self, workdir: Path) -> None:
        self.workdir = workdir
        self._profile = _profile(workdir)
        self._env = {"PATH": _PATH, "HOME": str(workdir), "TMPDIR": f"{workdir}/", "LANG": "C"}

    def add(self, name: str, body: str) -> Path:
        digest = hashlib.sha256(body.encode()).hexdigest()[:24]
        script = self.workdir / f"{digest}{Path(name).suffix}"
        if not script.is_file():
            script.write_text(body, encoding="utf-8")
        return script

    def run(self, program: str, script: Path, stdin: str) -> int | None:
        """Exit code, or None when the script did not finish."""
        kwargs = {**isolated_kwargs(), "stdin": subprocess.PIPE}
        proc = subprocess.Popen(  # noqa: S603 - the script is confined by the profile
            [SANDBOX_EXEC, "-p", self._profile, program, str(script)],
            cwd=self.workdir,
            env=self._env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **kwargs,
        )
        try:
            proc.communicate(stdin.encode(), timeout=TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            return None
        finally:
            kill_group(proc)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=5)
        return proc.returncode


@contextlib.contextmanager
def sandbox() -> Iterator[Sandbox]:
    with tempfile.TemporaryDirectory(prefix="afinar-probe-") as tmp:
        yield Sandbox(Path(os.path.realpath(tmp)))
