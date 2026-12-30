"""Cursor harness child environment — match sandbox contract used by `cursor-agent -p`."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from afinar.compat_env import child_env, env_flag
from afinar.compat_paths import (
    LEGACY_CACHE_DIRNAME,
    NEW_CACHE_DIRNAME,
    WORKSPACE_STATE_DIRNAME,
)
from afinar.config import LLMConfig
from afinar.sandbox import _sandbox_env

CURSOR_HOME_DIRNAME = "cursor-home"
# AFINAR_CURSOR_ISOLATE_HOME; legacy alias via compat_env
CURSOR_ISOLATE_HOME_ENV = "CURSOR_ISOLATE_HOME"
CURSOR_MACOS_SEATBELT_ENV = "CURSOR_MACOS_SEATBELT"
MACOS_SANDBOX_EXEC = "/usr/bin/sandbox-exec"
SEATBELT_PROFILE_FILENAME = "seatbelt.sb"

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


def build_cursor_seatbelt_profile(
    workspace: Path,
    binary: str,
    *,
    home_dir: Path | None = None,
) -> str:
    """Seatbelt SBPL profile confining cursor-agent (including built-in file tools) to workspace.

    Denies file reads and writes under ``$HOME``, ``/private/tmp``, and the workspace's parent
    temp folder (blocking sibling/stale temp workspaces), while allowing Cursor's runtime
    binary, minimal non-skill Cursor config/cache paths (avoiding the empty-HOME hang), and
    full read/write inside ``workspace``.
    """
    ws_real = os.path.realpath(str(workspace))
    ws_parent = os.path.dirname(ws_real)
    home = os.path.realpath(str(home_dir or Path.home()))
    bin_real = os.path.realpath(binary)
    bin_real_dir = os.path.dirname(bin_real)
    new_cache_tmp = _sbpl_quote(str(Path(home) / "Library" / "Caches" / NEW_CACHE_DIRNAME / "tmp"))
    old_cache_tmp = _sbpl_quote(
        str(Path(home) / "Library" / "Caches" / LEGACY_CACHE_DIRNAME / "tmp")
    )

    lines = [
        "(version 1)",
        "(allow default)",
        f'(deny file-read-data (subpath "{_sbpl_quote(home)}"))',
        f'(deny file-write* (subpath "{_sbpl_quote(home)}"))',
        '(deny file-read-data (subpath "/private/tmp"))',
        '(deny file-write* (subpath "/private/tmp"))',
    ]
    if ws_parent and ws_parent not in ("/", "/private/tmp", home):
        lines.append(f'(deny file-read-data (subpath "{_sbpl_quote(ws_parent)}"))')
        lines.append(f'(deny file-write* (subpath "{_sbpl_quote(ws_parent)}"))')

    lines.extend(
        [
            f'(allow file-read-data (subpath "{_sbpl_quote(bin_real_dir)}"))',
            f'(allow file-read-data (literal "{_sbpl_quote(binary)}"))',
            f'(allow file-read-data (subpath "{_sbpl_quote(home)}/.cursor"))',
            f'(allow file-write* (subpath "{_sbpl_quote(home)}/.cursor"))',
            f'(allow file-read-data (subpath "{_sbpl_quote(home)}/Library"))',
            f'(allow file-write* (subpath "{_sbpl_quote(home)}/Library/Caches"))',
            "(deny file-read-data",
            f'    (subpath "{_sbpl_quote(home)}/.cursor/skills")',
            f'    (subpath "{_sbpl_quote(home)}/.cursor/skills-cursor")',
            f'    (subpath "{_sbpl_quote(home)}/.cursor/chats")',
            f'    (subpath "{_sbpl_quote(home)}/.cursor/rules")',
            f'    (subpath "{new_cache_tmp}")',
            f'    (subpath "{old_cache_tmp}"))',
            "(deny file-write*",
            f'    (subpath "{_sbpl_quote(home)}/.cursor/skills")',
            f'    (subpath "{_sbpl_quote(home)}/.cursor/skills-cursor")',
            f'    (subpath "{_sbpl_quote(home)}/.cursor/chats")',
            f'    (subpath "{_sbpl_quote(home)}/.cursor/rules"))',
            '(allow file-read-data (subpath "/private/tmp/.cursor"))',
            '(allow file-write* (subpath "/private/tmp/.cursor"))',
            f'(allow file-read-data (subpath "{_sbpl_quote(ws_real)}"))',
            f'(allow file-write* (subpath "{_sbpl_quote(ws_real)}"))',
        ]
    )
    return "\n".join(lines) + "\n"


def prepare_cursor_macos_seatbelt(
    workspace: Path,
    binary: str,
) -> tuple[list[str], dict[str, str]]:
    """Write the Seatbelt profile under the workspace state dir and return (prefix, env)."""
    state_dir = workspace / WORKSPACE_STATE_DIRNAME
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = state_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    profile_path = state_dir / SEATBELT_PROFILE_FILENAME
    profile_path.write_text(
        build_cursor_seatbelt_profile(workspace, binary),
        encoding="utf-8",
    )
    tmp_str = str(tmp_dir)
    extra_env = {
        "TMPDIR": tmp_str,
        "TMP": tmp_str,
        "TEMP": tmp_str,
        "NODE_COMPILE_CACHE": str(tmp_dir / "compile-cache"),
    }
    return [MACOS_SANDBOX_EXEC, "-f", str(profile_path)], extra_env
