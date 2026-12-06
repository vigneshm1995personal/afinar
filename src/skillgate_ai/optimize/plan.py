"""Dry-run and start plan printing (spec §9.4)."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from typing import Any, cast

from skillgate_ai.optimize.budget import optimizer_turn_usd
from skillgate_ai.optimize.config import held_out_judge_confidence, held_out_judge_kind
from skillgate_ai.optimize.editable import candidate_sha
from skillgate_ai.optimize.layout import eval_train_judge_display
from skillgate_ai.optimize.models import default_llm_config
from skillgate_ai.optimize.prices import JUDGE1_CALL_USD, resolve_agent_pricing
from skillgate_ai.optimize.run_cache import (
    build_cache_context,
    cache_path,
    held_out_judge_label,
    probe_baseline_hits,
)
from skillgate_ai.usage import LOCAL_COST_LABEL, SUBSCRIPTION_COST_LABEL


def build_plan(state: Any) -> dict[str, object]:
    cfg = state.cfg
    split = state.split
    train_ids = [r.id for r in split.train]
    held_ids = [r.id for r in split.held_out]
    traps = sum(1 for r in state.all_records if r.role == "trap" and r.origin == "authored")
    guards = sum(1 for r in state.all_records if r.role == "guard" and r.origin == "authored")
    authored = traps + guards
    train_j = eval_train_judge_display(state.layout)
    round_n = sum(1 for r in state.all_records if r.origin == "round")
    confirm_n = sum(1 for r in state.all_records if r.origin == "confirm")
    final_n = sum(1 for r in state.all_records if r.origin == "final")
    est = state.estimate
    hj = cfg.held_out_judge
    agent_h = cfg.harness or "default"
    cache_path_s = str(cache_path(cfg.pack).resolve())
    authored_recs = [r for r in state.all_records if r.origin == "authored"]
    baseline_hits = 0
    baseline_total = len(authored_recs) * state.runs.effective
    if cfg.cache:
        ap = est.agent_pricing or resolve_agent_pricing(cfg, default_llm_config(), history_usd=None)
        ctx = build_cache_context(
            cfg,
            state.layout,
            editable_sha=candidate_sha(state.editable.files),
            harness=ap.harness,
            agent_model=ap.model,
        )
        baseline_hits, baseline_total = probe_baseline_hits(
            cache_path(cfg.pack),
            ctx,
            ttl_days=cfg.cache_ttl_days,
            records=authored_recs,
            runs=state.runs.effective,
            model=cfg.agent_model,
        )

    ladder_block: dict[str, object] | None = None
    if cfg.goal == "ladder":
        ref_label = f"{cfg.harness}:{cfg.agent_model}" if cfg.harness else str(cfg.agent_model)
        ladder_block = {
            "reference": ref_label,
            "rungs": list(est.ladder),
            "fresh_rerun_usd": est.breakdown_usd.get("fresh_rerun", 0.0),
            "refix_per_rung": cfg.refix_per_rung,
            "order": "given",
        }
    cache_block: dict[str, object] = {
        "enabled": cfg.cache,
        "path": cache_path_s,
        "baseline_hits": baseline_hits,
        "baseline_total": baseline_total,
    }
    return {
        "schema": 2,
        "dry_run": cfg.dry_run,
        "skill": cfg.pack.name,
        "source_pack": str(cfg.pack.resolve()),
        "out_dir": str(cfg.out.resolve()),
        "out_is_default": cfg.out_is_default,
        "goal": cfg.goal,
        "mode": "candidate" if cfg.candidate_path else "agent",
        "models": {
            "optimizer": f"{cfg.optimizer.cli}:{cfg.optimizer.model}"
            if cfg.optimizer.cli
            else cfg.optimizer.model,
            "agent": {
                "harness": agent_h,
                "model": cfg.agent_model,
                "source": cfg.agent_model_source,
            },
            "train_judge": train_j,
            "held_out_judge": held_out_judge_label(cfg),
            "variant": f"{cfg.variant_model.cli}:{cfg.variant_model.model}"
            if cfg.variant_model.cli
            else cfg.variant_model.model,
            "optimizer_source": cfg.optimizer_source,
            "variant_source": cfg.variant_source,
            "optimizer_turn_usd": optimizer_turn_usd(cfg.optimizer.model),
        },
        "coverage": {
            "authored": authored,
            "traps": traps,
            "guards": guards,
            "train": len(split.train),
            "held_out": held_ids,
            "kinds": {
                kind: {"train": split.per_kind[kind][0], "held_out": split.per_kind[kind][1]}
                for kind in ("normal", "edge", "failure")
            },
            "generated": {"round": round_n, "confirm": confirm_n, "final": final_n},
        },
        "split": {"train": train_ids, "held_out": held_ids},
        "editable_set": {
            "files": list(state.editable.files.keys()),
            "total_lines": state.editable.total_lines,
        },
        "runs": {
            "requested": state.runs.requested,
            "effective": state.runs.effective,
            "explicit": state.runs.explicit,
            "reduced_for_budget": state.runs.reduced_for_budget,
            "tried": list(state.runs.tried),
        },
        "weakened_gates": list(cfg.weakened_gates),
        "warnings": list(state.warnings),
        "normalization": {
            "notes": list(state.normalization.notes),
            "excluded_dirs": list(state.normalization.excluded_dirs),
        },
        "estimate": {
            "minimum_usd": est.minimum_usd,
            "expected_usd": est.expected_usd,
            "worst_usd": est.worst_usd,
            "minimum_tokens": est.minimum_tokens,
            "expected_tokens": est.expected_tokens,
            "per_run_usd": est.per_run_usd,
            "per_run_source": est.per_run_source,
            "breakdown_usd": dict(est.breakdown_usd),
            "counts": dict(est.counts),
            "final_reserve_usd": est.final_reserve_usd,
            "agent_pricing": dataclasses.asdict(est.agent_pricing) if est.agent_pricing else None,
        },
        "judges": {
            "primary": {
                "provider": cfg.judge,
                "model": train_j,
                "per_call_usd": JUDGE1_CALL_USD,
                "calls": est.counts.get("judge1", 0),
                "usd": est.breakdown_usd.get("judge1", 0.0),
            },
            "second": {
                "provider": hj.provider or hj.cli or "",
                "model": hj.model,
                "kind": held_out_judge_kind(hj),
                "confidence": held_out_judge_confidence(hj),
                "zdr": hj.provider is not None,
                "per_call_usd": est.judge2_call_usd,
                "calls": est.counts.get("judge2", 0),
                "usd": est.breakdown_usd.get("judge2", 0.0),
            },
        },
        "cap_usd": cfg.budget_usd,
        "cap_tokens": cfg.budget_tokens,
        "cache": cache_block,
        **({"ladder": ladder_block} if ladder_block else {}),
    }


def print_plan(state: Any, *, echo: Callable[[str], None] = print) -> Mapping[str, object]:
    plan = build_plan(state)
    echo("=== skillgate optimize plan ===")
    models = cast(dict[str, object], plan["models"])
    opt_turn = models.get("optimizer_turn_usd")
    agent_block = models.get("agent")
    if isinstance(agent_block, dict):
        agent_s = (
            f"{agent_block.get('harness')}/{agent_block.get('model')} ({agent_block.get('source')})"
        )
    else:
        agent_s = str(agent_block)
    echo(
        f"Models: optimizer={models.get('optimizer')} "
        f"({state.cfg.optimizer_source}, ~${opt_turn:.2f}/turn) agent={agent_s} "
        f"variant={models.get('variant')} ({models.get('variant_source', 'default')})"
    )
    ap = state.estimate.agent_pricing
    if ap is not None:
        bracket = {"subscription": SUBSCRIPTION_COST_LABEL, "local": LOCAL_COST_LABEL}.get(
            ap.source, ap.source
        )
        echo(
            f"Agent runs: {ap.harness}/{ap.model} ({ap.model_source}) "
            f"${ap.per_run_usd:.3f}/run [{bracket}]"
        )
    echo(f"Train judge: {models.get('train_judge')}; held-out: {models.get('held_out_judge')}")
    judges = cast(dict[str, dict[str, object]] | None, plan.get("judges"))
    if judges:
        p, s = judges["primary"], judges["second"]
        est_block = cast(dict[str, object], plan.get("estimate") or {})
        bd = cast(dict[str, object], est_block.get("breakdown_usd") or {})
        turns_usd = float(cast(float, bd.get("turns", 0.0)))
        p_call = float(cast(float, p["per_call_usd"]))
        p_usd = float(cast(float, p["usd"]))
        s_call = float(cast(float, s["per_call_usd"]))
        s_usd = float(cast(float, s["usd"]))
        echo(
            f"Judge spend: primary {p['provider']}/{p['model']} ${p_call:.4f}/call "
            f"x {p['calls']} = ${p_usd:.4f}; second {s['provider']}:{s['model']} "
            f"({s['kind']}, {s['confidence']}) ${s_call:.5f}/call x {s['calls']} = "
            f"${s_usd:.4f}; optimizer turns ${turns_usd:.4f}"
        )
    cov = cast(dict[str, object], plan["coverage"])
    echo(
        f"Coverage: {cov.get('authored')} authored "
        f"({cov.get('traps')} trap / {cov.get('guards')} guard); "
        f"T={cov.get('train')} H={len(cast(list[str], cov.get('held_out') or []))}"
    )
    pk = state.split.per_kind
    echo(
        "kinds (train/held-out): "
        f"normal {pk['normal'][0]}/{pk['normal'][1]}, "
        f"edge {pk['edge'][0]}/{pk['edge'][1]}, "
        f"failure {pk['failure'][0]}/{pk['failure'][1]}"
    )
    held_detail = [f"{r.id} ({r.role}, {r.kind})" for r in state.split.held_out]
    echo(f"Held-out ids: {held_detail}")
    ed = cast(dict[str, object], plan["editable_set"])
    nfiles = len(cast(list[str], ed.get("files") or []))
    echo(f"Editable: {nfiles} files, {ed.get('total_lines')} lines")
    runs = cast(dict[str, object], plan["runs"])
    echo(
        f"Runs: requested {runs.get('requested')} -> effective {runs.get('effective')}; "
        f"tried {runs.get('tried')}"
    )
    eff_runs = state.runs.effective
    if eff_runs < 3:
        echo(f"Noise gate weakened (N={eff_runs})")
    norm = cast(dict[str, object], plan["normalization"])
    if norm.get("notes"):
        echo(f"Normalization: {norm.get('notes')}")
    for w in cast(list[str], plan.get("weakened_gates") or ()):
        echo(f"Weakened gate: {w}")
    for w in cast(list[str], plan.get("warnings") or ()):
        echo(f"Warning: {w}")
    est = cast(dict[str, object], plan["estimate"])
    cap = plan.get("cap_usd")
    echo(
        f"Estimate USD: min ${est.get('minimum_usd')} / "
        f"expected ${est.get('expected_usd')} / worst ${est.get('worst_usd')} "
        f"(cap ${cap})"
    )
    ladder_block = cast(dict[str, object] | None, plan.get("ladder"))
    if getattr(state.cfg, "goal", None) == "ladder" and ladder_block:
        for row in cast(list[dict[str, object]], ladder_block.get("rungs") or []):
            echo(
                f"Rung {row.get('rung')}: {row.get('cost_label')} "
                f"× {row.get('agent_runs')} runs ≈ ${row.get('usd')}"
            )
    echo(f"Out dir: {plan.get('out_dir')}")
    return plan
