"""Judge protocol. Default is skip — deterministic scorers own red/green."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NotRequired, Protocol, TypedDict

from skillgate_ai.config import LLMConfig
from skillgate_ai.errors import MissingLLMKeyError, SkillGateError
from skillgate_ai.harness import is_live_harness
from skillgate_ai.judge_copy import DEFAULT_NAME


class JudgeStamp(TypedDict):
    provider: str
    backend: str
    display_name: str
    chosen: bool
    model: NotRequired[str]


class Judge(Protocol):
    """Optional outcome judge. Private hosted injects TypeSafe outside this repo."""

    def judge(
        self,
        goal: str,
        artifacts: list[dict[str, Any]],
        transcript_tail: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Return ``{passed, cells, ...}``. Skip implementations set ``status=skip``."""
        ...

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
        """One Fail sentence after the engine gate. Skip returns None."""
        ...


class SkipJudge:
    """Det-only default. Does not change the scorer AND verdict."""

    name = "skip"

    def judge(
        self,
        goal: str,
        artifacts: list[dict[str, Any]],
        transcript_tail: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del goal, artifacts, transcript_tail, kwargs
        return {
            "status": "skip",
            "passed": None,
            "cells": [],
            "provider": "skip",
            "backend": "skip",
            "display_name": "Checks",
            "reason": "Quality scoring was skipped (no scoring key).",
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


def default_judge() -> SkipJudge:
    return SkipJudge()


def missing_decision_key() -> MissingLLMKeyError:
    from skillgate_ai.judge_providers.decision import NEEDS_KEY

    return MissingLLMKeyError(NEEDS_KEY, exit_code=2)


def missing_openai_judge_key() -> MissingLLMKeyError:
    return missing_decision_key()


def missing_provider_key(provider: str) -> MissingLLMKeyError:
    del provider
    return missing_decision_key()


def _display_name(provider: str, *, chosen: bool) -> str:
    del provider, chosen
    return DEFAULT_NAME


_builtins_ready = False


def ensure_builtin_decision_endpoints() -> None:
    """Register the built-in System 1 endpoints once."""
    global _builtins_ready
    if _builtins_ready:
        return
    from skillgate_ai.judge_providers.decision import DecisionEndpoint, register_decision_endpoint

    register_decision_endpoint(DecisionEndpoint("openai", _openai_from_cfg))
    register_decision_endpoint(DecisionEndpoint("jev", _jev_from_cfg))
    register_decision_endpoint(DecisionEndpoint("clef", _clef_from_cfg))
    register_decision_endpoint(DecisionEndpoint("custom", _custom_from_cfg))
    _builtins_ready = True


def resolve_judge(cfg: LLMConfig, *, harness_name: str) -> Judge:
    """Return one registered decision model. A live check with none fails."""
    from skillgate_ai.judge_providers.decision import (
        CHAT_BACKENDS,
        CHAT_NOT_A_JUDGE,
        NEEDS_DECISION_MODEL,
        NEEDS_DECISION_MODEL_HINT,
        NOT_A_DECISION_MODEL,
        REMOVED_BACKENDS,
        REMOVED_SETUP,
        decision_endpoint,
    )

    if not is_live_harness(harness_name):
        return SkipJudge()
    backend = (cfg.judge_backend or "").strip().lower()
    if backend in CHAT_BACKENDS:
        raise SkillGateError(CHAT_NOT_A_JUDGE, exit_code=2)
    ensure_builtin_decision_endpoints()
    pref = (cfg.judge_pref or "auto").strip().lower() or "auto"
    selected = (getattr(cfg, "judge_provider", None) or "auto").strip().lower() or "auto"
    endpoint_id = selected if pref in {"", "auto"} else pref
    if endpoint_id in CHAT_BACKENDS:
        raise SkillGateError(CHAT_NOT_A_JUDGE, exit_code=2)
    if endpoint_id in REMOVED_BACKENDS:
        raise SkillGateError(REMOVED_SETUP, exit_code=2)
    if endpoint_id == "skip":
        raise SkillGateError(
            NEEDS_DECISION_MODEL,
            hint=NEEDS_DECISION_MODEL_HINT,
            exit_code=2,
        )
    if endpoint_id in {"", "auto"}:
        inferred = _auto_decision_endpoint(cfg, harness_name)
        if inferred:
            endpoint = decision_endpoint(inferred)
            if endpoint is not None:
                return endpoint.build(cfg)
        agent_judge = _agent_session_judge(cfg, harness_name)
        if agent_judge is not None:
            return agent_judge
        raise SkillGateError(
            NEEDS_DECISION_MODEL,
            hint=NEEDS_DECISION_MODEL_HINT,
            exit_code=2,
        )
    endpoint = decision_endpoint(endpoint_id)
    if endpoint is None:
        raise SkillGateError(NOT_A_DECISION_MODEL, exit_code=2)
    return endpoint.build(cfg)


def _auto_decision_endpoint(cfg: LLMConfig, harness_name: str) -> str | None:
    name = (harness_name or "").strip().lower()
    if name in {"claude", "claude-code"}:
        if (cfg.anthropic_api_key or "").strip():
            return "clef"
        if (getattr(cfg, "jev_api_key", None) or "").strip():
            return "jev"
    if name == "codex" and (cfg.codex_api_key or cfg.openai_api_key or "").strip():
        return "openai"
    if name in {"cursor-agent", "cursor", "agent"} and (cfg.openai_api_key or "").strip():
        return "openai"
    if (cfg.openai_api_key or "").strip():
        return "openai"
    if (getattr(cfg, "jev_api_key", None) or "").strip():
        return "jev"
    if (cfg.anthropic_api_key or "").strip():
        return "clef"
    return None


def _agent_session_judge(cfg: LLMConfig, harness_name: str) -> Judge | None:
    """When the agent is signed in via CLI but no separate judge key is set."""
    from skillgate_ai.harness.auth import AUTH_CLI_LOGIN, harness_auth_status

    if not is_live_harness(harness_name):
        return None
    kinds = {
        str(row.get("kind") or ""): str(row.get("auth") or "") for row in harness_auth_status(cfg)
    }
    harness_kind = (harness_name or "").strip().lower()
    if harness_kind in {"cursor", "agent"}:
        harness_kind = "cursor-agent"
    auth = kinds.get(harness_kind, "")
    if auth != AUTH_CLI_LOGIN:
        return None
        return AgentSessionJudge()


class AgentSessionJudge:
    """Uses the signed-in agent subscription; no separate decision-model key."""

    name = "agent"

    def __init__(self, harness_kind: str = "") -> None:
        self.harness_kind = harness_kind

    def judge(
        self,
        goal: str,
        artifacts: list[dict[str, Any]],
        transcript_tail: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del goal, artifacts, transcript_tail, kwargs
        return {
            "status": "agent",
            "passed": None,
            "cells": [],
            "provider": "agent",
            "backend": "agent",
            "display_name": "Agent",
            "reason": "Scored by the signed-in agent (no separate judge key).",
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


def _openai_from_cfg(cfg: LLMConfig) -> Judge:
    selected = (getattr(cfg, "judge_provider", None) or "").strip().lower()
    chosen = bool(getattr(cfg, "judge_chosen", False)) and selected == "openai"
    return _openai_judge(cfg, chosen=chosen)


def _jev_from_cfg(cfg: LLMConfig) -> Judge:
    return _jev_judge(cfg, chosen=True)


def _clef_from_cfg(cfg: LLMConfig) -> Judge:
    return _clef_judge(cfg, chosen=True)


def _custom_from_cfg(cfg: LLMConfig) -> Judge:
    return _custom_judge(cfg, chosen=True)


def _openai_judge(cfg: LLMConfig, *, chosen: bool) -> Judge:
    from skillgate_ai.judge_openai import DEFAULT_BASE_URL, make_openai_judge

    api_key = (cfg.openai_api_key or "").strip()
    if not api_key:
        raise missing_openai_judge_key()
    return make_openai_judge(
        api_key=api_key,
        backend="decisions",
        model=cfg.judge_model,
        min_confidence=cfg.judge_min_confidence,
        why_enabled=False,
        reasoning_effort=cfg.judge_reasoning_effort,
        timeout_sec=cfg.judge_timeout_sec,
        base_url=DEFAULT_BASE_URL,
        display_name=_display_name("openai", chosen=chosen),
        chosen=chosen,
    )


def _jev_judge(cfg: LLMConfig, *, chosen: bool) -> Judge:
    from skillgate_ai.judge_openai import OutcomeJudge
    from skillgate_ai.judge_providers.decision import NEEDS_BASE_URL
    from skillgate_ai.judge_providers.jev import JevBackend
    from skillgate_ai.judge_setup import resolve_base_url, resolve_model

    key = (getattr(cfg, "jev_api_key", None) or "").strip()
    if not key:
        raise missing_provider_key("jev")
    base_url = resolve_base_url("jev", getattr(cfg, "judge_endpoint", None))
    if not base_url:
        raise SkillGateError(NEEDS_BASE_URL, exit_code=2)
    model = resolve_model("jev", getattr(cfg, "judge_provider_model", None))
    backend = JevBackend(api_key=key, base_url=base_url, model=model)
    return OutcomeJudge(
        backend,
        min_confidence=cfg.judge_min_confidence,
        why_enabled=False,
        timeout_sec=cfg.judge_timeout_sec,
        display_name=_display_name("jev", chosen=chosen),
        provider="jev",
        chosen=chosen,
        supports_why=False,
        supports_confidence=True,
    )


def _clef_judge(cfg: LLMConfig, *, chosen: bool) -> Judge:
    from skillgate_ai.judge_openai import OutcomeJudge
    from skillgate_ai.judge_providers.clef import ClefBackend

    key = (getattr(cfg, "clef_api_key", None) or "").strip()
    account = (getattr(cfg, "judge_account_id", None) or "").strip()
    if not key:
        raise missing_decision_key()
    if not account:
        from skillgate_ai.judge_providers.decision import NEEDS_ACCOUNT

        raise SkillGateError(NEEDS_ACCOUNT, exit_code=2)
    from skillgate_ai.judge_setup import resolve_model

    model = resolve_model("clef", getattr(cfg, "judge_provider_model", None))
    backend = ClefBackend(api_key=key, account_id=account, model=model)
    return OutcomeJudge(
        backend,
        min_confidence=cfg.judge_min_confidence,
        why_enabled=False,
        timeout_sec=cfg.judge_timeout_sec,
        display_name=_display_name("clef", chosen=chosen),
        provider="clef",
        chosen=chosen,
        supports_why=False,
        supports_confidence=False,
    )


def _custom_judge(cfg: LLMConfig, *, chosen: bool) -> Judge:
    from skillgate_ai.judge_openai import OutcomeJudge
    from skillgate_ai.judge_providers.decision import NEEDS_BASE_URL
    from skillgate_ai.judge_providers.jev import JevBackend
    from skillgate_ai.judge_setup import resolve_base_url, resolve_model

    key = (getattr(cfg, "custom_api_key", None) or "").strip()
    if not key:
        raise missing_decision_key()
    base_url = resolve_base_url("custom", getattr(cfg, "judge_endpoint", None))
    if not base_url:
        raise SkillGateError(NEEDS_BASE_URL, exit_code=2)
    model = resolve_model("custom", getattr(cfg, "judge_provider_model", None))
    backend = JevBackend(api_key=key, base_url=base_url, model=model)
    return OutcomeJudge(
        backend,
        min_confidence=cfg.judge_min_confidence,
        why_enabled=False,
        timeout_sec=cfg.judge_timeout_sec,
        display_name=_display_name("custom", chosen=chosen),
        provider="custom",
        chosen=chosen,
        supports_why=False,
        supports_confidence=True,
    )


def ping_judge(cfg: LLMConfig, *, verbose: bool = False) -> dict[str, str | bool]:
    from skillgate_ai.judge_setup import classify_test_result, configured_key, key_mismatch
    from skillgate_ai.openai_http import redact_secrets

    provider = (getattr(cfg, "judge_provider", None) or "auto").strip().lower() or "auto"
    secret = configured_key(cfg, provider)
    mismatch = key_mismatch(provider, secret)
    if mismatch is not None:
        return {
            "ok": False,
            "message": redact_secrets(str(mismatch["message"]), secret),
            "switch_to": str(mismatch["switch_to"]),
        }
    judge = resolve_judge(cfg, harness_name="cursor-agent")
    if isinstance(judge, SkipJudge):
        return {"ok": False, "message": "Pick a decision model before running a live check."}
    backend = getattr(judge, "backend", None)
    display = str(getattr(judge, "display_name", None) or DEFAULT_NAME)
    raw: dict[str, Any]
    if backend is not None and hasattr(backend, "ping"):
        result = backend.ping()
        raw = result if isinstance(result, dict) else {"ok": False, "message": ""}
    else:
        from skillgate_ai.judge_openai import ping_openai_backend

        if backend is not None and hasattr(backend, "post_json"):
            raw = ping_openai_backend(backend, display_name=display)
        else:
            raw = {"ok": False, "message": "This decision model cannot be tested."}
    ok = bool(raw.get("ok"))
    message = redact_secrets(classify_test_result(ok, str(raw.get("message") or "")), secret)
    if verbose and not ok:
        extra = redact_secrets(str(raw.get("upstream") or ""), secret)
        if extra and extra.lower() not in message.lower():
            message = f"{message} {extra}".strip()
    return {"ok": ok, "message": message}


def judge_stamp(judge: Judge | None) -> JudgeStamp:
    if judge is None or isinstance(judge, SkipJudge) or getattr(judge, "name", "") == "skip":
        return {
            "provider": "skip",
            "backend": "skip",
            "display_name": "Checks",
            "chosen": False,
        }
    from skillgate_ai.judge_openai import OutcomeJudge

    chosen = bool(getattr(judge, "chosen", False))
    if isinstance(judge, OutcomeJudge):
        return {
            "provider": str(judge.name or "openai"),
            "backend": judge.backend.name,
            "display_name": str(getattr(judge, "display_name", None) or DEFAULT_NAME),
            "model": str(getattr(judge.backend, "model", "") or judge.model or ""),
            "chosen": chosen,
        }
    backend_obj = getattr(judge, "backend", None)
    backend = getattr(backend_obj, "name", None) or getattr(judge, "name", "openai")
    model = getattr(backend_obj, "model", None) or getattr(judge, "model", "") or ""
    return {
        "provider": str(getattr(judge, "name", None) or "openai"),
        "backend": str(backend),
        "display_name": str(getattr(judge, "display_name", None) or DEFAULT_NAME),
        "model": str(model),
        "chosen": chosen,
    }
