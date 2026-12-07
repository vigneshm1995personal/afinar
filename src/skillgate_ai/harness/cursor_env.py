"""Cursor harness child environment — match sandbox contract used by `cursor-agent -p`."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from skillgate_ai.config import LLMConfig
from skillgate_ai.sandbox import _sandbox_env

ISOLATE_MCP_ENV = "AFINAR_ISOLATE_MCP"
EMPTY_MCP_JSON = '{"mcpServers": {}}\n'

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


def _cursor_passthrough_key(name: str) -> bool:
    if name in _SAFE_PASSTHROUGH_EXACT:
        return True
    if name.startswith("XDG_"):
        return _SENSITIVE_NAME_RE.search(name) is None
    return False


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


def mcp_isolation_enabled() -> bool:
    from skillgate_ai.optimize.isolation import _tri_state_env

    return _tri_state_env("AFINAR_ISOLATE_MCP", "SKILLGATE_ISOLATE_MCP") is True


def cursor_isolated_home(workspace: Path) -> Path:
    home = workspace / ".skillgate" / "cursor-home"
    dot_cursor = home / ".cursor"
    dot_cursor.mkdir(parents=True, exist_ok=True)
    (dot_cursor / "mcp.json").write_text(EMPTY_MCP_JSON, encoding="utf-8")
    for rel in (".config", ".local/share", ".local/state", ".cache"):
        (home / rel).mkdir(parents=True, exist_ok=True)
    return home


def cursor_isolated_env_prefix(workspace: Path) -> list[str]:
    if not mcp_isolation_enabled() or os.name == "nt":
        return []
    home = cursor_isolated_home(workspace)
    env_bin = shutil.which("env") or "/usr/bin/env"
    return [
        env_bin,
        f"HOME={home}",
        f"USERPROFILE={home}",
        f"XDG_CONFIG_HOME={home / '.config'}",
        f"XDG_DATA_HOME={home / '.local' / 'share'}",
        f"XDG_STATE_HOME={home / '.local' / 'state'}",
        f"XDG_CACHE_HOME={home / '.cache'}",
    ]


def optimize_mcp_passthrough() -> dict[str, str]:
    """MCP isolation vars set by optimize ``mcp_isolation_scope`` (not sandbox allowlist)."""
    keys = (
        "AFINAR_ISOLATE_MCP",
        "AFINAR_OPTIMIZE_MCP_CONFIG",
        "SKILLGATE_ISOLATE_MCP",
        "SKILLGATE_OPTIMIZE_MCP_CONFIG",
    )
    out: dict[str, str] = {}
    for key in keys:
        val = os.environ.get(key, "").strip()
        if val:
            out[key] = val
    return out


def cursor_runner_child_env(cfg: LLMConfig, *, task: str | None = None) -> dict[str, str]:
    """Full env dict for `cursor-agent status` probes that must match harness runs."""
    base = _cursor_harness_extra(cfg)
    base.update(optimize_mcp_passthrough())
    if task is not None:
        base["SKILLGATE_TASK"] = task
    return _sandbox_env(base)
