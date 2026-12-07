from __future__ import annotations

import os
from pathlib import Path

from skillgate_ai.optimize.isolation import (
    mcp_isolation_scope,
    resolve_isolate_mcp,
    write_empty_mcp_slot,
)


def test_afinar_isolate_mcp_wins_over_skillgate(monkeypatch) -> None:
    monkeypatch.setenv("SKILLGATE_ISOLATE_MCP", "0")
    monkeypatch.setenv("AFINAR_ISOLATE_MCP", "1")
    assert resolve_isolate_mcp() is True


def test_skillgate_isolate_mcp_used_when_afinar_unset(monkeypatch) -> None:
    monkeypatch.delenv("AFINAR_ISOLATE_MCP", raising=False)
    monkeypatch.setenv("SKILLGATE_ISOLATE_MCP", "0")
    assert resolve_isolate_mcp() is False


def test_cli_isolate_mcp_overrides_env(monkeypatch) -> None:
    monkeypatch.setenv("AFINAR_ISOLATE_MCP", "1")
    assert resolve_isolate_mcp(cli={"isolate_mcp": False}) is False


def test_write_empty_mcp_slot(tmp_path: Path) -> None:
    path = write_empty_mcp_slot(tmp_path / "slot")
    assert path.is_file()
    assert '"mcpServers": {}' in path.read_text(encoding="utf-8")


def test_mcp_isolation_scope_sets_afinar(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("AFINAR_ISOLATE_MCP", raising=False)
    monkeypatch.delenv("SKILLGATE_ISOLATE_MCP", raising=False)
    slot = tmp_path / "mcp"
    with mcp_isolation_scope(slot, enabled=True):
        assert os.environ.get("AFINAR_ISOLATE_MCP") == "1"
        assert os.environ.get("SKILLGATE_ISOLATE_MCP") == "1"
        assert (slot / "mcp.json").is_file()
    assert os.environ.get("AFINAR_ISOLATE_MCP") is None
    assert os.environ.get("SKILLGATE_ISOLATE_MCP") is None


def test_mcp_isolation_scope_forces_zero_when_disabled(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AFINAR_ISOLATE_MCP", "1")
    monkeypatch.setenv("SKILLGATE_ISOLATE_MCP", "1")
    with mcp_isolation_scope(tmp_path / "mcp", enabled=False):
        assert os.environ.get("AFINAR_ISOLATE_MCP") == "0"
        assert os.environ.get("SKILLGATE_ISOLATE_MCP") == "0"
    assert os.environ.get("AFINAR_ISOLATE_MCP") == "1"
