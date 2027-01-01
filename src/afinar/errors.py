"""User-facing errors. Keep messages actionable; never dump traces as the primary UX."""

from __future__ import annotations

import errno
import re
from collections.abc import Sequence
from typing import Any, Literal, TypedDict

SKILL_CHANGED_MESSAGE = "This skill changed since it passed. Run the checks again, then install."

_HASH_MISMATCH = re.compile(
    r"hash|mismatch|skill_md|version mismatch",
    re.IGNORECASE,
)
_INTERNAL_LEAK = re.compile(r"skillgate_|afinar_|/root/", re.IGNORECASE)
_HEX_DIGEST = re.compile(r"\b[0-9a-f]{8,64}\b", re.IGNORECASE)

OFFLINE_MESSAGE = "Couldn't reach the model service. Check your internet connection."
BAD_OPENAI_KEY_MESSAGE = "The model service did not accept this API key."


def customer_job_error(message: str | None) -> str:
    """Customer-facing install error. Hashes and internal words stay in logs."""
    text = (message or "").strip()
    if not text:
        return text
    if _HASH_MISMATCH.search(text):
        return SKILL_CHANGED_MESSAGE
    if _INTERNAL_LEAK.search(text) or _HEX_DIGEST.search(text):
        return "Couldn't install this skill."
    return text


class AfinarError(Exception):
    """Base error with a short, human-readable message."""

    exit_code = 1

    def __init__(
        self,
        message: str,
        hint: str | None = None,
        *,
        exit_code: int | None = None,
    ):
        self.message = message
        self.hint = hint
        if exit_code is not None:
            self.exit_code = exit_code
        super().__init__(message)

    def render(self) -> str:
        lines = [self.message]
        if self.hint:
            lines.append(self.hint)
        return "\n".join(lines)


# Deprecated alias (CHOE-58): the same class object, so `except SkillGateError` and
# `isinstance(exc, SkillGateError)` keep working until compat_env.LEGACY_SUNSET.
SkillGateError = AfinarError


class IngestError(AfinarError):
    """SKILL.md / agentskills folder failed strict validation."""


class SuiteError(AfinarError):
    """Eval suite YAML is missing or invalid."""


class MissingLLMKeyError(AfinarError):
    """Live check requested but no model key is configured."""

    exit_code = 2


class AuthorError(AfinarError):
    """Unused in OSS; kept so private callers that share types still import."""


class HarnessError(AfinarError):
    """Cursor Agent / Codex CLI / LLM / sandbox failed to start or finish."""

    def __init__(
        self,
        message: str,
        hint: str | None = None,
        *,
        exit_code: int | None = None,
        diagnostics: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, hint, exit_code=exit_code)
        self.diagnostics = diagnostics


class InfraEvent(TypedDict):
    """A harness fault that was not the skill's doing. Never holds prompts or paths."""

    kind: str
    action: Literal["resumed", "voided"]
    attempt: int
    lost_sec: float
    blocked_sec: float
    helper_cpu: str
    codex_version: str
    platform: str


class HarnessStallError(HarnessError):
    """Every attempt was voided by a harness fault, so the skill was never judged."""

    def __init__(self, events: Sequence[InfraEvent]) -> None:
        self.infra_events = list(events)
        lost = ", ".join(f"attempt {e['attempt']} lost {e['lost_sec']:.0f}s" for e in events)
        super().__init__(
            "The codex CLI froze. This check cannot run.",
            hint=(
                "This is not a skill failure: codex's file helper stayed suspended "
                f"(openai/codex#53537; {lost}). Retry, or pick another harness with --harness."
            ),
            exit_code=2,
        )


WORKSPACE_ESCAPE_MESSAGE = "The agent used files outside its workspace. This check cannot run."
ESCAPED_PATHS_SHOWN = 50


class WorkspaceEscapeError(HarnessError):
    exit_code = 2

    def __init__(
        self,
        paths: Sequence[str],
        *,
        details: Sequence[dict[str, Any]] = (),
    ) -> None:
        shown = list(paths)[:ESCAPED_PATHS_SHOWN]
        total = len(paths)
        self.escaped_paths = shown
        self.escaped_path_count = total
        self.escaped_details: list[dict[str, Any]] = list(details)[:ESCAPED_PATHS_SHOWN]
        hint = "Afinar AI did not score this run. Paths outside the workspace:\n"
        hint += "\n".join(f"  - {p}" for p in shown)
        if total > len(shown):
            hint += f"\n  … and {total - len(shown)} more"
        hint += "\nKeep skill packs out of the temp folder (or set AFINAR_TMPDIR), then retry."
        super().__init__(WORKSPACE_ESCAPE_MESSAGE, hint=hint, exit_code=2)


def error_payload(exc: AfinarError) -> dict[str, Any]:
    """CLI / MCP error dict. Includes sanitized auth diagnostics when present."""
    payload: dict[str, Any] = {"message": exc.message, "hint": exc.hint}
    diagnostics = getattr(exc, "diagnostics", None)
    if isinstance(diagnostics, dict) and diagnostics:
        payload["auth_diagnostics"] = diagnostics
    escaped = getattr(exc, "escaped_paths", None)
    if escaped:
        payload["escaped_paths"] = list(escaped)
        payload["escaped_path_count"] = getattr(exc, "escaped_path_count", len(escaped))
    if isinstance(exc, HarnessStallError):
        payload["infra_events"] = list(exc.infra_events)
    escaped_details = getattr(exc, "escaped_details", None)
    if escaped_details:
        payload["escaped_details"] = list(escaped_details)
    return payload


AGENT_TIMEOUT_MESSAGE = "The agent timed out. This check cannot run."


def agent_timeout_error(timeout_sec: int | float | None = None) -> HarnessError:
    """Task timeout is cannot-run. Never include the command or prompt."""
    hint = "Raise the timeout, or retry."
    if timeout_sec is not None:
        hint = f"The agent did not finish in {int(timeout_sec)}s. Raise the timeout, or retry."
    return HarnessError(AGENT_TIMEOUT_MESSAGE, hint=hint, exit_code=2)


def timeout_harness_error(
    exc: BaseException | None = None,
    *,
    timeout_sec: int | float | None = None,
) -> HarnessError | None:
    """Map TimeoutExpired to cannot-run without stringifying the command."""
    import subprocess

    if not isinstance(exc, subprocess.TimeoutExpired):
        return None
    seconds = timeout_sec
    if seconds is None:
        raw = getattr(exc, "timeout", None)
        if isinstance(raw, (int, float)):
            seconds = raw
    return agent_timeout_error(seconds)


class SandboxError(AfinarError):
    """Sandbox backend is unavailable or misconfigured."""


class DeployError(AfinarError):
    """Deploy adapter failed to copy or validate a skill folder."""


def friendly_os_error(exc: BaseException, *, what: str) -> str:
    """Permission / IO failure without errno text, paths, or a traceback."""
    err = getattr(exc, "errno", None)
    if isinstance(exc, PermissionError) or err in {
        errno.EACCES,
        errno.EPERM,
        errno.EROFS,
    }:
        return f"Couldn't {what}: the folder isn't writable."
    if err in {errno.ENOENT, errno.ENOTDIR}:
        return f"Couldn't {what}: the folder was not found."
    if err in {errno.ENOSPC, errno.EDQUOT}:
        return f"Couldn't {what}: the disk is full."
    return f"Couldn't {what}."


def harness_http_error(status: int, *, openai: bool = True) -> HarnessError:
    if status == 401:
        if openai:
            return HarnessError(
                BAD_OPENAI_KEY_MESSAGE,
                hint="Check the key in Settings (`afinar keys set`).",
            )
        return HarnessError(
            "The model service did not accept this API key.",
            hint="Check the key in Settings (`afinar keys set`).",
        )
    return HarnessError(friendly_http_status(status, openai=openai))


def friendly_http_status(status: int, *, openai: bool = True) -> str:
    if status == 401:
        return "The model service did not accept this API key."
    if status == 403:
        return (
            "Scoring is not enabled for this key."
            if openai
            else "The model service refused this request."
        )
    if status == 404:
        return (
            "This key has no scoring endpoint."
            if openai
            else "The model service has no matching endpoint."
        )
    if status == 429:
        return "The model service rate-limited this request. Wait and retry, or check billing."
    if status == 400:
        return "The model service rejected this request."
    return "The model service returned an error."


def friendly_validation_error(
    exc: BaseException,
    *,
    kind: str = "Case pack",
    raw: dict[str, Any] | None = None,
) -> str:
    """Plain schema/case error. Never include pydantic.dev URLs or dumps."""
    errors = getattr(exc, "errors", None)
    items = []
    if callable(errors):
        try:
            items = list(errors())
        except Exception:  # noqa: BLE001 - fall through to a generic line
            items = []
    if not items:
        return _invalid_kind(kind)
    parts: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        loc = tuple(item.get("loc") or ())
        msg = _plain_pydantic_msg(item.get("msg"))
        inp = item.get("input")
        label = _loc_label(loc, raw=raw, inp=inp)
        if label:
            parts.append(f"{label}: {msg}" if msg else label)
        elif msg:
            parts.append(msg)
    if not parts:
        return _invalid_kind(kind)
    detail = parts[0] if len(parts) == 1 else "; ".join(parts)
    return _invalid_kind(kind, detail)


def _invalid_kind(kind: str, detail: str | None = None) -> str:
    if kind == "Case pack":
        base = "Couldn't load these checks."
        return f"{base} {detail}" if detail else base
    if not detail:
        return f"{kind} is invalid."
    return f"{kind} is invalid: {detail}"


def _plain_pydantic_msg(msg: object) -> str:
    text = str(msg or "").strip()
    for prefix in ("Value error, ", "Assertion failed, "):
        text = text.removeprefix(prefix)
    if "should be 1" in text.lower() or text.lower() == "input should be 1":
        return "Afinar AI supports schema 1"
    lower = text.lower()
    if "input should be" in lower and "block" in lower and "warn" in lower:
        return "on_fail must be Fail the check or Warn only"
    return text.rstrip(".")


def _loc_label(
    loc: tuple[Any, ...],
    *,
    raw: dict[str, Any] | None,
    inp: object,
) -> str:
    if not loc:
        return ""
    if loc[0] in {"schema", "schema_version"}:
        shown = inp if isinstance(inp, (int, str)) else (raw or {}).get("schema")
        if isinstance(shown, (dict, list)):
            shown = None
        if shown is not None:
            return f"schema {shown}"
        return "schema"
    if loc[0] == "cases" and len(loc) >= 2 and isinstance(loc[1], int):
        idx = loc[1]
        case_id = _case_id_at(raw, idx)
        if case_id is None and isinstance(inp, str) and loc[-1] == "id":
            case_id = inp
        if case_id:
            field = loc[-1] if len(loc) > 2 and loc[-1] != "id" else None
            if field and field != "id":
                return f"case {case_id} ({field})"
            return f"case {case_id}"
        return f"case #{idx + 1}"
    if len(loc) == 1 and isinstance(loc[0], str):
        return str(loc[0])
    if loc[0] == "tasks" and len(loc) >= 2 and isinstance(loc[1], int):
        idx = loc[1]
        task_id = _task_id_at(raw, idx)
        if task_id:
            return f"task {task_id}"
        return f"task #{idx + 1}"
    return ""


def _case_id_at(raw: dict[str, Any] | None, index: int) -> str | None:
    if not raw:
        return None
    cases = raw.get("cases")
    if not isinstance(cases, list) or index >= len(cases):
        return None
    item = cases[index]
    if isinstance(item, dict):
        value = item.get("id")
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _task_id_at(raw: dict[str, Any] | None, index: int) -> str | None:
    if not raw:
        return None
    tasks = raw.get("tasks")
    if not isinstance(tasks, list) or index >= len(tasks):
        return None
    item = tasks[index]
    if isinstance(item, dict):
        value = item.get("id")
        if value is not None and str(value).strip():
            return str(value).strip()
    return None
