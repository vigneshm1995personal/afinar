"""Fakes for optimize unit tests (no network)."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import yaml

from skillgate_ai.gate import CheckResult
from skillgate_ai.optimize.second_judge import SecondVerdict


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
    """Scripted runner: key (candidate_sha, case_id, run_index) -> exit_code or dict."""

    script: dict[tuple[object, ...], int | dict[str, Any]] = field(default_factory=dict)
    model_script: dict[tuple[str, str, int | str], int | dict[str, Any]] = field(
        default_factory=dict
    )
    default_exit: int = 0
    calls: int = 0
    seen: list[tuple[str, str, int]] = field(default_factory=list)
    models_seen: list[tuple[str | None, str | None]] = field(default_factory=list)

    run_index_by_case: dict[tuple[str, str], int] = field(default_factory=dict)

    def __call__(self, pack, **kwargs):
        harness = kwargs.get("harness")
        model = kwargs.get("model")
        self.models_seen.append((harness, model))
        self.calls += 1
        skill_path = pack / "SKILL.md"
        text = skill_path.read_text(encoding="utf-8") if skill_path.is_file() else ""
        sha = hashlib.sha256(text.encode()).hexdigest()[:16]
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
        raw = None
        if self.model_script:
            mkey = f"{harness}:{model}" if harness else str(model or "")
            for mk in (
                (mkey, case_id, run_index),
                (mkey, case_id, "*"),
                (mkey, "*", run_index),
                (mkey, "*", "*"),
            ):
                raw = self.model_script.get(mk)
                if raw is not None:
                    break
        if raw is None:
            raw = self.script.get(key)
        if raw is None:
            raw = self.script.get(("*", case_id, run_index))
        if raw is None:
            raw = self.script.get((sha, case_id, "*"))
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
class FakeSecondJudge:
    model_id: str = "fake"
    auth_fail: bool = False
    fail_ids: frozenset[str] = frozenset()
    disagree_ids: frozenset[str] = frozenset()
    fail_pairs: frozenset[tuple[str, str | None]] = frozenset()
    calls: int = 0
    probe_args: list[str] = field(default_factory=list)

    def probe(self) -> None:
        if self.auth_fail:
            from skillgate_ai.optimize.second_judge import JudgeAuthError

            raise JudgeAuthError("run cursor-agent login", exit_code=2)

    def verdict(self, rec, run) -> SecondVerdict:
        self.calls += 1
        if (rec.id, run.model) in self.fail_pairs or (rec.id, None) in self.fail_pairs:
            return SecondVerdict(False, "fail", False, 0.02, 100, False)
        if rec.id in self.disagree_ids:
            return SecondVerdict(False, "disagree", False, 0.02, 100, False)
        if rec.id in self.fail_ids:
            return SecondVerdict(False, "fail", False, 0.02, 100, False)
        return SecondVerdict(True, "ok", False, 0.02, 100, False)


class FakeOptimizerAgent:
    def __init__(self, script: list[str] | None = None) -> None:
        self.script = list(script or [])
        self.calls = 0
        self.prompts: list[str] = []

    def turn(self, prompt: str) -> tuple[str, str]:
        self.prompts.append(prompt)
        self.calls += 1
        text = self.script.pop(0) if self.script else '{"action":"stop","reason":"done"}'
        return text, ""


@dataclass
class FakeCliRunner:
    """Capture argv for optimize / judge probes."""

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
