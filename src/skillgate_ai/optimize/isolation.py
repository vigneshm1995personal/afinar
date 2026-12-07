"""MCP isolation for optimize harness runs."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any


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


@contextmanager
def optimize_eval_isolation(
    eval_root: Path,
    *,
    enabled: bool,
) -> Iterator[None]:
    if not enabled:
        yield
        return
    slot = mcp_slot_root(eval_root)
    write_empty_mcp_slot(slot)
    prev: dict[str, str | None] = {}
    updates = {
        "AFINAR_ISOLATE_MCP": "1",
        "SKILLGATE_ISOLATE_MCP": "1",
        "SKILLGATE_OPTIMIZE_MCP_CONFIG": str(slot / "mcp.json"),
        "AFINAR_OPTIMIZE_MCP_CONFIG": str(slot / "mcp.json"),
    }
    for key, val in updates.items():
        prev[key] = os.environ.get(key)
        os.environ[key] = val
    try:
        yield
    finally:
        for key, old in prev.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
