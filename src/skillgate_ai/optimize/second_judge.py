"""Second (held-out) judge CLI wrapper."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import RoleSpec
from skillgate_ai.optimize.layout import OptimizeLayout, guard_cli_turn

if TYPE_CHECKING:
    from skillgate_ai.config import LLMConfig
    from skillgate_ai.optimize.budget import SpendLedger
    from skillgate_ai.optimize.config import OptimizeConfig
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
    confidence: float | None = None
    confidence_source: str = "binary"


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


BANK_AUTH_HINT = (
    "Add the token with `skillgate keys set`. Set the account id with "
    "CLOUDFLARE_ACCOUNT_ID or `skillgate judge provider set clef --account-id <id>`. "
    "Or pick another --held-out-judge."
)

OPENROUTER_PINNED_PROVIDER = "Cloudflare"
OPENROUTER_AUTH_HINT = (
    "Add your OpenRouter key with `skillgate keys set JEV_API_KEY`. "
    "Or pick another --held-out-judge."
)


def openrouter_provider_pin() -> dict[str, object]:
    return {"zdr": True, "only": [OPENROUTER_PINNED_PROVIDER], "allow_fallbacks": False}


class BankJudge:
    def __init__(self, spec: RoleSpec, llm: LLMConfig, *, judge: Any | None = None) -> None:
        self.spec = spec
        self.llm = llm
        self.model_id = spec.model
        self.provider = spec.provider or "clef"
        self._judge = judge

    def _account_id(self) -> str:
        import os

        return (os.environ.get("CLOUDFLARE_ACCOUNT_ID") or self.llm.judge_account_id or "").strip()

    def probe(self) -> None:
        if self._judge is not None:
            return
        if self.provider == "openrouter":
            if not (self.llm.jev_api_key or "").strip():
                raise JudgeAuthError(
                    f"The held-out judge (openrouter:{self.model_id}) needs JEV_API_KEY "
                    "(your OpenRouter key).",
                    hint=OPENROUTER_AUTH_HINT,
                    exit_code=2,
                )
            self._judge = self._build()
            return
        missing: list[str] = []
        if not (self.llm.clef_api_key or "").strip():
            missing.append("CLOUDFLARE_API_TOKEN")
        if not self._account_id():
            missing.append("a Cloudflare account id")
        if missing:
            need = " and ".join(missing)
            raise JudgeAuthError(
                f"The held-out judge ({self.provider}:{self.model_id}) needs {need}.",
                hint=BANK_AUTH_HINT,
                exit_code=2,
            )
        self._judge = self._build()

    def _build(self):
        from skillgate_ai.judge_copy import DEFAULT_NAME
        from skillgate_ai.judge_openai import OutcomeJudge

        if self.provider == "openrouter":
            from skillgate_ai.judge_providers.jev import OPENROUTER_DECISIONS_URL, JevBackend

            backend = JevBackend(
                api_key=(self.llm.jev_api_key or "").strip(),
                base_url=OPENROUTER_DECISIONS_URL,
                model=self.spec.model,
                extra_body={"provider": openrouter_provider_pin()},
                require_provider=OPENROUTER_PINNED_PROVIDER,
            )
            return OutcomeJudge(
                backend,
                min_confidence=self.llm.judge_min_confidence,
                why_enabled=False,
                timeout_sec=self.llm.judge_timeout_sec,
                display_name=DEFAULT_NAME,
                provider="openrouter",
                chosen=True,
                supports_why=False,
                supports_confidence=True,
            )
        from skillgate_ai.judge_providers.clef import ClefBackend

        key = (self.llm.clef_api_key or "").strip()
        account = self._account_id()
        clef_backend = ClefBackend(api_key=key, account_id=account, model=self.spec.model)
        return OutcomeJudge(
            clef_backend,
            min_confidence=self.llm.judge_min_confidence,
            why_enabled=False,
            timeout_sec=self.llm.judge_timeout_sec,
            display_name=DEFAULT_NAME,
            provider="clef",
            chosen=True,
            supports_why=False,
            supports_confidence=False,
        )

    def verdict(self, rec: CaseRecord, run: CaseRun) -> SecondVerdict:
        if self._judge is None:
            self.probe()
        judge = self._judge
        if judge is None:
            raise JudgeAuthError("Held-out judge unavailable.", exit_code=2)
        golden: dict[str, object] = {
            "kind": "text",
            "body": golden_text(rec)[:20000] or None,
        }
        if rec.case.pass_rubric is not None:
            rubric = str(rec.case.pass_rubric).strip()
            if rubric:
                golden["pass_rubric"] = rubric
        payload = judge.judge(rec.case.prompt, list(run.outputs), "", golden=golden)
        usd, tokens, estimated = self._cost(payload.get("usage"))
        status = str(payload.get("status") or "")
        reasons = [str(r) for r in (payload.get("reasons") or []) if str(r)]
        if status == "completed":
            passed = bool(payload.get("passed"))
            reason = "; ".join(reasons) or ("passed" if passed else "failed")
            if self.provider == "openrouter":
                from skillgate_ai.optimize.confidence import key_scores_from_judge, run_score

                conf, src = run_score(passed, False, key_scores_from_judge(payload))
                return SecondVerdict(passed, reason, False, usd, tokens, estimated, conf, src)
            return SecondVerdict(passed, reason, False, usd, tokens, estimated)
        reason = reasons[0] if reasons else "judge errored"
        return SecondVerdict(False, reason, True, usd, tokens, estimated)

    def _cost(self, raw: object) -> tuple[float, int, bool]:
        from skillgate_ai.optimize.prices import second_judge_call_usd, second_judge_usage_usd
        from skillgate_ai.usage import usage_from_mapping

        u = usage_from_mapping(raw)
        if u is not None and (u.cost_usd is not None or u.tokens_in is not None):
            tin = int(u.tokens_in or 0)
            tout = int(u.tokens_out or 0)
            usd = (
                float(u.cost_usd)
                if u.cost_usd is not None
                else second_judge_usage_usd(self.spec, tin, tout)
            )
            if usd > 0:
                return usd, tin + tout, False
        est = second_judge_call_usd(self.spec)
        return est, 0, True


def make_second_judge(
    cfg: OptimizeConfig,
    layout: OptimizeLayout,
    *,
    llm: LLMConfig | None = None,
) -> SecondJudge:
    spec = cfg.held_out_judge
    if spec.provider is not None:
        if llm is None:
            from skillgate_ai.optimize.models import default_llm_config

            llm = default_llm_config()
        return BankJudge(spec, llm)
    return CliJudge(spec, layout, bin_path=cfg.cursor_agent_bin)
