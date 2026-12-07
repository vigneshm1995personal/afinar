"""MCP isolation for optimize harness runs (harness env only; not sandbox allowlist)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from skillgate_ai.config import LLMConfig
from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.agent_model import ModelChoice
from skillgate_ai.optimize.config import OptimizeConfig
from skillgate_ai.optimize.prices import resolve_harness_name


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


def check_mcp_isolation_ready(
    cfg: OptimizeConfig,
    llm: LLMConfig,
    models: Sequence[ModelChoice],
) -> list[str]:
    """Preflight: cursor isolation needs CURSOR_API_KEY (presence only, never logged)."""
    warnings: list[str] = []
    if not cfg.isolate_mcp:
        return warnings
    harnesses: set[str] = set()
    if cfg.harness:
        harnesses.add(resolve_harness_name(cfg.harness, llm))
    for m in models:
        harnesses.add(resolve_harness_name(m.harness or cfg.harness, llm))
    picked = resolve_harness_name(cfg.harness, llm)
    harnesses.add(picked)
    needs_cursor = any(h in {"cursor", "cursor-agent"} for h in harnesses)
    if needs_cursor and os.name == "nt":
        warnings.append("MCP isolation is not supported for cursor-agent on Windows.")
    if needs_cursor and not (llm.cursor_api_key or "").strip():
        raise SkillGateError(
            "MCP isolation for cursor-agent needs CURSOR_API_KEY "
            "(CLI login state lives in your real home).",
            hint="Add it with `skillgate keys set CURSOR_API_KEY`, or pass --no-isolate-mcp.",
            exit_code=2,
        )
    return warnings


@contextmanager
def mcp_isolation_scope(slot: Path, *, enabled: bool) -> Iterator[None]:
    """Set AFINAR_ISOLATE_MCP / SKILLGATE_ISOLATE_MCP for harness children."""
    if enabled:
        write_empty_mcp_slot(slot)
    overlay = {
        "AFINAR_ISOLATE_MCP": "1" if enabled else "0",
        "SKILLGATE_ISOLATE_MCP": "1" if enabled else "0",
    }
    prev: dict[str, str | None] = {}
    for key, val in overlay.items():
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
