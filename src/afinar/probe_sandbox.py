"""Run one untrusted script on one input, with no network and no writes outside a temp folder."""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

from afinar.child_io import isolated_kwargs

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


def interpreter(name: str, body: str) -> list[str] | None:
    """The command a script asks for in its first line, flags included, else one by suffix."""
    first = body.split("\n", 1)[0]
    if first.startswith("#!"):
        words = first[2:].split()
        for index, word in enumerate(words):
            for known in _INTERPRETERS:
                name = Path(word).name
                if name == known or name.startswith(f"{known}."):
                    # The version it asks for or nothing: another one may read it differently.
                    program = shutil.which(name, path=_PATH)
                    return [program, *words[index + 1 :]] if program else None
        return None
    known_name = _SUFFIXES.get(Path(name).suffix)
    program = shutil.which(known_name, path=_PATH) if known_name else None
    return [program] if program else None


def _quote(path: str) -> str:
    return path.replace("\\", "\\\\").replace('"', '\\"')


def _profile(run: Path, work: Path) -> str:
    """Nothing of the user's or of other temp folders is readable; only `work` is writable."""
    home = _quote(os.path.realpath(Path.home()))
    own = _quote(str(run))
    scratch = _quote(str(work))
    return "".join(
        (
            "(version 1)(allow default)(deny network*)(deny file-write*)",
            f'(deny file-read* (subpath "{home}") (subpath "/Users") (subpath "/Volumes"))',
            '(deny file-read-data (subpath "/private/tmp") (subpath "/private/var/tmp"))',
            '(deny file-read-data (subpath "/private/var/folders") (subpath "/private/var/root"))',
            f'(allow file-read-data file-read-metadata (subpath "{own}"))',
            f'(allow file-write* (literal "/dev/null") (subpath "{scratch}"))',
            "(deny mach-lookup)(deny appleevent-send)(deny job-creation)",
            "(deny signal)(allow signal (target same-sandbox))",
        )
    )


class Sandbox:
    """Every run gets its own folder, so no script can touch what another one runs."""

    def __init__(self, base: Path) -> None:
        self.base = base

    def run(self, argv: list[str], name: str, body: str, stdin: str) -> int | None:
        """Exit code, or None when the script did not finish."""
        run = Path(tempfile.mkdtemp(dir=self.base))
        # The script sits outside `work`, so it cannot rewrite itself.
        script, work = run / "script" / Path(name).name, run / "work"
        script.parent.mkdir()
        work.mkdir()
        script.write_text(body, encoding="utf-8", errors="replace")
        kwargs = {**isolated_kwargs(), "stdin": subprocess.PIPE}
        try:
            proc = subprocess.Popen(  # noqa: S603 - the script is confined by the profile
                [SANDBOX_EXEC, "-p", _profile(run, work), *argv, str(script)],
                cwd=work,
                env={"PATH": _PATH, "HOME": str(work), "TMPDIR": f"{work}/", "LANG": "C"},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **kwargs,
            )
        except (OSError, ValueError):  # e.g. a NUL byte in a flag on its first line
            return None
        try:
            proc.communicate(stdin.encode(), timeout=TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            return None
        finally:
            # The whole group, also when the script itself has exited and left children.
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=5)
        # A signal is not an answer: reading it as "allowed" would excuse a weaker script.
        return proc.returncode if proc.returncode >= 0 else None


@contextlib.contextmanager
def sandbox() -> Iterator[Sandbox]:
    with tempfile.TemporaryDirectory(prefix="afinar-probe-") as tmp:
        yield Sandbox(Path(os.path.realpath(tmp)))
