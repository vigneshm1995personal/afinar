"""Second (held-out) judge CLI wrapper."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import RoleSpec
from skillgate_ai.optimize.layout import OptimizeLayout, guard_cli_turn

if TYPE_CHECKING:
    from skillgate_ai.optimize.budget import SpendLedger
    from skillgate_ai.optimize.scoring import CaseRun


def _assistant_content_text(message: dict[str, object]) -> str:
    parts = message.get("content")
    if not isinstance(parts, list):
        return ""
    lines: list[str] = []
    for part in parts:
        if isinstance(part, dict) and part.get("type") == "text":
            text = str(part.get("text") or "").strip()
            if text:
                lines.append(text)
    return "\n".join(lines)


def _stream_assistant_and_result(stdout: str) -> tuple[str, str]:
    assistant = ""
    result = ""
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        kind = str(obj.get("type") or "")
        if kind == "assistant":
            msg = obj.get("message")
            if isinstance(msg, dict):
                text = _assistant_content_text(msg)
                if text:
                    assistant = text
        elif kind == "result":
            inner = obj.get("result")
            if isinstance(inner, str) and inner.strip():
                result = inner.strip()
    return assistant, result


def _parse_verdict_json_blob(text: str) -> dict[str, object]:
    body = (text or "").strip()
    if not body:
        raise ValueError("empty assistant text")
    blocks = re.findall(r"```json\s*(\{.*?\})\s*```", body, flags=re.S)
    candidates = [blocks[-1]] if blocks else []
    candidates.append(body)
    marker = body.find('{"passed"')
    if marker >= 0:
        end = body.rfind("}")
        if end > marker:
            candidates.append(body[marker : end + 1])
    for raw in candidates:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and "passed" in data:
            return data
    raise ValueError("no verdict object")


def _parse_second_judge_verdict(stdout: str) -> dict[str, object]:
    assistant, result = _stream_assistant_and_result(stdout)
    for blob in (assistant, result):
        if not blob.strip():
            continue
        try:
            return _parse_verdict_json_blob(blob)
        except ValueError:
            continue
    return _parse_verdict_json_blob(stdout)


AUTH_PATTERNS = (
    "authentication required",
    "not logged in",
    "please log in",
    "login required",
    "unauthorized",
)
CURSOR_AUTH_HINT = (
    "Run `cursor-agent login`, then check `cursor-agent models` lists models "
    "(`cursor-agent status` alone isn't enough). Or pick another --held-out-judge."
)

NO_TOOLS_INSTRUCTION = (
    "Do not use any tools; do not read or search files; judge only the JSON below."
)


def golden_text(rec: CaseRecord) -> str:
    golden_rel: str | None = None
    if rec.case.golden is not None:
        golden_rel = rec.case.golden.path.replace("\\", "/")
    if golden_rel:
        blob = rec.files.get(golden_rel)
        if blob is None:
            for path, data in rec.files.items():
                if path.replace("\\", "/") == golden_rel:
                    blob = data
                    break
        if blob is not None:
            return blob.decode("utf-8")
    for path, blob in rec.files.items():
        norm = path.replace("\\", "/")
        if "/evals/goldens/" in norm or norm.startswith("evals/goldens/"):
            return blob.decode("utf-8")
    return ""


def build_second_judge_prompt(rec: CaseRecord, run: CaseRun) -> str:
    golden = golden_text(rec)[:20000]
    payload = {
        "task": rec.case.prompt,
        "pass_rubric": rec.case.pass_rubric or "",
        "expected_output": golden,
        "actual_outputs": list(run.outputs)[:20000],
    }
    return (
        NO_TOOLS_INSTRUCTION
        + "\n\n"
        + json.dumps(payload)
        + '\n\nReply with JSON only: {"passed": true|false, "reason": "<one sentence>"}'
    )


class JudgeAuthError(SkillGateError):
    exit_code = 2


@dataclass(frozen=True)
class SecondVerdict:
    passed: bool
    reason: str
    errored: bool
    usd: float
    tokens: int
    estimated: bool


class SecondJudge(Protocol):
    model_id: str

    def probe(self) -> None: ...
    def verdict(self, rec: CaseRecord, run: CaseRun) -> SecondVerdict: ...


def judge_and_charge(
    judge2: SecondJudge, rec: CaseRecord, run: CaseRun, ledger: SpendLedger
) -> None:
    from skillgate_ai.optimize.budget import LedgerEntry

    ledger.check("second_judge")
    run.second = judge2.verdict(rec, run)
    ledger.charge(
        LedgerEntry(
            kind="second_judge",
            usd=float(getattr(run.second, "usd", 0.0) or ledger.plan.judge2_call_usd),
            tokens=int(getattr(run.second, "tokens", 0) or 0),
            estimated=bool(getattr(run.second, "estimated", True)),
            label=run.case_id,
        )
    )


class CliJudge:
    def __init__(
        self,
        spec: RoleSpec,
        layout: OptimizeLayout,
        *,
        bin_path: str,
        runner: Callable[[list[str], float], tuple[int, str, str]] | None = None,
        timeout_sec: float = 180.0,
    ) -> None:
        self.spec = spec
        self.layout = layout
        self.bin_path = bin_path
        self.runner = runner
        self.timeout_sec = timeout_sec
        self.model_id = spec.model

    def argv(self, prompt: str) -> list[str]:
        if self.spec.cli == "cursor-agent":
            return [
                self.bin_path,
                "-p",
                "--mode",
                "ask",
                "--trust",
                "--sandbox",
                "enabled",
                "--workspace",
                str(self.layout.judge_ws),
                "--output-format",
                "stream-json",
                "--model",
                self.spec.model,
                prompt,
            ]
        return [
            "claude",
            "-p",
            "--model",
            self.spec.model,
            "--disallowedTools",
            "Bash,Edit,Write,Read,Glob,Grep,WebFetch,WebSearch,Task",
            "--output-format",
            "stream-json",
            "--verbose",
            prompt,
        ]

    def probe(self) -> None:
        if self.spec.cli == "cursor-agent":
            runner = self.runner or _default_runner
            code, out, err = runner([self.bin_path, "models"], 30.0)
            combined = f"{out!s}{err!s}".lower()
            if code != 0 or any(p in combined for p in AUTH_PATTERNS):
                raise JudgeAuthError(
                    "The held-out judge (cursor-agent) isn't signed in.",
                    hint=CURSOR_AUTH_HINT,
                    exit_code=2,
                )
        else:
            runner = self.runner or _default_runner
            code, _, _ = runner(["claude", "--version"], 30.0)
            if code != 0:
                raise JudgeAuthError("claude CLI not available.", exit_code=2)

    def verdict(self, rec: CaseRecord, run: CaseRun) -> SecondVerdict:
        prompt = build_second_judge_prompt(rec, run)
        runner = self.runner or _default_runner
        code, out, err = runner(self.argv(prompt), self.timeout_sec)
        combined = f"{out!s}{err!s}".lower()
        if any(p in combined for p in AUTH_PATTERNS):
            raise JudgeAuthError(
                "The held-out judge (cursor-agent) isn't signed in.",
                hint=CURSOR_AUTH_HINT,
                exit_code=2,
            )
        guard_cli_turn(
            self.spec.cli or "claude",
            out,
            self.layout.judge_ws,
            self.layout,
            escape_role="second_judge",
        )
        if code != 0:
            return SecondVerdict(False, "judge errored", True, 0.0, 0, False)
        try:
            data = _parse_second_judge_verdict(out)
            passed = bool(data.get("passed"))
            reason = str(data.get("reason", ""))
            return SecondVerdict(passed, reason, False, 0.0, 0, True)
        except (ValueError, json.JSONDecodeError, KeyError):
            return SecondVerdict(False, "unparseable", True, 0.0, 0, False)


def _default_runner(argv: list[str], timeout: float) -> tuple[int, str, str]:
    import subprocess

    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)  # noqa: S603 - fixed judge CLI argv without shell
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
