from __future__ import annotations

from pathlib import Path

import pytest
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


def test_second_judge_prompt_uses_golden_not_input_csv() -> None:
    from skillgate_ai.case_pack.models import CaseGolden, PackCase
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.scoring import CaseRun
    from skillgate_ai.optimize.second_judge import build_second_judge_prompt, golden_text

    case = PackCase(
        id="co-trap",
        prompt="Prep payroll",
        status="pinned",
        pass_rubric="PASS when totals match golden",
        golden=CaseGolden(
            output_path="out/run.json",
            path="evals/goldens/co-trap.json",
            kind="json",
        ),
    )
    rec = CaseRecord(
        "co-trap",
        "payroll-prep",
        "trap",
        "authored",
        "co-trap",
        "held_out",
        case,
        {
            "evals/files/co-timesheet.csv": b"employee,hours\n",
            "evals/goldens/co-trap.json": b'{"regular_hours": 36.5}',
        },
    )
    assert golden_text(rec).strip().startswith("{")
    run = CaseRun(
        "co-trap",
        0,
        True,
        True,
        False,
        (),
        (),
        ({"text": "out"},),
        "",
        0,
        0,
        0,
        0.0,
        None,
        0.0,
        None,
        None,
    )
    prompt = build_second_judge_prompt(rec, run)
    assert "Do not use any tools" in prompt
    assert "PASS when totals match golden" in prompt
    assert "36.5" in prompt
    assert "employee,hours" not in prompt


def test_cursor_agent_prompt_includes_no_tools_instruction() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.config import build_config, default_project_for_pack, parse_role_spec
    from skillgate_ai.optimize.layout import create_layout
    from skillgate_ai.optimize.scoring import CaseRun
    from skillgate_ai.optimize.second_judge import CliJudge, build_second_judge_prompt

    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "ojnt")}
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    j = CliJudge(parse_role_spec("cursor-agent:grok-4.7-high"), layout, bin_path="agent")
    rec = CaseRecord(
        "x",
        "s",
        "trap",
        "authored",
        "x",
        "train",
        PackCase(id="x", prompt="p", status="pinned", pass_rubric="rubric text"),
        {"evals/goldens/x.txt": b"golden body"},
    )
    run = CaseRun("x", 0, True, True, False, (), (), (), "", 0, 0, 0, 0.0, None, 0.0, None, None)
    argv = j.argv(build_second_judge_prompt(rec, run))
    assert "--mode" in argv and "ask" in argv
    assert "Do not use any tools" in argv[-1]
    assert "rubric text" in argv[-1]


def test_verdict_falls_back_to_result_line_when_assistant_lacks_json() -> None:
    import json

    from skillgate_ai.optimize.second_judge import _parse_second_judge_verdict

    stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Reasoning only, no verdict block."}],
                    },
                }
            ),
            json.dumps(
                {
                    "type": "result",
                    "result": '{"passed": true, "score": 90, "reason": "ok"}',
                }
            ),
        ]
    )
    data = _parse_second_judge_verdict(stdout)
    assert data.get("passed") is True


def test_stream_json_verdict_uses_last_assistant_not_wrapped_blob() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.scoring import CaseRun

    root = Path(__file__).resolve().parent / "fixtures" / "optimize"
    fixture = root / "cursor_second_judge_stream.jsonl"
    stdout = fixture.read_text(encoding="utf-8")
    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "ojs")}
    )
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    runner = FakeCliRunner(responses={"agent": (0, stdout, "")})
    spec = parse_role_spec("cursor-agent:grok-4.7-high")
    j = CliJudge(spec, layout, bin_path="agent", runner=runner)
    rec = CaseRecord(
        "x",
        "s",
        "trap",
        "authored",
        "x",
        "held_out",
        PackCase(id="x", prompt="p", status="pinned"),
        {},
    )
    run = CaseRun("x", 0, True, True, False, (), (), (), "", 0, 0, 0, 0.0, None, 0.0, None, None)
    v = j.verdict(rec, run)
    assert v.passed and not v.errored
    assert "rubric" in v.reason


def test_judge_and_charge_uses_plan_price_when_verdict_usd_zero() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.budget import SpendEstimate, SpendLedger
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.scoring import CaseRun
    from skillgate_ai.optimize.second_judge import SecondVerdict, judge_and_charge

    class _ZeroUsdJudge:
        def probe(self) -> None:
            return

        def verdict(self, rec, run) -> SecondVerdict:
            return SecondVerdict(True, "ok", False, 0.0, 0, True)

    est = SpendEstimate(
        1,
        0,
        0,
        0,
        0,
        0,
        0,
        "fallback",
        {},
        {},
        0,
        0,
        judge2_call_usd=0.00144,
    )
    ledger = SpendLedger(cap_usd=10.0, cap_tokens=None, plan=est)
    rec = CaseRecord(
        "c1",
        "s",
        "trap",
        "authored",
        "c1",
        "held_out",
        PackCase(id="c1", prompt="p", status="pinned"),
        {},
    )
    run = CaseRun("c1", 0, True, True, False, (), (), (), "", 0, 0, 0, 0.0, None, 0.0, None, None)
    judge_and_charge(_ZeroUsdJudge(), rec, run, ledger)
    assert ledger.by_kind()["second_judge"] == pytest.approx(0.00144)
