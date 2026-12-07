"""Clef second grader on every optimize repeat."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from skillgate_ai.errors import SkillGateError

if TYPE_CHECKING:
    from skillgate_ai.config import LLMConfig
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.scoring import CaseRun

DEFAULT_SECOND_JUDGE = "openrouter:cloudflare/clef"
SECOND_JUDGE_IDS: dict[str, tuple[str, str]] = {
    "openrouter:cloudflare/clef": ("openrouter", "cloudflare/clef"),
    "openrouter:cloudflare/clef-flash": ("openrouter", "cloudflare/clef-flash"),
    "clef": ("clef", "clef"),
    "clef:clef": ("clef", "clef"),
    "clef-flash": ("clef", "clef-flash"),
    "clef:clef-flash": ("clef", "clef-flash"),
}
OPENROUTER_PINNED_PROVIDER = "Cloudflare"
CLEF_USD_PER_MILLION_IN: dict[str, float] = {
    "clef": 0.24,
    "clef-flash": 0.038,
    "cloudflare/clef": 0.24,
    "cloudflare/clef-flash": 0.038,
}
CLEF_INPUT_TOKENS_PER_CALL = 6_000
BANK_AUTH_HINT = (
    "Add the token with `skillgate keys set`. Set the account id with "
    "CLOUDFLARE_ACCOUNT_ID or `skillgate judge provider set clef --account-id <id>`. "
    "Or pick another --second-judge."
)


@dataclass(frozen=True)
class SecondJudgeSpec:
    provider: Literal["openrouter", "clef"]
    model: str

    @property
    def label(self) -> str:
        if self.provider == "openrouter":
            return f"{self.provider}:{self.model}"
        return self.model


def parse_second_judge(raw: str) -> SecondJudgeSpec:
    key = (raw or "").strip().lower()
    spec = SECOND_JUDGE_IDS.get(key)
    if spec is None:
        raise SkillGateError(
            f"Unknown second judge: {raw or '(empty)'}.",
            hint=(
                "Use openrouter:cloudflare/clef (default), openrouter:cloudflare/clef-flash, "
                "clef or clef-flash."
            ),
            exit_code=2,
        )
    provider, model = spec
    return SecondJudgeSpec(provider=provider, model=model)  # type: ignore[arg-type]  # SECOND_JUDGE_IDS unpack


def openrouter_provider_pin() -> dict[str, object]:
    return {"zdr": True, "only": [OPENROUTER_PINNED_PROVIDER], "allow_fallbacks": False}


@dataclass(frozen=True)
class ClefVerdict:
    passed: bool
    errored: bool
    reason: str
    usd: float
    tokens: int
    reasoning: tuple[Mapping[str, object], ...] = ()


class ClefGrader:
    def __init__(self, spec: SecondJudgeSpec, llm: LLMConfig, *, judge: Any | None = None) -> None:
        self.spec = spec
        self.llm = llm
        self._judge = judge

    def _account_id(self) -> str:
        import os

        return (os.environ.get("CLOUDFLARE_ACCOUNT_ID") or self.llm.judge_account_id or "").strip()

    def probe(self) -> None:
        if self._judge is not None:
            return
        if self.spec.provider == "openrouter":
            if not (self.llm.jev_api_key or "").strip():
                raise SkillGateError(
                    f"The second judge (openrouter:{self.spec.model}) needs JEV_API_KEY "
                    "(your OpenRouter key).",
                    hint=(
                        "Add your OpenRouter key with `skillgate keys set JEV_API_KEY`. "
                        "Or pick another --second-judge."
                    ),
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
            raise SkillGateError(
                f"The second judge ({self.spec.provider}:{self.spec.model}) needs {need}.",
                hint=BANK_AUTH_HINT,
                exit_code=2,
            )
        self._judge = self._build()

    def _build(self) -> Any:
        from skillgate_ai.judge_copy import DEFAULT_NAME
        from skillgate_ai.judge_openai import OutcomeJudge

        if self.spec.provider == "openrouter":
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
                why_enabled=False,
                timeout_sec=self.llm.judge_timeout_sec,
                display_name=DEFAULT_NAME,
                provider="openrouter",
                chosen=True,
                supports_why=False,
            )
        from skillgate_ai.judge_providers.clef import ClefBackend

        key = (self.llm.clef_api_key or "").strip()
        account = self._account_id()
        clef_backend = ClefBackend(api_key=key, account_id=account, model=self.spec.model)
        return OutcomeJudge(
            clef_backend,
            why_enabled=False,
            timeout_sec=self.llm.judge_timeout_sec,
            display_name=DEFAULT_NAME,
            provider="clef",
            chosen=True,
            supports_why=False,
        )

    def grade(self, rec: CaseRecord, run: CaseRun) -> ClefVerdict:
        from skillgate_ai.judge_spec import resolve_judge_spec
        from skillgate_ai.optimize.fixture_text import golden_text

        if self._judge is None:
            self.probe()
        judge = cast(Any, self._judge)
        golden: dict[str, object] = {"kind": "text", "body": golden_text(rec)[:20000] or None}
        if rec.case.pass_rubric is not None:
            rubric = str(rec.case.pass_rubric).strip()
            if rubric:
                golden["pass_rubric"] = rubric
        block = getattr(getattr(rec.case, "judge", None), "to_sparse_dict", None)
        spec = resolve_judge_spec(case=block()) if block else None
        kwargs: dict[str, object] = {
            "golden": golden,
            "agent_trajectory": getattr(run, "trajectory", None),
        }
        if spec is not None:
            kwargs["spec"] = spec
        try:
            payload = judge.judge(
                rec.case.prompt,
                list(run.outputs),
                str(getattr(run, "transcript_tail", "") or ""),
                **kwargs,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            return ClefVerdict(False, True, f"clef error: {type(exc).__name__}", 0.0, 0)
        usd, tokens = self._cost(payload.get("usage"))
        status = str(payload.get("status") or "")
        reasons = [str(r) for r in (payload.get("reasons") or []) if str(r)]
        if status == "completed":
            extra = [str(x) for x in (payload.get("extra_failures") or []) if str(x).strip()]
            passed = bool(payload.get("passed")) and not extra
            reason = "; ".join(reasons + extra) or ("passed" if passed else "failed")
            failure_ids = payload.get("extra_failure_ids") or {}
            questions = payload.get("questions") or {}
            reasoning_rows: list[Mapping[str, object]] = []
            if isinstance(questions, Mapping):
                for qid in questions:
                    qid_s = str(qid)
                    if not qid_s.startswith("reasoning_"):
                        continue
                    reasoning_rows.append(
                        {
                            "id": qid_s,
                            "jev_passed": None,
                            "jev_reason": "",
                            "clef_passed": qid_s not in failure_ids
                            if isinstance(failure_ids, Mapping)
                            else True,
                            "clef_reason": str(
                                failure_ids.get(qid_s, "")
                                if isinstance(failure_ids, Mapping)
                                else ""
                            ),
                        }
                    )
            return ClefVerdict(passed, False, reason, usd, tokens, reasoning=tuple(reasoning_rows))
        reason = reasons[0] if reasons else "judge errored"
        return ClefVerdict(False, True, reason, usd, tokens)

    def _cost(self, raw: object) -> tuple[float, int]:
        from skillgate_ai.usage import usage_from_mapping

        u = usage_from_mapping(raw)
        model = self.spec.model
        if u is not None and u.cost_usd is not None:
            return float(u.cost_usd), int(u.tokens_in or 0) + int(u.tokens_out or 0)
        if u is not None and u.tokens_in is not None:
            tin = int(u.tokens_in or 0)
            tout = int(u.tokens_out or 0)
            return tin * CLEF_USD_PER_MILLION_IN[model] / 1e6, tin + tout
        return CLEF_INPUT_TOKENS_PER_CALL * CLEF_USD_PER_MILLION_IN[model] / 1e6, 0


def make_clef_grader(spec: SecondJudgeSpec, llm: LLMConfig) -> ClefGrader:
    return ClefGrader(spec, llm)
