from __future__ import annotations

from pathlib import Path

from optimize_fakes import FakeCliRunner

from skillgate_ai.optimize.config import build_config, parse_role_spec
from skillgate_ai.optimize.config import default_project_for_pack as dpp
from skillgate_ai.optimize.layout import create_layout
from skillgate_ai.optimize.second_judge import CliJudge

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def test_cursor_agent_argv_ask_mode_empty_workspace_model() -> None:

    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "oj")}
    )
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    j = CliJudge(parse_role_spec("cursor-agent:grok-4.7-high"), layout, bin_path="agent")
    argv = j.argv("hello")
    assert "--mode" in argv and "ask" in argv


def test_claude_argv_disallows_tools() -> None:
    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "oj2")}
    )
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    j = CliJudge(parse_role_spec("claude:claude-haiku-5-5"), layout, bin_path="agent")
    argv = j.argv("hi")
    assert argv[0] == "claude"


def test_parses_json_verdict() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.scoring import CaseRun

    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "ojp")}
    )
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    runner = FakeCliRunner(responses={"claude": (0, '{"passed": true, "reason": "ok"}', "")})
    j = CliJudge(parse_role_spec("claude:haiku"), layout, bin_path="claude", runner=runner)
    rec = CaseRecord(
        "x",
        "s",
        "trap",
        "authored",
        "x",
        "train",
        PackCase(id="x", prompt="p", status="pinned"),
        {},
    )
    run = CaseRun("x", 0, True, True, False, (), (), (), "", 0, 0, 0, 0.0, None, 0.0, None, None)
    assert j.verdict(rec, run).passed


def test_unparseable_output_fails_closed() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.scoring import CaseRun

    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "oju")}
    )
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    runner = FakeCliRunner(responses={"claude": (0, "nope", "")})
    j = CliJudge(parse_role_spec("claude:haiku"), layout, bin_path="claude", runner=runner)
    rec = CaseRecord(
        "x",
        "s",
        "trap",
        "authored",
        "x",
        "train",
        PackCase(id="x", prompt="p", status="pinned"),
        {},
    )
    run = CaseRun("x", 0, True, True, False, (), (), (), "", 0, 0, 0, 0.0, None, 0.0, None, None)
    v = j.verdict(rec, run)
    assert v.errored and not v.passed
