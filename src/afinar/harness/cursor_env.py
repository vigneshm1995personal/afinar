"""Cursor harness child environment — match sandbox contract used by `cursor-agent -p`."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

from afinar.compat_env import child_env, env_flag
from afinar.compat_paths import WORKSPACE_STATE_DIRNAME
from afinar.config import LLMConfig
from afinar.sandbox import WORKSPACE_PREFIX, _sandbox_env, cleanup_temp_dir

logger = logging.getLogger(__name__)

CURSOR_HOME_DIRNAME = "cursor-home"
# AFINAR_CURSOR_ISOLATE_HOME; legacy alias via compat_env
CURSOR_ISOLATE_HOME_ENV = "CURSOR_ISOLATE_HOME"
CURSOR_MACOS_SEATBELT_ENV = "CURSOR_MACOS_SEATBELT"
MACOS_SANDBOX_EXEC = "/usr/bin/sandbox-exec"
SEATBELT_PROFILE_FILENAME = "seatbelt.sb"
SHORT_TMP_DIR = "/tmp"  # noqa: S108 - parent for TemporaryDirectory (0700, random name)

_SAFE_PASSTHROUGH_EXACT = frozenset(
    {
        "DBUS_SESSION_BUS_ADDRESS",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_STATE_HOME",
        "XDG_RUNTIME_DIR",
    }
)

_SENSITIVE_NAME_RE = re.compile(
    r"(?:TOKEN|SECRET|COOKIE|PASSWORD|PASSWD|CREDENTIAL|AUTH|\bKEY\b)",
    re.IGNORECASE,
)


def _host_platform() -> str:
    return sys.platform


def cursor_home_isolation_enabled() -> bool:
    """Throwaway HOME for API-key cursor-agent runs.

    Off by default on macOS: cursor-agent -p hangs with 0 bytes of output when HOME
    points at an empty folder, even with CURSOR_API_KEY / CURSOR_CONFIG_DIR /
    CURSOR_DATA_DIR set. On elsewhere. AFINAR_CURSOR_ISOLATE_HOME=1|0 overrides.
    """
    return env_flag(CURSOR_ISOLATE_HOME_ENV, _host_platform() != "darwin")


def _cursor_passthrough_key(name: str) -> bool:
    if name in _SAFE_PASSTHROUGH_EXACT:
        return True
    if name.startswith("XDG_"):
        return _SENSITIVE_NAME_RE.search(name) is None
    return False


def cursor_isolated_home_env(workspace: Path, cfg: LLMConfig) -> dict[str, str]:
    """API-key cursor-agent env: in-memory credentials, host config, optional throwaway HOME."""
    if not (cfg.cursor_api_key or "").strip():
        return {}
    host_home = (os.environ.get("HOME") or "").strip() or str(Path.home())
    xdg = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
    config_dir = f"{xdg}/cursor" if xdg else f"{host_home}/.cursor"
    env = {
        "AGENT_CLI_CREDENTIAL_STORE": "memory",
        "CURSOR_CONFIG_DIR": config_dir,
        "CURSOR_DATA_DIR": f"{host_home}/.cursor",
    }
    if cursor_home_isolation_enabled():
        fake_home = workspace / WORKSPACE_STATE_DIRNAME / CURSOR_HOME_DIRNAME
        fake_home.mkdir(parents=True, exist_ok=True)
        env["HOME"] = str(fake_home)
        env["USERPROFILE"] = str(fake_home)
    return env


def _cursor_harness_extra(cfg: LLMConfig) -> dict[str, str]:
    """Non-secret host paths Cursor CLI needs inside the sandbox allowlist filter."""
    extra: dict[str, str] = {}
    for key, value in os.environ.items():
        if not (value or "").strip():
            continue
        if _SENSITIVE_NAME_RE.search(key) and key != "CURSOR_API_KEY":
            continue
        if _cursor_passthrough_key(key):
            extra[key] = value
    api_key = (cfg.cursor_api_key or "").strip()
    if api_key:
        extra["CURSOR_API_KEY"] = api_key
    return extra


def cursor_runner_child_env(cfg: LLMConfig, *, task: str | None = None) -> dict[str, str]:
    """Full env dict for `cursor-agent status` probes that must match harness runs."""
    base = _cursor_harness_extra(cfg)
    if task is not None:
        base.update(child_env("TASK", task))
    return _sandbox_env(base)


def cursor_macos_seatbelt_enabled() -> bool:
    """Wrap local macOS cursor-agent runs in Seatbelt so built-in file reads stay in workspace."""
    if _host_platform() != "darwin":
        return False
    if not Path(MACOS_SANDBOX_EXEC).is_file():
        return False
    return env_flag(CURSOR_MACOS_SEATBELT_ENV, True)


def _sbpl_quote(path: str) -> str:
    return path.replace("\\", "\\\\").replace('"', '\\"')


@contextlib.contextmanager
def cursor_private_data_dir() -> Iterator[Path]:
    """Yield a private ``CURSOR_DATA_DIR`` for one run, and remove it afterwards.

    Cursor names its per-workspace folders with its own, changing rules (slug, hash, length
    fallbacks). Choosing the folder they all live in means the sandbox never has to predict
    those names. It sits directly in the system temp folder to keep the path short: Cursor
    puts a Unix socket inside, and macOS caps socket paths at 103 chars. The workspace prefix
    makes the workspace guard void any other run that touches it.
    """
    tmp = tempfile.TemporaryDirectory(prefix=f"{WORKSPACE_PREFIX}cursor-", dir=SHORT_TMP_DIR)
    try:
        # Cursor recognizes its own files by a `.cursor/projects` path segment.
        data_dir = Path(os.path.realpath(tmp.name)) / ".cursor"
        data_dir.mkdir()
        yield data_dir
    finally:
        try:
            cleanup_temp_dir(tmp)
        except OSError:
            logger.warning("Couldn't remove the agent's temporary data folder.")


def build_cursor_seatbelt_profile(
    workspace: Path,
    binary: str,
    *,
    data_dir: Path | None = None,
    home_dir: Path | None = None,
) -> str:
    """Seatbelt SBPL profile confining cursor-agent (including built-in file tools) to workspace.

    Denies all file writes by default and denies file reads under ``$HOME``, ``/private/tmp``,
    and the workspace's parent temp folder (blocking sibling/stale temp workspaces,
    ``~/Library``, ``~/.cursor/mcp.json``, ``cli-config.json``, ``mcp-auth.json``, and every
    ``~/.cursor/projects/*`` folder). Allows only:
    - ``workspace`` (read/write);
    - standard stdio/pty devices (``/dev/null``, ``/dev/tty``, ``/dev/ptmx``, ``/dev/ttys*``);
    - Apple ``xcrun`` cache files (``/private/var/folders/.../T/xcrun_db*``) so ``git`` and
      Xcode CLI shims work cleanly;
    - the ``cursor-agent`` binary directory (read-only);
    - ``data_dir``, this run's private ``CURSOR_DATA_DIR`` (read/write, holds Cursor's trust
      marker, transcripts, and IPC socket under whatever names Cursor picks);
    - ``~/.cursor/ai-tracking`` (read/write, required by Cursor's ``editToolCall``, which hangs
      indefinitely on macOS when its SQLite tracking DB cannot be opened/written).

    Note: ``(allow default)`` keeps networking and Mach IPC working, so launcher/IPC tools
    such as ``osascript``, ``open``, or ``launchctl`` are not blocked by Seatbelt itself;
    ``workspace_guard`` remains the check on tool/shell transcripts.
    """
    ws_real = os.path.realpath(str(workspace))
    ws_parent = os.path.dirname(ws_real)
    raw_home = str(home_dir or Path.home())
    home = os.path.realpath(raw_home)
    bin_real = os.path.realpath(binary)
    bin_real_dir = os.path.dirname(bin_real)

    lines = [
        "(version 1)",
        "(allow default)",
        "(deny file-write*)",
        f'(deny file-read-data (subpath "{_sbpl_quote(home)}"))',
        '(deny file-read-data (subpath "/private/tmp"))',
    ]
    if ws_parent and ws_parent not in ("/", "/private/tmp", home):
        lines.append(f'(deny file-read-data (subpath "{_sbpl_quote(ws_parent)}"))')

    lines.extend(
        [
            '(allow file-write* (literal "/dev/null") (literal "/dev/tty") '
            '(literal "/dev/ptmx") (regex #"^/dev/ttys[0-9]+$"))',
            '(allow file-read-data (regex #"^/private/var/folders/[^/]+/[^/]+/T/xcrun_db[^/]*$"))',
            '(allow file-write* (regex #"^/private/var/folders/[^/]+/[^/]+/T/xcrun_db[^/]*$"))',
            f'(allow file-read-data (subpath "{_sbpl_quote(bin_real_dir)}"))',
            f'(allow file-read-data (literal "{_sbpl_quote(binary)}"))',
        ]
    )
    if data_dir is not None:
        qdata = _sbpl_quote(os.path.realpath(str(data_dir)))
        lines.append(f'(allow file-read-data (subpath "{qdata}"))')
        lines.append(f'(allow file-write* (subpath "{qdata}"))')
    # Resolve ~/.cursor only: the agent can write ai-tracking, so a link there is untrusted.
    ai_tracking = _sbpl_quote(os.path.realpath(f"{raw_home}/.cursor") + "/ai-tracking")
    lines.extend(
        [
            f'(allow file-read-data (subpath "{ai_tracking}"))',
            f'(allow file-write* (subpath "{ai_tracking}"))',
            f'(allow file-read-data (subpath "{_sbpl_quote(ws_real)}"))',
            f'(allow file-write* (subpath "{_sbpl_quote(ws_real)}"))',
        ]
    )
    return "\n".join(lines) + "\n"


def prepare_cursor_macos_seatbelt(
    workspace: Path,
    binary: str,
    data_dir: Path,
) -> tuple[list[str], dict[str, str]]:
    """Write the Seatbelt profile under the workspace state dir and return (prefix, env)."""
    state_dir = workspace / WORKSPACE_STATE_DIRNAME
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = state_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    # Cursor creates ~/.cursor/ai-tracking itself but is not allowed to create ~/.cursor.
    try:
        (Path.home() / ".cursor").mkdir(exist_ok=True)
    except PermissionError:
        raise  # Cursor would hang without it: report cannot-run now.
    except OSError as exc:
        logger.debug("Couldn't create the Cursor home folder (errno %s).", exc.errno)
    cfg_dir = state_dir / "cursor-config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    profile_path = state_dir / SEATBELT_PROFILE_FILENAME
    profile_path.write_text(
        build_cursor_seatbelt_profile(workspace, binary, data_dir=data_dir),
        encoding="utf-8",
    )
    tmp_str = str(tmp_dir)
    extra_env = {
        "CURSOR_CONFIG_DIR": str(cfg_dir),
        "CURSOR_DATA_DIR": os.path.realpath(str(data_dir)),
        "TMPDIR": tmp_str,
        "TMP": tmp_str,
        "TEMP": tmp_str,
        "NODE_COMPILE_CACHE": str(tmp_dir / "compile-cache"),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    return [MACOS_SANDBOX_EXEC, "-f", str(profile_path)], extra_env
