"""Spend estimates, ledger, and auto-reduce runs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from skillgate_ai.errors import SkillGateError
from skillgate_ai.history import load_history
from skillgate_ai.optimize.cases import SplitResult
from skillgate_ai.optimize.config import Goal, OptimizeConfig
from skillgate_ai.optimize.ladder_config import LadderRung
from skillgate_ai.optimize.models import normalize_model_id
from skillgate_ai.optimize.prices import (
    JUDGE1_CALL_USD,
    LEGACY_JUDGE2_CALL_USD,
    AgentPricing,
    PricingSource,
    second_judge_call_usd,
    usage_cost_usd,
)
from skillgate_ai.usage.model import LOCAL_COST_LABEL, SUBSCRIPTION_COST_LABEL

Kind = Literal["agent_run", "judge", "second_judge", "optimizer_turn", "variant"]

OPTIMIZER_TURN_USD: dict[str, float] = {
    "fable": 1.30,
    "opus": 0.52,
    "sonnet": 0.26,
    "haiku": 0.013,
}
UNKNOWN_TURN_USD = 0.52


def optimizer_turn_usd(model: str | None) -> float:
    name = normalize_model_id(model or "")
    for family, usd in OPTIMIZER_TURN_USD.items():
        if family in name:
            return usd
    return UNKNOWN_TURN_USD


@dataclass(frozen=True)
class LedgerEntry:
    kind: Kind
    usd: float
    tokens: int
    estimated: bool
    label: str


@dataclass(frozen=True)
class SpendEstimate:
    runs: int
    minimum_usd: float
    expected_usd: float
    worst_usd: float
    minimum_tokens: int
    expected_tokens: int
    per_run_usd: float
    per_run_source: PricingSource
    counts: Mapping[str, int]
    breakdown_usd: Mapping[str, float]
    final_reserve_usd: float
    final_reserve_tokens: int
    agent_pricing: AgentPricing | None = None
    ladder: tuple[Mapping[str, object], ...] = ()
    judge2_call_usd: float = LEGACY_JUDGE2_CALL_USD


@dataclass(frozen=True)
class RunsPlan:
    requested: int
    effective: int
    explicit: bool
    reduced_for_budget: bool
    tried: tuple[tuple[int, float], ...]


@dataclass(frozen=True)
class PlanCounts:
    T: int
    H: int
    F: int
    Ft: int
    Af: int
    S: int
    agent_mode: bool


class BudgetStop(Exception):
    pass


_KIND_EST_USD: dict[Kind, float] = {
    "agent_run": 0.0,
    "judge": JUDGE1_CALL_USD,
    "second_judge": LEGACY_JUDGE2_CALL_USD,
    "optimizer_turn": UNKNOWN_TURN_USD,
    "variant": 0.00045,
}


class SpendLedger:
    def __init__(
        self, *, cap_usd: float | None, cap_tokens: int | None, plan: SpendEstimate
    ) -> None:
        self.cap_usd = cap_usd
        self.cap_tokens = cap_tokens
        self.plan = plan
        self._spent_usd = 0.0
        self._spent_tokens = 0
        self._reserve_usd = 0.0
        self._reserve_tokens = 0
        self._by_kind: dict[str, float] = {k: 0.0 for k in _KIND_EST_USD}

    def reserve(self, usd: float, tokens: int) -> None:
        self._reserve_usd = usd
        self._reserve_tokens = tokens

    def release_reserve(self) -> None:
        self._reserve_usd = 0.0
        self._reserve_tokens = 0

    def _est(
        self,
        kind: Kind,
        *,
        optimizer_model: str | None = None,
        agent_run_usd: float | None = None,
    ) -> float:
        if kind == "agent_run":
            base = agent_run_usd if agent_run_usd is not None else self.plan.per_run_usd
            return base + _KIND_EST_USD["judge"]
        if kind == "optimizer_turn" and optimizer_model:
            return optimizer_turn_usd(optimizer_model)
        if kind == "second_judge":
            return self.plan.judge2_call_usd
        return _KIND_EST_USD.get(kind, 0.0)

    def check(
        self,
        kind: Kind,
        *,
        optimizer_model: str | None = None,
        agent_run_usd: float | None = None,
    ) -> None:
        est = self._est(kind, optimizer_model=optimizer_model, agent_run_usd=agent_run_usd)
        if self.cap_usd is not None and self._spent_usd + self._reserve_usd + est > self.cap_usd:
            raise BudgetStop()
        if (
            self.cap_tokens is not None
            and self._spent_tokens + self._reserve_tokens >= self.cap_tokens
        ):
            raise BudgetStop()

    def charge(self, entry: LedgerEntry) -> None:
        self._spent_usd += entry.usd
        self._spent_tokens += entry.tokens
        self._by_kind[entry.kind] = self._by_kind.get(entry.kind, 0.0) + entry.usd

    def by_kind(self) -> dict[str, float]:
        return dict(self._by_kind)

    @property
    def spent_usd(self) -> float:
        return self._spent_usd

    @property
    def spent_tokens(self) -> int:
        return self._spent_tokens

    @property
    def reserve_usd(self) -> float:
        return self._reserve_usd

    def to_dict(self) -> dict[str, object]:
        return {
            "spent_usd": self.spent_usd,
            "spent_tokens": self.spent_tokens,
            "by_kind": self.by_kind(),
        }


def _ladder_cost_label(pricing: AgentPricing) -> str:
    if pricing.source == "local":
        return LOCAL_COST_LABEL
    if pricing.source == "subscription":
        return SUBSCRIPTION_COST_LABEL
    return f"${pricing.per_run_usd:.4f}/run"


def _reference_label(cfg: OptimizeConfig, pricing: AgentPricing | None) -> str:
    harness = cfg.harness or (pricing.harness if pricing else "")
    model = cfg.agent_model or (pricing.model if pricing else "")
    return f"{harness}:{model}" if harness else str(model)


def _ladder_estimate_extra(
    cfg: OptimizeConfig,
    counts: PlanCounts,
    *,
    runs: int,
    reference_usd: float,
    ladder_pricing: Sequence[tuple[LadderRung, AgentPricing]],
    reference_pricing: AgentPricing | None,
    c_j2: float,
) -> tuple[float, dict[str, float], dict[str, int], tuple[Mapping[str, object], ...]]:
    if cfg.goal != "ladder" or not ladder_pricing:
        return 0.0, {}, {}, ()
    n = runs
    t, h = counts.T, counts.H
    f, ft = counts.F, counts.Ft
    v = f if counts.agent_mode else 0
    c_j1 = JUDGE1_CALL_USD
    ref_label = _reference_label(cfg, reference_pricing)
    fresh_runs = n * h
    fresh_usd = fresh_runs * (reference_usd + c_j1 + c_j2)
    ladder_usd = 0.0
    ladder_agent_runs = 0
    rows: list[Mapping[str, object]] = []
    for rung, pricing in ladder_pricing:
        if rung.label == ref_label:
            continue
        rung_runs = n * (t + h) + n * h
        rung_usd = rung_runs * (pricing.per_run_usd + c_j1) + 2 * n * h * c_j2
        ladder_usd += rung_usd
        ladder_agent_runs += rung_runs
        rows.append(
            {
                "rung": rung.label,
                "harness": rung.harness or cfg.harness,
                "model": rung.model,
                "per_run_usd": pricing.per_run_usd,
                "source": pricing.source,
                "cost_label": _ladder_cost_label(pricing),
                "agent_runs": rung_runs,
                "usd": round(rung_usd, 4),
            }
        )
    refix_usd = 0.0
    if cfg.refix_per_rung:
        k_turn = cfg.turns_per_round if counts.agent_mode else 0
        turn = optimizer_turn_usd(cfg.optimizer.model)
        per_round = n * (t + v) + n * ft + n * h
        n_f = 1 if cfg.adaptive_repeats and n > 1 else n
        final = 2 * n_f * counts.Af
        for rung, pricing in ladder_pricing:
            if rung.label == ref_label:
                continue
            refix_usd += per_round * (pricing.per_run_usd + c_j1) + k_turn * turn
            refix_usd += final * (reference_usd + c_j1) + 2 * final * c_j2
    extra = fresh_usd + ladder_usd + refix_usd
    breakdown = {
        "fresh_rerun": round(fresh_usd, 4),
        "ladder_rungs": round(ladder_usd, 4),
        "refix": round(refix_usd, 4),
    }
    counts_add = {"fresh_agent_runs": fresh_runs, "ladder_agent_runs": ladder_agent_runs}
    return extra, breakdown, counts_add, tuple(rows)


def plan_counts(
    split: SplitResult,
    *,
    goal: Goal,
    n_sibling_guards: int,
    agent_mode: bool,
) -> PlanCounts:
    T = len(split.train)
    H = len(split.held_out)
    F = len({r.family for r in split.train}) or T
    train_traps = sum(1 for r in split.train if r.role == "trap")
    Ft = train_traps if goal != "cost" else F
    Af = F
    S = n_sibling_guards
    return PlanCounts(T=T, H=H, F=F, Ft=Ft, Af=Af, S=S, agent_mode=agent_mode)


def estimate_plan(
    cfg: OptimizeConfig,
    counts: PlanCounts,
    *,
    runs: int,
    per_run_usd: float,
    per_run_source: PricingSource,
    agent_mode: bool | None = None,
    turn_usd: float | None = None,
    agent_pricing: AgentPricing | None = None,
    ladder_pricing: Sequence[tuple[LadderRung, AgentPricing]] = (),
    reference_pricing: AgentPricing | None = None,
) -> SpendEstimate:
    agent_mode = counts.agent_mode if agent_mode is None else agent_mode
    R_min = 1
    N = runs
    T, H, F, Ft, Af, S = counts.T, counts.H, counts.F, counts.Ft, counts.Af, counts.S
    V = F if agent_mode else 0
    n_f = 1 if cfg.adaptive_repeats and N > 1 else N
    K = cfg.turns_per_round if agent_mode else 0
    baseline = N * (T + H)
    per_round = N * (T + V) + N * Ft + N * H
    final = 2 * n_f * Af + 2 * n_f * S
    agent_runs = baseline + R_min * per_round + final
    judge1 = agent_runs
    judge2 = N * H + R_min * N * H + 2 * n_f * Af + 2 * n_f * S
    turns = R_min * K
    variants = R_min * (F + 3) if agent_mode else 0
    c_run = per_run_usd
    c_j1 = JUDGE1_CALL_USD
    c_j2 = second_judge_call_usd(cfg.held_out_judge)
    if turn_usd is None:
        turn_usd = optimizer_turn_usd(cfg.optimizer.model)
    c_turn = turn_usd
    c_para = 0.0
    ladder_extra, ladder_bd, ladder_counts, ladder_rows = _ladder_estimate_extra(
        cfg,
        counts,
        runs=N,
        reference_usd=c_run,
        ladder_pricing=ladder_pricing,
        reference_pricing=reference_pricing or agent_pricing,
        c_j2=c_j2,
    )
    minimum_usd = (
        agent_runs * c_run
        + judge1 * c_j1
        + judge2 * c_j2
        + turns * c_turn
        + variants * c_para
        + ladder_extra
    )
    final_reserve = final * (c_run + c_j1) + (2 * n_f * Af + 2 * n_f * S) * c_j2
    breakdown = {
        "agent_runs": agent_runs * c_run,
        "judge1": judge1 * c_j1,
        "judge2": judge2 * c_j2,
        "turns": turns * c_turn,
        "variants": variants * c_para,
        **ladder_bd,
    }
    counts_out = {
        "agent_runs": agent_runs,
        "judge1": judge1,
        "judge2": judge2,
        "turns": turns,
        "variants": variants,
    }
    counts_out.update(ladder_counts)
    tok = int((agent_runs + judge1 + judge2 + turns + variants) * 50_000)
    return SpendEstimate(
        runs=N,
        minimum_usd=round(minimum_usd, 4),
        expected_usd=round(minimum_usd * 1.5, 4),
        worst_usd=round(minimum_usd * 2.5, 4),
        minimum_tokens=tok,
        expected_tokens=tok * 2,
        per_run_usd=c_run,
        per_run_source=per_run_source,
        counts=counts_out,
        breakdown_usd=breakdown,
        final_reserve_usd=final_reserve,
        final_reserve_tokens=int(final_reserve * 10_000),
        agent_pricing=agent_pricing,
        ladder=ladder_rows,
        judge2_call_usd=c_j2,
    )


def fit_runs(
    cfg: OptimizeConfig,
    counts: PlanCounts,
    *,
    per_run_usd: float,
    per_run_source: PricingSource,
    agent_mode: bool,
    agent_pricing: AgentPricing | None = None,
    ladder_pricing: Sequence[tuple[LadderRung, AgentPricing]] = (),
    reference_pricing: AgentPricing | None = None,
) -> tuple[RunsPlan, SpendEstimate]:
    turn = optimizer_turn_usd(cfg.optimizer.model)
    tried: list[tuple[int, float]] = []
    effective = 0
    est: SpendEstimate | None = None
    for n in range(cfg.runs, 0, -1):
        est = estimate_plan(
            cfg,
            counts,
            runs=n,
            per_run_usd=per_run_usd,
            per_run_source=per_run_source,
            agent_mode=agent_mode,
            turn_usd=turn,
            agent_pricing=agent_pricing,
            ladder_pricing=ladder_pricing,
            reference_pricing=reference_pricing,
        )
        tried.append((n, est.minimum_usd))
        usd_ok = cfg.budget_usd is None or est.minimum_usd <= cfg.budget_usd
        tok_ok = cfg.budget_tokens is None or est.minimum_tokens <= cfg.budget_tokens
        if usd_ok and tok_ok:
            effective = n
            break
    if est is None:
        raise SkillGateError("No runs plan.", exit_code=2)
    if effective < 1:
        need = tried[-1][1] if tried else est.minimum_usd
        if cfg.budget_usd is not None and need > cfg.budget_usd:
            cap = cfg.budget_usd
            raise SkillGateError(
                f"This run needs at least ${need:.2f} even at 1 run per check; "
                f"the cap is ${cap:.2f}.",
                hint="Raise --budget, use --candidate, or choose a cheaper --agent-model.",
                exit_code=2,
            )
        if cfg.budget_tokens is not None and est.minimum_tokens > cfg.budget_tokens:
            raise SkillGateError(
                f"This run needs at least {est.minimum_tokens} tokens even at 1 run per check; "
                f"the cap is {cfg.budget_tokens}.",
                exit_code=2,
            )
        cap_usd = cfg.budget_usd or 0.0
        raise SkillGateError(
            f"This run needs at least ${need:.2f} even at 1 run per check; "
            f"the cap is ${cap_usd:.2f}.",
            hint="Raise --budget, use --candidate, or choose a cheaper --agent-model.",
            exit_code=2,
        )
    reduced = effective < cfg.runs
    plan = RunsPlan(
        requested=cfg.runs,
        effective=effective,
        explicit=cfg.runs_explicit,
        reduced_for_budget=reduced,
        tried=tuple(tried),
    )
    return plan, estimate_plan(
        cfg,
        counts,
        runs=effective,
        per_run_usd=per_run_usd,
        per_run_source=per_run_source,
        agent_mode=agent_mode,
        turn_usd=turn,
        agent_pricing=agent_pricing,
        ladder_pricing=ladder_pricing,
        reference_pricing=reference_pricing,
    )


def per_run_from_history(pack, model: str | None, *, subscription: bool = False) -> float | None:
    if subscription:
        return None
    rows = load_history(pack, limit=50)
    costs = []
    for row in rows:
        rep = row.get("report") or {}
        for task in rep.get("tasks") or []:
            u = task.get("usage") or {}
            if u.get("cost_usd") is not None:
                costs.append(float(u["cost_usd"]))
    if not costs:
        return None
    costs.sort()
    return costs[len(costs) // 2]


def per_run_price(model: str | None) -> tuple[float, str]:
    from skillgate_ai.optimize.prices import DEFAULT_RUN_PROFILE

    usd, est = usage_cost_usd(model, DEFAULT_RUN_PROFILE)
    return usd, "fallback" if est else "price_table"
