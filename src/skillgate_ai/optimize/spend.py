"""Budget cap and spend tracking for skillgate optimize."""

from __future__ import annotations

from dataclasses import dataclass


class BudgetStop(Exception):
    pass


@dataclass
class Spend:
    cap_usd: float
    agent_usd: float = 0.0
    optimizer_usd: float = 0.0
    clef_usd: float = 0.0
    tokens: int = 0

    @property
    def spent_usd(self) -> float:
        return self.agent_usd + self.optimizer_usd + self.clef_usd

    def check(self) -> None:
        if self.spent_usd >= self.cap_usd:
            raise BudgetStop("budget")

    def charge_agent(self, usd: float, tokens: int) -> None:
        self.agent_usd += usd
        self.tokens += tokens

    def charge_optimizer(self, usd: float, tokens: int) -> None:
        self.optimizer_usd += usd
        self.tokens += tokens

    def charge_clef(self, usd: float, tokens: int) -> None:
        self.clef_usd += usd
        self.tokens += tokens

    def to_dict(self) -> dict[str, object]:
        return {
            "cap_usd": self.cap_usd,
            "spent_usd": self.spent_usd,
            "agent_usd": self.agent_usd,
            "optimizer_usd": self.optimizer_usd,
            "clef_usd": self.clef_usd,
            "tokens": self.tokens,
        }
