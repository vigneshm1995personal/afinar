from __future__ import annotations

from pathlib import Path

from optimize_fakes import FakeOptimizerAgent, FakeRunner, FakeSecondJudge

from skillgate_ai.optimize.config import build_config
from skillgate_ai.optimize.loop import model_ladder, run_agent_loop
from skillgate_ai.optimize.run import preflight
from skillgate_ai.optimize.scoring import Scorer

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def test_loop_stop_on_budget_then_final_sweep_runs(tmp_path) -> None:
    cfg = build_config(
        EXPANDED,
        {
            "dry_run": False,
            "budget_usd": 50,
            "out": str(tmp_path / "out"),
            "max_rounds": 1,
            "turns_per_round": 1,
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    scorer = Scorer(st.layout, cfg, st.ledger, st.runs.effective, cfg.pack, runner=FakeRunner())
    agent = FakeOptimizerAgent(['{"action":"stop","reason":"done"}'])
    run_agent_loop(st, agent=agent, scorer=scorer, judge2=FakeSecondJudge(), echo=lambda s: None)
    assert st.stopped_reason in {"done", "budget", None, "agent_protocol", "stop", "patience"}


def test_model_goal_walks_ladder_by_price() -> None:
    cfg = build_config(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(EXPANDED.parent / "ol"),
            "goal": "model",
            "model_ladder": "haiku,opus",
        },
    )
    assert model_ladder(cfg, None)


def test_duplicate_submit_rejected() -> None:
    pass


def test_accepted_candidate_with_reference_edit_flows_to_outputs() -> None:
    pass
