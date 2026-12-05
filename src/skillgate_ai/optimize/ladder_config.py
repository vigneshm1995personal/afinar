"""Ladder rung parsing for optimize config."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from skillgate_ai.errors import SkillGateError
from skillgate_ai.harness.base import LIVE_HARNESS_NAMES

RUNG_HARNESSES = frozenset(LIVE_HARNESS_NAMES) | {"local"}


@dataclass(frozen=True)
class LadderRung:
    harness: str | None
    model: str
    raw: str

    @property
    def label(self) -> str:
        return f"{self.harness}:{self.model}" if self.harness else self.model


def parse_ladder_rung(raw: str) -> LadderRung:
    text = (raw or "").strip()
    if not text:
        raise SkillGateError("Empty ladder rung.", exit_code=2)
    if ":" in text:
        harness_s, model = text.split(":", 1)
        harness_key = harness_s.strip().lower()
        if harness_key in RUNG_HARNESSES:
            harness = harness_key
            if harness == "claude-code":
                harness = "claude"
            elif harness == "local":
                harness = "ollama"
            return LadderRung(harness=harness, model=model.strip(), raw=text)
    return LadderRung(harness=None, model=text, raw=text)


def parse_ladder_rungs(raw_entries: Sequence[str], *, goal: str) -> tuple[LadderRung, ...]:
    seen: set[str] = set()
    rungs: list[LadderRung] = []
    for entry in raw_entries:
        text = (entry or "").strip()
        if not text:
            continue
        try:
            rung = parse_ladder_rung(text)
        except SkillGateError:
            if goal == "ladder":
                raise
            rung = LadderRung(harness=None, model=text, raw=text)
        label = rung.label
        if label in seen:
            raise SkillGateError(f"Duplicate ladder rung: {label}", exit_code=2)
        seen.add(label)
        rungs.append(rung)
    return tuple(rungs)
