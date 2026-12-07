"""Fakes for optimize unit tests (no network)."""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass, field
from typing import Any

import yaml

from skillgate_ai.errors import WORKSPACE_ESCAPE_MESSAGE
from skillgate_ai.gate import CheckResult
from skillgate_ai.optimize.clef_grade import ClefVerdict


def jev_result(
    passed: bool,
    conf: float | Mapping[str, float],
    *,
    reason: str = "r",
    cost: float = 0.02,
    tokens: int = 1500,
) -> dict[str, Any]:
    pass_choices = {
        "task_completion": "fully completed",
        "correctness": "correct",
        "instruction_adherence": "fully followed",
        "evidence_action_validity": "fully supported",
        "result_quality": "clear and complete",
    }
    fail_choice = "not met"
    answers: dict[str, Any] = {}
    for key, choice in pass_choices.items():
        if key == "correctness" and not passed:
            choice = fail_choice
        c_conf = float(conf.get(key, 0.5)) if isinstance(conf, Mapping) else float(conf)
        answers[key] = {"choice": choice, "confidence": c_conf, "reason": reason}
    return {
        "report": {
            "tasks": [
                {
                    "passed": passed,
                    "judge": {
                        "status": "completed",
                        "passed": passed,
                        "answers": answers,
                        "reasons": [reason],
                    },
                    "usage": {
                        "tokens_in": tokens // 2,
                        "tokens_out": tokens // 2,
                        "tokens_total": tokens,
                        "cost_usd": cost,
                    },
                }
            ]
        },
        "exit_code": 0 if passed else 1,
    }


def pass_with_reasoning_judge(*, cost: float = 0.02, tokens: int = 1500) -> dict[str, Any]:
    out = pass_result(cost=cost, tokens=tokens)
    task = out["report"]["tasks"][0]
    judge = dict(task.get("judge") or {})
    judge["questions"] = {"reasoning_1": {}}
    task["judge"] = judge
    return out


def reasoning_question_fail_result(*, cost: float = 0.02, tokens: int = 1500) -> dict[str, Any]:
    """Task still passes; reasoning_1 failed per judge blob (Clef may still grade)."""
    out = pass_result(cost=cost, tokens=tokens)
    task = out["report"]["tasks"][0]
    task["passed"] = True
    judge = dict(task.get("judge") or {})
    judge["passed"] = True
    judge["questions"] = {"reasoning_1": {}}
    judge["extra_failure_ids"] = {"reasoning_1": "no read"}
    task["judge"] = judge
    return out


def pass_result(*, cost: float = 0.02, tokens: int = 1500) -> dict[str, Any]:
    return {
        "report": {
            "tasks": [
                {
                    "passed": True,
                    "judge": {"status": "completed", "passed": True, "reasons": ["r"]},
                    "usage": {
                        "tokens_in": tokens // 2,
                        "tokens_out": tokens // 2,
                        "tokens_total": tokens,
                        "cost_usd": cost,
                    },
                }
            ]
        },
        "exit_code": 0,
    }


def fail_result(*, cost: float = 0.02, tokens: int = 1500) -> dict[str, Any]:
    return {
        "report": {
            "tasks": [
                {
                    "passed": False,
                    "judge": {"status": "completed", "passed": False, "reasons": ["r"]},
                    "usage": {
                        "tokens_in": tokens // 2,
                        "tokens_out": tokens // 2,
                        "tokens_total": tokens,
                        "cost_usd": cost,
                    },
                }
            ]
        },
        "exit_code": 1,
    }


def escape_result() -> dict[str, Any]:
    return {
        "report": None,
        "exit_code": 2,
        "error": {
            "escaped_paths": ["/outside"],
            "escaped_path_count": 1,
            "message": WORKSPACE_ESCAPE_MESSAGE,
        },
    }


def skill_sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _default_result(*, exit_code: int = 0, cost: float = 0.02) -> CheckResult:
    report: dict[str, Any] = {
        "tasks": [
            {
                "usage": {
                    "tokens_in": 1000,
                    "tokens_out": 500,
                    "tokens_total": 1500,
                    "cost_usd": cost,
                }
            }
        ]
    }
    return CheckResult(report=report, exit_code=exit_code)  # type: ignore[arg-type]


@dataclass
class FakeRunner:
    script: dict[tuple[object, ...], int | dict[str, Any]] = field(default_factory=dict)
    model_script: dict[tuple[str, str, int | str], int | dict[str, Any]] = field(
        default_factory=dict
    )
    model_sha_script: dict[tuple[str, str, str], int | dict[str, Any]] = field(default_factory=dict)
    default_exit: int = 0
    calls: int = 0
    seen: list[tuple[str, str, int]] = field(default_factory=list)
    models_seen: list[tuple[str | None, str | None]] = field(default_factory=list)
    run_index_by_case: dict[tuple[str, str], int] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    delay_sec: float = 0.0
    in_flight: int = 0
    max_in_flight: int = 0
    roots_seen: list[str] = field(default_factory=list)
    concurrency_limit: int = 0
    _concurrency_sem: threading.Semaphore | None = field(default=None, repr=False)
    wave_barrier: threading.Barrier | None = field(default=None, repr=False)

    def _sem(self) -> threading.Semaphore | None:
        if self.concurrency_limit < 1:
            return None
        if self._concurrency_sem is None:
            object.__setattr__(
                self,
                "_concurrency_sem",
                threading.Semaphore(self.concurrency_limit),
            )
        return self._concurrency_sem

    def __call__(self, pack, **kwargs):
        sem = self._sem()
        if sem is not None:
            sem.acquire()
        try:
            with self.lock:
                self.in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.in_flight)
            if self.delay_sec:
                time.sleep(self.delay_sec)
            barrier = self.wave_barrier
            if barrier is not None:
                barrier.wait(timeout=10)
            harness = kwargs.get("harness")
            model = kwargs.get("model")
            root = kwargs.get("root")
            if root is not None:
                with self.lock:
                    self.roots_seen.append(str(root))
            with self.lock:
                self.models_seen.append((harness, model))
                self.calls += 1
                skill_path = pack / "SKILL.md"
                text = skill_path.read_text(encoding="utf-8") if skill_path.is_file() else ""
                sha = skill_sha(text)
                case_id = ""
                cases_path = pack / "evals" / "cases.yaml"
                if cases_path.is_file():
                    data = yaml.safe_load(cases_path.read_text(encoding="utf-8")) or {}
                    cases = data.get("cases") or []
                    if cases:
                        case_id = str(cases[0].get("id", ""))
                ri_key = (sha, case_id)
                run_index = self.run_index_by_case.get(ri_key, 0)
                self.run_index_by_case[ri_key] = run_index + 1
                key = (sha, case_id, run_index)
                self.seen.append(key)
                raw: int | dict[str, Any] | None = None
                if self.model_sha_script:
                    mkey = f"{harness}:{model}" if harness else str(model or "")
                    for mk in (
                        (mkey, sha, case_id),
                        (mkey, sha, "*"),
                        (str(model or ""), sha, case_id),
                        (str(model or ""), sha, "*"),
                    ):
                        raw = self.model_sha_script.get(mk)
                        if raw is not None:
                            break
                if raw is None and self.model_script:
                    mkey = f"{harness}:{model}" if harness else str(model or "")
                    mkeys = (mkey, str(model or "")) if model and mkey != str(model) else (mkey,)
                    for mkey_try in mkeys:
                        for mk in (
                            (mkey_try, case_id, run_index),
                            (mkey_try, case_id, "*"),
                            (mkey_try, "*", run_index),
                            (mkey_try, "*", "*"),
                        ):
                            raw = self.model_script.get(mk)
                            if raw is not None:
                                break
                        if raw is not None:
                            break
                if raw is None:
                    keys: list[tuple[object, ...]] = [
                        (sha, case_id, run_index),
                        (sha, case_id, 0),
                    ]
                    if run_index > 0:
                        keys.extend([("*", case_id, 0), ("*", case_id, run_index)])
                    else:
                        keys.append(("*", case_id, run_index))
                    keys.append((sha, case_id, "*"))
                    keys.append(("*", case_id, "*"))
                    for k in keys:
                        raw = self.script.get(k)
                        if raw is not None:
                            break
        finally:
            with self.lock:
                self.in_flight -= 1
            if sem is not None:
                sem.release()
        if raw is None:
            return _default_result(exit_code=self.default_exit)
        if isinstance(raw, dict):
            return CheckResult(
                report=raw.get("report"),
                exit_code=int(raw.get("exit_code", 0)),
                error=raw.get("error"),
            )
        return _default_result(exit_code=int(raw))


@dataclass
class FakeClefGrader:
    script: Mapping[tuple[str, int], bool | str] | None = None
    usd: float = 0.0
    tokens: int = 0
    reasoning: tuple[Mapping[str, object], ...] = ()
    calls: list[tuple[str, int, str | None]] = field(default_factory=list)

    def probe(self) -> None:
        return

    def grade(self, rec, run) -> ClefVerdict:
        self.calls.append((rec.id, run.run_index, run.model))
        script: MutableMapping[tuple[str, int], bool | str] = dict(self.script or {})
        outcome = script.get((rec.id, run.run_index), True)
        if outcome is True:
            return ClefVerdict(True, False, "ok", self.usd, self.tokens, reasoning=self.reasoning)
        if outcome is False:
            return ClefVerdict(
                False, False, "clef says no", self.usd, self.tokens, reasoning=self.reasoning
            )
        return ClefVerdict(False, True, "boom", self.usd, self.tokens, reasoning=self.reasoning)


class FakeOptimizerAgent:
    def __init__(self, script: list[str] | None = None) -> None:
        self.script = list(script or [])
        self.calls = 0
        self.prompts: list[str] = []

    def turn(self, prompt: str) -> tuple[str, str]:
        self.prompts.append(prompt)
        self.calls += 1
        text = self.script.pop(0) if self.script else "no edit"
        return text, ""


@dataclass
class FakeCliRunner:
    responses: dict[str, tuple[int, str, str]] = field(default_factory=dict)
    calls: list[list[str]] = field(default_factory=list)

    def __call__(self, argv: list[str], timeout: float) -> tuple[int, str, str]:
        del timeout
        self.calls.append(list(argv))
        key = argv[0] if argv else ""
        sub = " ".join(argv[:3])
        if sub in self.responses:
            return self.responses[sub]
        if key in self.responses:
            return self.responses[key]
        return 0, '{"passed": true, "reason": "ok"}', ""
