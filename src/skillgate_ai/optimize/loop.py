from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from skillgate_ai.optimize.agent_protocol import (
    OPTIMIZER_SYSTEM,
    LoopContext,
    TrainView,
    assert_no_vault_text,
    build_agent_prompt,
    dispatch,
    extract_optimizer_reply,
    parse_action,
    parse_optimizer_turn_cost,
    write_agent_workspace,
)
from skillgate_ai.optimize.budget import BudgetStop, LedgerEntry, optimizer_turn_usd
from skillgate_ai.optimize.fixture_text import build_fixture_index
from skillgate_ai.optimize.layout import guard_cli_turn
from skillgate_ai.optimize.vault_cases import build_confirm_variants, build_round_variants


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
    train_recs = [r for r in state.all_records if r.split == "train" and r.origin == "authored"]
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
        conversation=[],
        last_tool_response=None,
    )

    from skillgate_ai.optimize.gates import rate
    from skillgate_ai.optimize.run import Candidate, evaluate_candidate

    def _submit(cand: Candidate):
        outcome = evaluate_candidate(state, cand, scorer, judge2)
        if outcome.accepted:
            traps = [r.id for r in state.all_records if r.role == "trap" and r.split == "train"]
            base_trap = rate(state.baseline, traps) if traps else 0.0
            train_cand = scorer.score(
                cand.files,
                [r for r in state.all_records if r.split == "train"],
                model=cand.model,
                harness=cand.harness,
            )
            after_trap = rate(train_cand, traps) if traps else 0.0
            state.accepted.append(
                (
                    cand,
                    outcome,
                    {"train_trap": after_trap - base_trap, "held_out": 0.0, "tokens_pct": 0.0},
                )
            )
            if state.cfg.goal == "ladder":
                from skillgate_ai.optimize import ladder as ladder_mod

                train_auth = [
                    r
                    for r in train_cand
                    if r.case_id
                    in {
                        x.id
                        for x in state.all_records
                        if x.split == "train" and x.origin == "authored"
                    }
                ]
                ladder_mod.on_fix_accepted(state, train_auth)
        else:
            state.rejected.append((cand, outcome))
        return outcome

    ctx.on_submit = _submit

    log_path = state.layout.results / "log.jsonl"
    best_files = dict(state.editable.files)
    misses = 0
    stopped_budget = False

    for round_no in range(1, state.cfg.max_rounds + 1):
        state.round_no = round_no
        round_vars = build_round_variants(train_recs, state.cfg, round_no=round_no)
        state.all_records = [
            r for r in state.all_records if r.origin != "round" and r.origin != "confirm"
        ] + round_vars
        confirm_vars = build_confirm_variants(train_recs, state.cfg, round_no=round_no)
        state.all_records = [r for r in state.all_records if r.origin != "confirm"] + confirm_vars
        view = TrainView(
            state.cfg.pack.name,
            tuple([r for r in state.all_records if r.split == "train"]),
            tuple(round_vars),
        )
        write_agent_workspace(
            state.layout.agent_ws,
            view,
            files=best_files,
            extra_pack_files={},
        )
        turns = 0
        submitted = None
        for _turn in range(state.cfg.turns_per_round):
            try:
                state.ledger.check("optimizer_turn", optimizer_model=state.cfg.optimizer.model)
            except BudgetStop:
                state.stopped_reason = "budget"
                stopped_budget = True
                break
            prompt = build_agent_prompt(ctx, round_no=round_no, system=OPTIMIZER_SYSTEM)
            try:
                text, raw = agent.turn(prompt)
            except (ValueError, OSError, RuntimeError):
                state.stopped_reason = "agent_protocol"
                break
            assert_no_vault_text(prompt, state.vault_index)
            assert_no_vault_text(text, state.vault_index)
            guard_cli_turn(
                state.cfg.optimizer.cli or "claude",
                raw,
                state.layout.agent_ws,
                state.layout,
                escape_role="optimizer",
            )
            cost = parse_optimizer_turn_cost(raw)
            est = optimizer_turn_usd(state.cfg.optimizer.model)
            if cost is not None:
                usd, tokens = cost
                estimated = False
            else:
                usd, tokens, estimated = est, 5000, True
                state.optimizer_cost_estimated = True
            state.ledger.charge(
                LedgerEntry(
                    kind="optimizer_turn",
                    usd=usd,
                    tokens=tokens,
                    estimated=estimated,
                    label="turn",
                )
            )
            turns += 1
            reply = extract_optimizer_reply(text, raw)
            try:
                action = parse_action(reply)
            except (ValueError, json.JSONDecodeError, ValidationError) as exc:
                err_obj: object
                if isinstance(exc, ValidationError):
                    err_obj = exc.errors(include_url=False)
                else:
                    err_obj = str(exc)
                ctx.invalid_streak += 1
                state.invalid_action_count += 1
                log_path.open("a", encoding="utf-8").write(
                    json.dumps(
                        {
                            "round": round_no,
                            "invalid_action": True,
                            "error": err_obj,
                            "reply_tail": reply[-2000:],
                        }
                    )
                    + "\n"
                )
                if ctx.invalid_streak >= 3:
                    state.stopped_reason = "agent_protocol"
                    return
                continue
            resp = dispatch(action, ctx)
            ctx.last_tool_response = resp
            ctx.conversation.append({"action": action.action, "response": resp})
            log_path.open("a", encoding="utf-8").write(
                json.dumps({"round": round_no, "action": action.action, "response": resp}) + "\n"
            )
            if resp.get("error"):
                if ctx.invalid_streak >= 3:
                    state.stopped_reason = "agent_protocol"
                    return
                continue
            if action.action == "stop":
                state.stopped_reason = "stop"
                return
            if action.action == "submit_candidate" and resp.get("accepted"):
                submitted = action.candidate
                best_files = dict(ctx.candidates.get(submitted, best_files))
                misses = 0
                echo("accepted candidate")
                break
            if action.action == "submit_candidate" and not resp.get("accepted"):
                misses += 1
        state.rounds_log.append(
            {
                "round": round_no,
                "turns": turns,
                "submitted": submitted,
                "summary": state.stopped_reason or "",
            }
        )
        if stopped_budget:
            break
        if submitted:
            misses = 0
        else:
            misses += 1
        if misses >= state.cfg.patience:
            state.stopped_reason = "patience"
            break
