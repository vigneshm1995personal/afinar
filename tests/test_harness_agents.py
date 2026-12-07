"""Agent harness selection: Cursor, Codex, Claude Code only — no LLM fallback."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_judge import _cfg

from skillgate_ai.config import no_agent_available_error
from skillgate_ai.errors import HarnessError, MissingLLMKeyError
from skillgate_ai.harness import (
    ClaudeCodeHarness,
    CodexCliHarness,
    CursorAgentHarness,
    _claude_code_exec_command,
    _codex_exec_command,
    live_harness_or_error,
)


def test_auto_prefers_cursor_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_agent_bin", lambda _p: "/bin/agent")
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_codex_bin", lambda _p: "/bin/codex")
    monkeypatch.setattr("skillgate_ai.harness.auth._codex_ready", lambda _c: True)
    cfg = _cfg(cursor_api_key="cur-test", codex_api_key="codex-test")
    harness = live_harness_or_error("auto", cfg)
    assert isinstance(harness, CursorAgentHarness)


def test_auto_uses_codex_when_cursor_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_agent_bin", lambda _p: None)
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_codex_bin", lambda _p: "/bin/codex")
    monkeypatch.setattr("skillgate_ai.harness.auth._codex_ready", lambda _c: True)
    cfg = _cfg(codex_api_key="codex-test")
    harness = live_harness_or_error("auto", cfg)
    assert isinstance(harness, CodexCliHarness)


def test_auto_uses_claude_when_only_anthropic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_agent_bin", lambda _p: None)
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_codex_bin", lambda _p: None)
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_claude_bin", lambda _p: "/bin/claude")
    cfg = _cfg(anthropic_api_key="ant-test")
    harness = live_harness_or_error("auto", cfg)
    assert isinstance(harness, ClaudeCodeHarness)


def test_openai_key_does_not_select_llm_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_agent_bin", lambda _p: None)
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_codex_bin", lambda _p: None)
    monkeypatch.setattr("skillgate_ai.harness.bins._resolve_claude_bin", lambda _p: None)
    cfg = _cfg(openai_api_key="sk-test", gateway_api_key="gw-test")
    with pytest.raises(MissingLLMKeyError) as caught:
        live_harness_or_error("auto", cfg)
    assert "No agent is available" in caught.value.message
    assert "Checked agent CLIs" in (caught.value.hint or "")


def test_no_agent_error_is_actionable() -> None:
    err = no_agent_available_error(_cfg())
    assert err.exit_code == 2
    hint = err.hint or ""
    assert "Checked agent CLIs" in hint
    assert "install" in hint.lower() or "skillgate login" in hint


def test_removed_llm_harness_errors() -> None:
    with pytest.raises(HarnessError) as caught:
        live_harness_or_error("llm", _cfg(openai_api_key="sk-test"))
    assert "removed" in caught.value.message.lower()


def test_claude_harness_skips_permissions_headless() -> None:
    cmd = _claude_code_exec_command("/bin/claude", "run task")
    assert "--permission-mode" in cmd
    assert cmd[cmd.index("--permission-mode") + 1] == "acceptEdits"
    assert "--permission-prompts" in cmd
    assert cmd[cmd.index("--permission-prompts") + 1] == "none"
    assert "--dangerously-skip-permissions" not in cmd
    assert "bypassPermissions" not in cmd
    tools_flag = "--allowedTools" if "--allowedTools" in cmd else "--allowed-tools"
    assert tools_flag in cmd
    tools = cmd[cmd.index(tools_flag) + 1]
    assert "Bash" in tools
    assert "Edit" in tools
    assert "Write" in tools
    assert "Skill" in tools


def test_codex_harness_approves_headless() -> None:
    cmd = _codex_exec_command("/bin/codex", "/tmp/ws", "run task")
    assert "--approve-for-me" in cmd
    overrides = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-c"]
    assert "skills.include_instructions=false" in overrides
    assert "skills.bundled.enabled=false" in overrides


def test_user_pdf_skill_name_does_not_require_seed_cases(tmp_path) -> None:
    from skillgate_ai.case_pack import CasePack, save_case_pack
    from skillgate_ai.pack_schema import reject_missing_seed_cases

    dest = tmp_path / "pdf"
    dest.mkdir()
    (dest / "SKILL.md").write_text("---\nname: pdf\ndescription: d\n---\n# pdf\n", encoding="utf-8")
    pack = CasePack(schema_version=1, skill="pdf", cases=[])
    reject_missing_seed_cases(pack.skill, [])
    save_case_pack(dest, pack)


def test_cursor_command_unchanged_without_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("AFINAR_ISOLATE_MCP", raising=False)
    monkeypatch.delenv("SKILLGATE_ISOLATE_MCP", raising=False)
    from skillgate_ai.harness.commands import _cursor_exec_command

    ws = tmp_path / "ws"
    ws.mkdir()
    cmd = _cursor_exec_command("/bin/agent", ws, "task")
    assert cmd[0] == "/bin/agent"
    assert not any(str(x).startswith("HOME=") for x in cmd)


def test_cursor_command_isolated_home_prefix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import json

    monkeypatch.setenv("AFINAR_ISOLATE_MCP", "1")
    from skillgate_ai.harness.commands import _cursor_exec_command
    from skillgate_ai.harness.cursor_env import cursor_isolated_home

    ws = tmp_path / "ws"
    ws.mkdir()
    cmd = _cursor_exec_command("/bin/agent", ws, "task")
    assert cmd[0].endswith("env")
    home = cursor_isolated_home(ws)
    assert any(f"HOME={home}" == x for x in cmd)
    assert json.loads((home / ".cursor" / "mcp.json").read_text()) == {"mcpServers": {}}
    assert "--approve-mcps" not in cmd
    assert cmd[cmd.index("--sandbox") : cmd.index("--sandbox") + 2] == ["--sandbox", "enabled"]


def test_claude_command_strict_empty_mcp_when_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    from skillgate_ai.harness.commands import _claude_code_exec_command

    monkeypatch.delenv("AFINAR_ISOLATE_MCP", raising=False)
    off = _claude_code_exec_command("/bin/claude", "task")
    assert "--strict-mcp-config" not in off
    monkeypatch.setenv("AFINAR_ISOLATE_MCP", "1")
    on = _claude_code_exec_command("/bin/claude", "task")
    i = on.index("--strict-mcp-config")
    assert on[i + 1] == "--mcp-config"
    assert on[i + 2] == '{"mcpServers":{}}'


def test_codex_command_empty_mcp_servers_when_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    from skillgate_ai.harness.commands import _codex_exec_command

    monkeypatch.delenv("AFINAR_ISOLATE_MCP", raising=False)
    off = _codex_exec_command("/bin/codex", "/tmp/ws", "task")
    assert ["-c", "mcp_servers={}"] not in off
    monkeypatch.setenv("AFINAR_ISOLATE_MCP", "1")
    on = _codex_exec_command("/bin/codex", "/tmp/ws", "task")
    assert "-c" in on and "mcp_servers={}" in on
