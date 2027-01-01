"""Sandboxes: local tempdir (default) and optional Docker."""

from __future__ import annotations

import atexit
import contextlib
import errno
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Protocol, cast

from afinar.child_io import isolated_kwargs, kill_group
from afinar.compat_env import env_str
from afinar.compat_paths import WORKSPACE_STATE_DIRNAME, cache_dir_under
from afinar.errors import SandboxError, agent_timeout_error
from afinar.ingest import Skill
from afinar.live import CheckAborted, OutputSink
from afinar.pack import copy_skill_pack
from afinar.proc_tree import ProcessStalledError, StallWatch, run_watched, wait_watched
from afinar.suite import DEFAULT_TASK_TIMEOUT_SEC

_PIPE_JOIN_SEC = 5.0
_CLEANUP_RETRY_ERRNOS = frozenset({errno.ENOTEMPTY, errno.EBUSY})
_CLEANUP_RETRIES = 4
_CLEANUP_BACKOFF_SEC = 0.05
_LIVE_LOCK = threading.Lock()
_LIVE: set[subprocess.Popen[str]] = set()
logger = logging.getLogger(__name__)


def _kill_live_groups() -> None:
    with _LIVE_LOCK:
        procs = list(_LIVE)
    for proc in procs:
        kill_group(proc)


WORKSPACE_PREFIX = "skillgate-"
TMPDIR_ENV = "SKILLGATE_TMPDIR"
_CHILD_TMP_VARS = ("TMPDIR", "TMP", "TEMP")


def _is_within(path: str, root: str) -> bool:
    """normcase(realpath) equality or commonpath containment; False on ValueError/OSError."""
    try:
        path_c = os.path.normcase(os.path.realpath(path))
        root_c = os.path.normcase(os.path.realpath(root))
        if path_c == root_c:
            return True
        return os.path.commonpath([path_c, root_c]) == root_c
    except (ValueError, OSError):
        return False


def _user_cache_base() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches"
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        if local:
            return Path(local)
        return Path.home() / "AppData" / "Local"
    return Path.home() / ".cache"


def _user_cache_tmp() -> Path:
    """User cache dir for skillgate temp workspaces."""
    return cache_dir_under(_user_cache_base()) / "tmp"


def safe_workspace_parent(protected_roots: Sequence[Path]) -> Path:
    protected = [os.path.realpath(str(r)) for r in protected_roots]
    override = env_str("TMPDIR")
    if override:
        parent = os.path.realpath(str(Path(override).expanduser()))
        Path(parent).mkdir(parents=True, exist_ok=True)
        for root in protected:
            if _is_within(parent, root):
                raise SandboxError(
                    "AFINAR_TMPDIR is inside your project or a skill pack.",
                    hint="Point AFINAR_TMPDIR at a folder outside them.",
                    exit_code=2,
                )
        return Path(parent)
    candidates: list[Path] = [Path(tempfile.gettempdir())]
    if os.name == "posix":
        # S108: posix fallback temp parent when gettempdir() is inside a pack
        candidates.append(Path("/tmp"))  # noqa: S108
    candidates.append(_user_cache_tmp())
    for candidate in candidates:
        path = candidate
        if candidate == candidates[-1]:
            try:
                path.mkdir(parents=True, exist_ok=True, mode=0o700)
            except OSError:
                continue
        try:
            real = os.path.realpath(str(path))
        except OSError:
            continue
        if not os.path.isdir(real) or not os.access(real, os.W_OK):
            continue
        blocked = any(_is_within(real, root) for root in protected)
        if blocked:
            continue
        return Path(real)
    raise SandboxError(
        "Couldn't find a temp folder outside your project and skill packs.",
        hint="Set AFINAR_TMPDIR to a folder outside them.",
        exit_code=2,
    )


def _confine_child_tmp(
    env: dict[str, str], protected: Sequence[Path], scratch: Path | None
) -> dict[str, str]:
    if scratch is None:
        return dict(env)
    prot = [os.path.realpath(str(r)) for r in protected]
    out = dict(env)
    scratch_s = str(scratch)
    for name in _CHILD_TMP_VARS:
        val = out.get(name)
        if not val:
            continue
        try:
            real = os.path.realpath(val)
        except OSError:
            continue
        if any(_is_within(real, root) for root in prot):
            out[name] = scratch_s
    return out


atexit.register(_kill_live_groups)


class Sandbox(Protocol):
    @property
    def workspace(self) -> Path: ...

    output_sink: OutputSink | None
    stall_watch: StallWatch | None

    def run(
        self,
        command: list[str],
        *,
        env: dict[str, str] | None = None,
        timeout: int = DEFAULT_TASK_TIMEOUT_SEC,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]: ...

    def close(self) -> None: ...


@dataclass
class PreparedWorkspace:
    workspace: Path
    skill_root: Path


def prepare_workspace(
    workspace: Path,
    skills: list[Skill],
    files: list[tuple[Path, str]],
    *,
    stage_claude_native: bool = False,
) -> PreparedWorkspace:
    """Copy skills + task fixtures into an isolated workspace."""
    skill_root = workspace / WORKSPACE_STATE_DIRNAME / "skills"
    skill_root.mkdir(parents=True, exist_ok=True)
    claude_root: Path | None = None
    if stage_claude_native:
        claude_root = workspace / ".claude" / "skills"
        claude_root.mkdir(parents=True, exist_ok=True)
    catalog_lines = ["# Available skills (name + description only)", ""]
    for skill in skills:
        dest = skill_root / skill.name
        copy_skill_pack(skill.path, dest)
        if claude_root is not None:
            copy_skill_pack(skill.path, claude_root / skill.name)
        catalog_lines.append(f"## {skill.name}")
        catalog_lines.append(skill.description)
        catalog_lines.append("")
    catalog = workspace / WORKSPACE_STATE_DIRNAME / "catalog.md"
    catalog.write_text("\n".join(catalog_lines), encoding="utf-8")
    (workspace / "output").mkdir(exist_ok=True)
    for src, dest_rel in files:
        dest = workspace / dest_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    return PreparedWorkspace(workspace=workspace, skill_root=skill_root)


def cleanup_temp_dir(tmp: tempfile.TemporaryDirectory[str]) -> None:
    """Remove a run's temp folder; an agent process that is still exiting can briefly hold it.

    Raises the last OSError once retries run out, leaving the folder behind.
    """
    for attempt in range(1, _CLEANUP_RETRIES + 1):
        try:
            tmp.cleanup()
            return
        except OSError as exc:
            if exc.errno not in _CLEANUP_RETRY_ERRNOS:
                raise
            if attempt == _CLEANUP_RETRIES:
                if hasattr(tmp, "_finalizer"):
                    tmp._finalizer.detach()
                raise
            time.sleep(_CLEANUP_BACKOFF_SEC * attempt)


class LocalSandbox:
    workspace_aliases: tuple[str, ...] = ()

    def __init__(
        self,
        workspace: Path | None = None,
        *,
        protected_roots: Sequence[Path] = (),
    ) -> None:
        self._tmp: tempfile.TemporaryDirectory[str] | None
        self._scratch: Path | None = None
        self._protected = tuple(protected_roots)
        if workspace is None:
            parent = safe_workspace_parent(protected_roots)
            self._scratch = parent
            self._tmp = tempfile.TemporaryDirectory(prefix=WORKSPACE_PREFIX, dir=str(parent))
            self.workspace = Path(os.path.realpath(self._tmp.name))
        else:
            self._tmp = None
            self.workspace = workspace
            self.workspace.mkdir(parents=True, exist_ok=True)
        self.output_sink: OutputSink | None = None
        self.stall_watch: StallWatch | None = None

    def run(
        self,
        command: list[str],
        *,
        env: dict[str, str] | None = None,
        timeout: int = DEFAULT_TASK_TIMEOUT_SEC,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command = with_running_python(command)
        merged = _sandbox_env(env)
        merged = _confine_child_tmp(merged, self._protected, self._scratch)
        sink = self.output_sink
        try:
            if sink is None and self.stall_watch is not None:
                return run_watched(
                    command,
                    cwd=str(cwd or self.workspace),
                    env=merged,
                    timeout=timeout,
                    watch=self.stall_watch,
                )
            if sink is None:
                # Non-streaming: CLI `afinar check` only (no RunControl). Stay in the
                # caller's process group so terminal Ctrl-C still reaches the harness.
                # Close stdin. An inherited pipe makes Codex wait on
                # "Reading additional input from stdin..." until TimeoutExpired.
                return subprocess.run(  # noqa: S603 - argv list without shell; running the harness CLI is the sandbox's job
                    command,
                    cwd=str(cwd or self.workspace),
                    env=merged,
                    text=True,
                    capture_output=True,
                    timeout=timeout,
                    check=False,
                    stdin=subprocess.DEVNULL,
                )
            return _run_streaming(
                command,
                cwd=str(cwd or self.workspace),
                env=merged,
                timeout=timeout,
                sink=sink,
                watch=self.stall_watch,
            )
        except subprocess.TimeoutExpired:
            raise agent_timeout_error(timeout) from None

    def close(self) -> None:
        tmp = self._tmp
        if tmp is None:
            return
        self._tmp = None
        try:
            cleanup_temp_dir(tmp)
        except OSError as exc:
            if exc.errno not in _CLEANUP_RETRY_ERRNOS:
                raise
            logger.warning(
                "Sandbox tempdir cleanup failed after %d attempts (%s); leaving %s",
                _CLEANUP_RETRIES,
                exc,
                tmp.name,
            )


class DockerSandbox:
    workspace_aliases: tuple[str, ...] = ("/work",)

    def __init__(
        self,
        image: str,
        workspace: Path | None = None,
        *,
        protected_roots: Sequence[Path] = (),
    ) -> None:
        if shutil.which("docker") is None:
            raise SandboxError(
                "Docker is not installed or not on PATH.",
                hint="Install Docker, or run with `--sandbox local` (the default).",
            )
        self.image = image
        _ensure_docker_image(image)
        self._local = LocalSandbox(workspace, protected_roots=protected_roots)
        self.output_sink: OutputSink | None = None
        self.stall_watch: StallWatch | None = None  # unused: the host cannot see container pids

    @property
    def workspace(self) -> Path:
        return self._local.workspace

    def run(
        self,
        command: list[str],
        *,
        env: dict[str, str] | None = None,
        timeout: int = DEFAULT_TASK_TIMEOUT_SEC,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        work = self.workspace
        docker_cmd = [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "-v",
            f"{work}:/work",
            "-w",
            "/work",
        ]
        for key, value in (env or {}).items():
            docker_cmd.extend(["-e", f"{key}={value}"])
        docker_cmd.append(self.image)
        docker_cmd.extend(command)
        sink = self.output_sink
        try:
            if sink is None:
                return subprocess.run(  # noqa: S603 - docker argv list without shell; --network none
                    docker_cmd,
                    text=True,
                    capture_output=True,
                    timeout=timeout + 30,
                    check=False,
                    stdin=subprocess.DEVNULL,
                )
            return _run_streaming(
                docker_cmd,
                cwd=None,
                env=None,
                timeout=timeout + 30,
                sink=sink,
            )
        except subprocess.TimeoutExpired:
            raise agent_timeout_error(timeout) from None
        except FileNotFoundError as exc:
            raise SandboxError("Docker executable disappeared while running.") from exc

    def close(self) -> None:
        self._local.close()


def _run_streaming(
    command: list[str],
    *,
    cwd: str | None,
    env: dict[str, str] | None,
    timeout: int,
    sink: OutputSink,
    watch: StallWatch | None = None,
) -> subprocess.CompletedProcess[str]:
    """Popen with reader threads so the live tail fills while the CLI runs."""
    abort = sink.should_abort()
    if abort:
        raise CheckAborted(abort)
    proc = subprocess.Popen(  # noqa: S603 - argv list without shell; streaming harness run
        command,
        cwd=cwd,
        env=env,
        text=True,
        bufsize=1,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **isolated_kwargs(),
    )
    with _LIVE_LOCK:
        _LIVE.add(proc)
    sink.attach_process(proc)
    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    readers = [
        threading.Thread(
            target=_pump,
            args=(proc.stdout, "stdout", sink, stdout_chunks),
            daemon=True,
        ),
        threading.Thread(
            target=_pump,
            args=(proc.stderr, "stderr", sink, stderr_chunks),
            daemon=True,
        ),
    ]
    for reader in readers:
        reader.start()
    try:
        wait_watched(proc, proc.wait, timeout=timeout, watch=watch)
    except subprocess.TimeoutExpired:
        kill_group(proc)
        proc.wait()
        raise
    except BaseException as exc:
        kill_group(proc)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=_PIPE_JOIN_SEC)
        if isinstance(exc, ProcessStalledError):
            exc.stdout = stdout_chunks  # complete once the readers below are joined
        raise
    finally:
        with _LIVE_LOCK:
            _LIVE.discard(proc)
        for reader in readers:
            reader.join(timeout=_PIPE_JOIN_SEC)
        sink.detach_process()
    return subprocess.CompletedProcess(
        command,
        proc.returncode,
        stdout="".join(stdout_chunks),
        stderr="".join(stderr_chunks),
    )


def _pump(
    stream: IO[str] | None,
    name: str,
    sink: OutputSink,
    chunks: list[str],
) -> None:
    if stream is None:
        return
    try:
        for line in iter(stream.readline, ""):
            chunks.append(line)
            try:  # noqa: SIM105
                sink.on_line(name, line.rstrip("\n"))
            except Exception:  # noqa: BLE001, S110 - a sink bug must not kill the harness
                pass
    finally:
        stream.close()


def _ensure_docker_image(image: str) -> None:
    try:
        inspect = subprocess.run(  # noqa: S603 - fixed docker inspect argv
            ["docker", "image", "inspect", image],  # noqa: S607 - docker resolved from PATH by design
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SandboxError(
            "Couldn't reach Docker.",
            hint="Start Docker, or run with `--sandbox local` (the default).",
        ) from exc
    except OSError as exc:
        raise SandboxError(
            "Couldn't reach Docker.",
            hint="Start Docker, or run with `--sandbox local` (the default).",
        ) from exc
    if inspect.returncode == 0:
        return
    err = f"{inspect.stderr or ''} {inspect.stdout or ''}".lower()
    if "cannot connect" in err or "daemon" in err:
        raise SandboxError(
            "Couldn't reach Docker.",
            hint="Start Docker, or run with `--sandbox local` (the default).",
        )
    raise SandboxError(
        f"Docker image {image} is not installed.",
        hint="Build or pull that image, or run with `--sandbox local` (the default).",
    )


def open_sandbox(
    kind: str,
    docker_image: str,
    *,
    protected_roots: Sequence[Path] = (),
) -> Sandbox:
    if kind in {"local", "fs", "temp"}:
        return LocalSandbox(protected_roots=protected_roots)
    if kind in {"docker", "container"}:
        return cast(Sandbox, DockerSandbox(docker_image, protected_roots=protected_roots))
    raise SandboxError(
        f"Unknown sandbox {kind!r}",
        hint="Use `local` or `docker`.",
    )


_PYTHON_NAMES = frozenset({"python", "python3", "python.exe", "python3.exe"})


def running_python() -> str:
    """Interpreter Afinar AI is running in — not a bare `python3` on PATH."""
    return sys.executable


def with_running_python(command: list[str]) -> list[str]:
    """Rewrite `python` / `python3` to the running interpreter. Leave other commands."""
    if not command:
        return list(command)
    name = Path(command[0]).name.lower()
    if name in _PYTHON_NAMES:
        return [running_python(), *command[1:]]
    return list(command)


_SANDBOX_ENV_ALLOW = frozenset(
    {
        "CLAUDE_CONFIG_DIR",
        "CODEX_HOME",
        "HOME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "LANG",
        "LC_ALL",
        "LOGNAME",
        "NO_PROXY",
        "PATH",
        "PWD",
        "REQUESTS_CA_BUNDLE",
        "SHELL",
        "SSL_CERT_DIR",
        "SSL_CERT_FILE",
        "TERM",
        "TEMP",
        "TMP",
        "TMPDIR",
        "TZ",
        "USER",
        "http_proxy",
        "https_proxy",
        "no_proxy",
    }
)


def _sandbox_env_allowed(name: str) -> bool:
    if name in _SANDBOX_ENV_ALLOW:
        return True
    return name.startswith("LC_")


def _sandbox_env(extra: dict[str, str] | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if _sandbox_env_allowed(k)}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    if extra:
        env.update(extra)
    bindir = str(Path(running_python()).resolve().parent)
    path = env.get("PATH", "")
    parts = [
        item for item in path.split(os.pathsep) if item and Path(item).resolve() != Path(bindir)
    ]
    env["PATH"] = os.pathsep.join([bindir, *parts] if bindir else parts)
    return env
