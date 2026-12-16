"""Test-suite asks answered from recorded test-command exit codes."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from afinar.span_facts.asks import _predicate

_SUITE_ASK = re.compile(
    r"\b(?:all\s+)?tests?\s+(?:all\s+)?(?:pass|passes|passed|passing|are\s+passing|"
    r"are\s+green|is\s+green|green)\b|"
    r"\b(?:test\s+)?suite\s+(?:is\s+|was\s+|stays\s+|ends\s+)?"
    r"(?:green|passing|passes|passed)\b|"
    r"\bsuite[- ]green\b",
    re.IGNORECASE,
)
_SUITE_SKIP = re.compile(
    r"\b(?:claim|claims|claimed|say|says|said|report|reports|reported|state|states|"
    r"stated|mention|mentions|mentioned|reply|replies|message|summary|wording|banned|"
    r"forbidden|must\s+include|without|not|never|unless|"
    r"don['’]t|doesn['’]t|didn['’]t|isn['’]t|wasn['’]t)\b",
    re.IGNORECASE,
)
_RUNNER = re.compile(
    r"\b(?:pytest|py\.test|unittest|npm\s+(?:run\s+)?test|go\s+test|cargo\s+test)\b",
    re.IGNORECASE,
)
_EXIT_INT = re.compile(r"^-?\d+$")


def command_runs_of(trajectory: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    """Command runs recorded on the judge trajectory (judge_context.build_agent_trajectory)."""
    if not isinstance(trajectory, Mapping):
        return []
    raw = trajectory.get("command_runs")
    if not isinstance(raw, list):
        return []
    return [row for row in raw if isinstance(row, Mapping)]


def _exit_code(raw: object) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and _EXIT_INT.match(raw.strip()):
        return int(raw.strip())
    return None


def compute_suite_green_fact(
    ask: str,
    command_runs: Sequence[Mapping[str, Any]] | None,
) -> Mapping[str, Any] | None:
    """Yes when the last test-runner command exited 0, No when non-zero, else None."""
    text = ask or ""
    if not _SUITE_ASK.search(text) or _SUITE_SKIP.search(text):
        return None
    last: int | None = None
    for run in command_runs or []:
        if not isinstance(run, Mapping):
            continue
        if not _RUNNER.search(str(run.get("command") or "")):
            continue
        code = _exit_code(run.get("exit_code"))
        if code is None:
            continue
        last = code
    if last is None:
        return None
    return _predicate(last == 0, source="log", reason=f"test command exit {last}")
