"""MCP isolation for optimize harness runs (harness env only; not sandbox allowlist)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from skillgate_ai.errors import SkillGateError


def _tri_state_env(*keys: str) -> bool | None:
    for key in keys:
        raw = os.environ.get(key, "").strip().lower()
        if raw in {"1", "true", "yes", "on"}:
            return True
        if raw in {"0", "false", "no", "off"}:
            return False
    return None


def resolve_isolate_mcp(
    *,
    cli: Mapping[str, Any] | None = None,
    defaults: Mapping[str, Any] | None = None,
) -> bool:
    """AFINAR_ISOLATE_MCP wins over SKILLGATE_ISOLATE_MCP; default enabled."""
    for layer in (cli or {}, defaults or {}):
        if "isolate_mcp" in layer and layer.get("isolate_mcp") is not None:
            return bool(layer.get("isolate_mcp"))
    env = _tri_state_env("AFINAR_ISOLATE_MCP", "SKILLGATE_ISOLATE_MCP")
    if env is not None:
        return env
    return True


def mcp_slot_root(eval_root: Path) -> Path:
    return eval_root / ".skillgate" / "optimize-mcp"


def write_empty_mcp_slot(slot: Path) -> Path:
    slot.mkdir(parents=True, exist_ok=True)
    cfg = slot / "mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {}}, indent=2), encoding="utf-8")
    return cfg


def check_mcp_isolation_ready(slot: Path, *, enabled: bool) -> None:
    if not enabled:
        return
    cfg = slot / "mcp.json"
    if not cfg.is_file():
        raise SkillGateError(
            "MCP isolation is enabled but the eval MCP slot is missing.",
            hint="Run optimize preflight or disable isolation with --no-isolate-mcp.",
            exit_code=2,
        )


@contextmanager
def mcp_isolation_scope(slot: Path, *, enabled: bool) -> Iterator[dict[str, str]]:
    """Set AFINAR_ISOLATE_MCP and MCP config paths for harness children."""
    if not enabled:
        yield {}
        return
    write_empty_mcp_slot(slot)
    config_path = str(slot / "mcp.json")
    overlay = {
        "AFINAR_ISOLATE_MCP": "1",
        "AFINAR_OPTIMIZE_MCP_CONFIG": config_path,
        "SKILLGATE_ISOLATE_MCP": "1",
        "SKILLGATE_OPTIMIZE_MCP_CONFIG": config_path,
    }
    prev: dict[str, str | None] = {}
    for key, val in overlay.items():
        prev[key] = os.environ.get(key)
        os.environ[key] = val
    try:
        yield dict(overlay)
    finally:
        for key, old in prev.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


@contextmanager
def optimize_eval_isolation(
    eval_root: Path,
    *,
    enabled: bool,
) -> Iterator[None]:
    slot = mcp_slot_root(eval_root)
    with mcp_isolation_scope(slot, enabled=enabled):
        yield
