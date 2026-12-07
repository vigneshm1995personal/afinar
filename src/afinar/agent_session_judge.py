"""Score via signed-in Claude Code CLI (``claude -p``)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from skillgate_ai.judge import judge_stamp
from skillgate_ai.judge_bank import (
    CHECK_CELL_ORDER,
    OUTCOME_QUESTIONS,
    SOFT_CELL_ORDER,
    outcome_verdict,
)
from skillgate_ai.judge_openai.payload import _normalize_answers
from skillgate_ai.judge_spec import builtin_spec

RunCli = Callable[[list[str], float], tuple[int, str, str]]

DEFAULT_TIMEOUT_SEC = 120.0


def _default_runner(argv: list[str], timeout_sec: float) -> tuple[int, str, str]:
    # S603: argv is only ever ``claude`` plus fixed judge flags
    proc = subprocess.run(  # noqa: S603
        argv,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _build_prompt(goal: str, transcript_tail: str, artifacts: Sequence[Mapping[str, Any]]) -> str:
    payload = {
        "task": goal,
        "transcript_tail": transcript_tail[-8000:],
        "artifacts": list(artifacts)[:20],
        "questions": {key: OUTCOME_QUESTIONS[key]["criteria"] for key in CHECK_CELL_ORDER},
        "output_schema": {
            "answers": {
                key: {"choice": "<one allowed label>", "reason": "<short>"}
                for key in CHECK_CELL_ORDER
            }
        },
    }
    return (
        "You are scoring an agent skill check. Respond with JSON only, no markdown.\n"
        + json.dumps(payload, ensure_ascii=True, indent=2)
    )


def _unwrap_cli_json(stdout: str) -> dict[str, object]:
    text = stdout.strip()
    if not text:
        raise ValueError("empty stdout")
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in stdout")
    blob = json.loads(text[start : end + 1])
    if not isinstance(blob, dict):
        raise ValueError("expected JSON object")
    inner = blob.get("result")
    if isinstance(inner, str) and inner.strip():
        try:
            nested = json.loads(inner)
        except json.JSONDecodeError:
            nested = None
        if isinstance(nested, dict):
            return nested
    if isinstance(inner, dict):
        return inner
    return blob


def _parse_verdict(stdout: str, judge: AgentSessionJudge) -> dict[str, Any]:
    blob = _unwrap_cli_json(stdout)
    answers = blob.get("answers") if isinstance(blob, dict) else None
    if not isinstance(answers, Mapping):
        raise ValueError("missing answers mapping")
    normalized = _normalize_answers(answers, include_path=False, spec=builtin_spec())
    passed, reasons = outcome_verdict(normalized)
    stamp = judge_stamp(judge)
    cells = {
        key: {
            "label": OUTCOME_QUESTIONS[key]["instructions"],
            "choice": normalized.get(key, {}).get("choice"),
            "reason": normalized.get(key, {}).get("reason"),
        }
        for key in CHECK_CELL_ORDER
    }
    return {
        **stamp,
        "provider": "agent",
        "backend": "agent",
        "display_name": "Agent",
        "status": "completed",
        "passed": passed,
        "reasons": reasons,
        "why": reasons[0] if reasons else None,
        "answers": normalized,
        "cells": cells,
        "warnings": [],
        "questions": {key: OUTCOME_QUESTIONS[key] for key in CHECK_CELL_ORDER},
        "soft_questions": {key: {} for key in SOFT_CELL_ORDER},
    }


class AgentSessionJudge:
    """Uses the signed-in agent subscription; no separate decision-model key."""

    name = "agent"

    def __init__(
        self,
        harness_kind: str = "",
        *,
        cli_bin: str = "claude",
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        runner: RunCli | None = None,
    ) -> None:
        self.harness_kind = harness_kind
        self._cli_bin = cli_bin
        self._timeout_sec = timeout_sec
        self._runner = runner or _default_runner

    def judge(
        self,
        goal: str,
        artifacts: list[dict[str, Any]],
        transcript_tail: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del kwargs
        prompt = _build_prompt(goal, transcript_tail, artifacts)
        argv = [self._cli_bin, "-p", "--output-format", "json", prompt]
        try:
            code, stdout, stderr = self._runner(argv, self._timeout_sec)
        except subprocess.TimeoutExpired:
            return {
                **judge_stamp(self),
                "provider": "agent",
                "backend": "agent",
                "status": "error",
                "passed": None,
                "reason": "Agent scoring timed out.",
                "cells": [],
            }
        if code != 0:
            detail = (stderr or stdout).strip()[:500]
            return {
                **judge_stamp(self),
                "provider": "agent",
                "backend": "agent",
                "status": "error",
                "passed": None,
                "reason": detail or "Agent scoring failed.",
                "cells": [],
            }
        try:
            return _parse_verdict(stdout, self)
        except (json.JSONDecodeError, ValueError) as exc:
            return {
                **judge_stamp(self),
                "provider": "agent",
                "backend": "agent",
                "status": "error",
                "passed": None,
                "reason": f"Could not parse agent verdict: {exc}",
                "cells": [],
            }

    def explain_fail(
        self,
        reasons: list[str],
        *,
        judged: Mapping[str, Any] | None = None,
        check: str = "",
        transcript_tail: str = "",
        expected_output: Any = None,
        actual_output: Any = None,
    ) -> str | None:
        del reasons, judged, check, transcript_tail, expected_output, actual_output
        return None
