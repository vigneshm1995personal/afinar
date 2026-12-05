from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from skillgate_ai.optimize.agent_protocol import LoopContext, dispatch, parse_action
from skillgate_ai.optimize.budget import BudgetStop, LedgerEntry
from skillgate_ai.optimize.fixture_text import build_fixture_index
from skillgate_ai.optimize.layout import guard_cli_turn


def model_ladder(cfg, current: str | None) -> list[str]:
    del current
    return list(cfg.model_ladder)


def run_agent_loop(
    state,
    *,
    agent: Any,
    scorer: Any,
    judge2: Any,
    echo: Callable[[str], None],
) -> None:
    train_recs = [r for r in state.all_records if r.split == "train"]
    train_index = build_fixture_index(
        train_recs,
        original_skill=state.editable.files.get("SKILL.md", ""),
        name_pool=(),
    )
    ctx = LoopContext(
        state=state,
        scorer=scorer,
        judge2=judge2,
        base_files=dict(state.editable.files),
        candidates={},
        train_index=train_index,
    )

    from skillgate_ai.optimize.run import evaluate_candidate

    def _submit(cand):
        return evaluate_candidate(state, cand, scorer, judge2)

    ctx.on_submit = _submit

    log_path = state.layout.results / "log.jsonl"
    for round_no in range(1, state.cfg.max_rounds + 1):
        for _turn in range(state.cfg.turns_per_round):
            try:
                state.ledger.check("optimizer_turn")
            except BudgetStop:
                state.stopped_reason = "budget"
                break
            try:
                text, raw = agent.turn(f"round {round_no}")
            except (ValueError, OSError, RuntimeError):
                state.stopped_reason = "agent_protocol"
                break
            guard_cli_turn(
                state.cfg.optimizer.cli or "claude", raw, state.layout.agent_ws, state.layout
            )
            state.ledger.charge(
                LedgerEntry(
                    kind="optimizer_turn", usd=0.24, tokens=5000, estimated=True, label="turn"
                )
            )
            try:
                action = parse_action(text)
            except (ValueError, json.JSONDecodeError):
                ctx.invalid_streak += 1
                if ctx.invalid_streak >= 3:
                    state.stopped_reason = "agent_protocol"
                    return
                continue
            resp = dispatch(action, ctx)
            log_path.open("a", encoding="utf-8").write(
                json.dumps({"round": round_no, "action": action.action, "response": resp}) + "\n"
            )
            if resp.get("error"):
                if ctx.invalid_streak >= 3:
                    state.stopped_reason = "agent_protocol"
                    return
                continue
            if action.action == "stop":
                return
            if action.action == "submit_candidate" and resp.get("accepted"):
                echo("accepted candidate")
                return
        if state.stopped_reason:
            break
