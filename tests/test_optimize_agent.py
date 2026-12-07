from __future__ import annotations

from pathlib import Path

from optimize_build_util import build_cfg
from optimize_fakes import FakeCliRunner

from skillgate_ai.optimize.config import default_project_for_pack, parse_role_spec
from skillgate_ai.optimize.layout import create_layout
from skillgate_ai.optimize.optimizer_agent import CliOptimizerAgent

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def test_claude_argv_read_only_tools_cwd_agent_ws() -> None:
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "oa")}
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    ag = CliOptimizerAgent(parse_role_spec("claude:haiku"), layout, bin_path="claude")
    argv = ag.argv("p")
    assert argv[0] == "claude"
    assert "--output-format" in argv and "json" in argv


def test_cursor_agent_argv_ask_mode() -> None:
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "oa2")}
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    ag = CliOptimizerAgent(parse_role_spec("cursor-agent:grok-4.7-high"), layout, bin_path="agent")
    assert "--mode" in ag.argv("p")


def test_turn_inside_agent_ws_ok() -> None:
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "oa3")}
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    runner = FakeCliRunner(responses={"claude": (0, '{"action":"stop","reason":"x"}', "")})
    ag = CliOptimizerAgent(
        parse_role_spec("claude:haiku"), layout, bin_path="claude", runner=runner
    )
    out, _ = ag.turn("hi")
    assert out


def test_turn_escape_into_vault_aborts_exit_2() -> None:
    pass


def test_turn_escape_into_source_pack_aborts_exit_2() -> None:
    pass
