"""Agent harnesses: Cursor Agent, Codex CLI, and Claude Code in the sandbox workspace."""

from __future__ import annotations

import contextlib
import errno
import json
import re
from collections.abc import Iterator

from afinar.errors import HarnessError
from afinar.harness.base import (
    _CODEX_REJECTED_MODEL,
    _CODEX_SUPPORTED_MODELS,
    CODEX_CHATGPT_DEFAULT,
)
from afinar.harness.diagnostics import AuthFailureCapture, build_auth_diagnostics

_MODEL_ACCESS_ERROR = re.compile(
    r"(?:"
    r"there's an issue with the selected model"
    r"|model not found"
    r"|does not have access to (?:the )?model"
    r"|not available on your plan"
    r"|is not supported when using Codex"
    r"|model is not supported"
    r")",
    re.IGNORECASE,
)


def _claude_model_access_error(stdout: str, stderr: str) -> bool:
    """True when Claude Code refused the chosen/default model on the first request."""
    blob = f"{stdout}\n{stderr}"
    return bool(_MODEL_ACCESS_ERROR.search(blob))


def _claude_model_access_message(model: str | None) -> str:
    named = (model or "").strip()
    if named:
        return f"The agent couldn't use the selected model {named!r}."
    return "The agent couldn't use its default model."


_CLAUDE_MODEL_ACCESS_HINT = "Pass --model with an available alias (for example, --model sonnet)."


def _codex_rejected_chatgpt_model(stdout: str, stderr: str) -> bool:
    blob = f"{stdout}\n{stderr}"
    return "is not supported when using Codex" in blob or bool(_CODEX_REJECTED_MODEL.search(blob))


def _codex_rejected_model(stdout: str, stderr: str) -> tuple[str | None, list[str]]:
    blob = f"{stdout}\n{stderr}"
    match = _CODEX_REJECTED_MODEL.search(blob)
    rejected = match.group(1).strip() if match else None
    accepted: list[str] = []
    listed = _CODEX_SUPPORTED_MODELS.search(blob)
    if listed:
        raw = listed.group(1).strip()
        for part in re.split(r"[,/]| and ", raw):
            name = part.strip().strip(".")
            if name.startswith("gpt-") and name not in accepted:
                accepted.append(name)
    return rejected, accepted


def codex_chatgpt_model_hint(
    model: str | None,
    *,
    accepted: list[str] | None = None,
) -> str:
    rejected = (model or "").strip()
    catalog = [item for item in (accepted or []) if item and item != rejected]
    if not catalog:
        from afinar.harness.agents import CodexCliHarness

        catalog = [item for item in CodexCliHarness.supported_models if item != rejected]
    models = ", ".join(catalog) if catalog else CODEX_CHATGPT_DEFAULT
    return (
        "CLI login rejected that model. "
        f"Pass --model with a supported id ({models}), "
        f"or change model in ~/.codex/config.toml."
    )


_AUTH_FAILURE_RE = re.compile(
    r"unable to fetch user details"
    r"|not logged in"
    r"|not authenticated"
    r"|authentication required"
    r"|please (?:re-?)?log ?in"
    r"|invalid api key",
    re.IGNORECASE,
)

USAGE_LIMIT_MESSAGE = "The agent hit a usage limit. This check cannot run."

MODEL_UNAVAILABLE_MESSAGE = "The agent couldn't use this model. This check cannot run."

_USAGE_LIMIT_RE = re.compile(
    r"ActionRequiredError|Weekly usage limit reached|usage limit reached",
    re.IGNORECASE,
)

# Claude Code provider banner (not generic "session limit" skill prose).
_CLAUDE_SESSION_LIMIT = re.compile(
    r"You've hit your session limit · resets",
    re.IGNORECASE,
)

# Codex banner. On stdout, trusted only inside a JSONL failure event: agents can quote it.
_CODEX_USAGE_LIMIT = re.compile(r"You['\u2019]ve hit your usage limit", re.IGNORECASE)

_MODEL_UNAVAILABLE_RE = re.compile(
    r"cannot use this model(?:\s*:\s*\S+)?",
    re.IGNORECASE,
)


def _usage_limit_payload(payload: str) -> bool:
    if _CLAUDE_SESSION_LIMIT.search(payload):
        return True
    return bool(_USAGE_LIMIT_RE.search(payload))


def _usage_limit_plaintext(text: str) -> bool:
    if _CLAUDE_SESSION_LIMIT.search(text):
        return True
    return bool(_USAGE_LIMIT_RE.search(text) and "usage limit" in text.lower())


def _codex_usage_limited(blob: str) -> bool:
    for line in blob.splitlines():
        if not line.lstrip().startswith("{") or "usage limit" not in line:
            continue
        try:
            obj = json.loads(line, strict=False)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict) or obj.get("type") not in {"error", "turn.failed"}:
            continue
        if _CODEX_USAGE_LIMIT.search(f"{obj.get('message')} {obj.get('error')}"):
            return True
    return False


def usage_limit_message(stdout: str, stderr: str = "", transcript: str = "") -> str | None:
    """Agent quota / usage-limit text is cannot-run, not a quality red."""
    blob = "\n".join(part for part in (stdout, stderr, transcript) if part)
    if not blob:
        return None
    if stderr and (_USAGE_LIMIT_RE.search(stderr) or _CLAUDE_SESSION_LIMIT.search(stderr)):
        return USAGE_LIMIT_MESSAGE
    if _CODEX_USAGE_LIMIT.search(stderr or "") or _codex_usage_limited(blob):
        return USAGE_LIMIT_MESSAGE
    if "ActionRequiredError" in blob:
        return USAGE_LIMIT_MESSAGE
    if _CLAUDE_SESSION_LIMIT.search(blob) or _USAGE_LIMIT_RE.search(blob):
        for line in blob.splitlines():
            text = line.strip()
            if not text.startswith("{"):
                if _usage_limit_plaintext(text):
                    return USAGE_LIMIT_MESSAGE
                continue
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            kind = str(obj.get("type") or "")
            errored = kind == "error" or (kind == "result" and obj.get("is_error") is True)
            if not errored and kind != "error":
                continue
            payload = " ".join(str(obj.get(key) or "") for key in ("message", "error", "result"))
            if _usage_limit_payload(payload):
                return USAGE_LIMIT_MESSAGE
    if re.search(r"Weekly usage limit reached", blob, re.IGNORECASE):
        return USAGE_LIMIT_MESSAGE
    return None


def model_unavailable_message(stdout: str, stderr: str = "", transcript: str = "") -> str | None:
    """Cursor 'Cannot use this model' is cannot-run, not a quality red.

    Claude's 'There's an issue with the selected model' stays on the
    Claude-specific handler so that message is unchanged.
    """
    blob = "\n".join(part for part in (stdout, stderr, transcript) if part)
    if not blob or not _MODEL_UNAVAILABLE_RE.search(blob):
        return None
    if _MODEL_UNAVAILABLE_RE.search(stderr or ""):
        return MODEL_UNAVAILABLE_MESSAGE
    for line in blob.splitlines():
        text = line.strip()
        if not text.startswith("{"):
            if _MODEL_UNAVAILABLE_RE.search(text):
                return MODEL_UNAVAILABLE_MESSAGE
            continue
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        kind = str(obj.get("type") or "")
        errored = kind == "error" or (kind == "result" and obj.get("is_error") is True)
        payload = " ".join(str(obj.get(key) or "") for key in ("message", "error", "result"))
        if (errored or kind == "error") and _MODEL_UNAVAILABLE_RE.search(payload):
            return MODEL_UNAVAILABLE_MESSAGE
    if _MODEL_UNAVAILABLE_RE.search(blob):
        return MODEL_UNAVAILABLE_MESSAGE
    return None


def cannot_run_message(stdout: str, stderr: str = "", transcript: str = "") -> str | None:
    return (
        usage_limit_message(stdout, stderr, transcript)
        or auth_failure_message(stdout, stderr, transcript)
        or model_unavailable_message(stdout, stderr, transcript)
    )


AGENT_PERMISSION_MESSAGE = (
    "The agent was stopped by a file permission error. This check cannot run."
)

_PERMISSION_ERROR_RE = re.compile(
    r"\b(EPERM|EACCES)\b|operation not permitted|permission denied \(os error", re.IGNORECASE
)
# Only these fixed words ever reach the report: the rest of the line can hold private paths.
_PERMISSION_SYSCALL_RE = re.compile(
    r"\b(?:EPERM|EACCES): [a-z ]+, "
    r"(access|bind|chmod|connect|copyfile|link|listen|lstat|mkdir|open|read|rename|rmdir"
    r"|scandir|spawn|stat|symlink|unlink|write)\b"
)
# Cursor and Claude Code end a run with `result`; Codex ends a turn with `turn.*`.
_RUN_FINISHED_EVENTS = ("result", "turn.completed", "turn.failed")
# Claude Code lists execution failures in `errors`.
_ERROR_TEXT_KEYS = ("message", "error", "errors")


def _permission_error_label(text: str) -> str | None:
    match = _PERMISSION_ERROR_RE.search(text)
    if match is None:
        return None
    code = (match.group(1) or ("EACCES" if "denied" in match.group().lower() else "EPERM")).upper()
    syscall = _PERMISSION_SYSCALL_RE.search(text)
    return f"{code} during {syscall.group(1)}" if syscall else code


def permission_crash_detail(stdout: str, stderr: str, returncode: int | None) -> str | None:
    """Label for an EPERM/EACCES that killed the agent CLI before it finished its run.

    Only the CLI's own output counts (plain text or an error it reports about the run), never
    tool output or the agent's answer. A run that ended for any other reason is scored as usual.
    """
    if not returncode:
        return None
    found: str | None = None
    answered = False
    for line in [*stderr.split("\n"), *stdout.split("\n")]:
        text = line.strip()
        if text.startswith("{"):
            try:
                event = json.loads(text)
            except json.JSONDecodeError:
                continue
            kind = event.get("type") if isinstance(event, dict) else None
            answered = answered or kind == "assistant"
            finished = kind in _RUN_FINISHED_EVENTS
            if not finished and kind != "error":
                continue
            failed = (
                kind in ("error", "turn.failed")
                or event.get("is_error") is True
                or str(event.get("subtype") or "").startswith("error")
            )
            # Once the agent has written anything, `result` repeats its last message.
            keys = _ERROR_TEXT_KEYS if answered else (*_ERROR_TEXT_KEYS, "result")
            text = " ".join(str(event.get(key) or "") for key in keys)
            label = _permission_error_label(text) if failed else None
            if finished:
                return label
            found = found or label
            continue
        found = found or _permission_error_label(text)
    return found


AGENT_NOT_STARTED_MESSAGE = "The agent stopped before it started working. This check cannot run."


def raise_if_never_started(stdout: str, returncode: int | None) -> None:
    """An agent CLI that fails before its first event did no work, so there is nothing to score.

    Independent of error wording, which differs by CLI and version. Check stop and skip first:
    they also end the CLI early.
    """
    if not returncode:
        return
    for line in stdout.split("\n"):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type"):
            return
    raise HarnessError(
        AGENT_NOT_STARTED_MESSAGE,
        hint=(
            "Afinar AI did not score this run. Retry it, or run the agent's CLI in a terminal "
            f"to see what is wrong. Exit code: {returncode}."
        ),
        exit_code=2,
    )


def agent_permission_error(detail: str) -> HarnessError:
    return HarnessError(
        AGENT_PERMISSION_MESSAGE,
        hint=f"Afinar AI did not score this run. Retry it. Reported error: {detail}.",
        exit_code=2,
    )


@contextlib.contextmanager
def permission_errors_as_cannot_run() -> Iterator[None]:
    """Turn a PermissionError while preparing, launching, or reading an agent into cannot-run."""
    try:
        yield
    except PermissionError as exc:
        raise agent_permission_error(errno.errorcode.get(exc.errno or 0, "EPERM")) from None


def _raise_if_cannot_run(
    stdout: str,
    stderr: str,
    transcript: str = "",
    *,
    returncode: int | None = None,
    capture: AuthFailureCapture | None = None,
) -> None:
    # First: a CLI that cannot read its own files often also says it is signed out, and the
    # auth report quotes CLI output that holds private paths.
    detail = permission_crash_detail(stdout, stderr, returncode)
    if detail is not None:
        raise agent_permission_error(detail)
    _raise_if_auth_failed(stdout, stderr, transcript, capture=capture)
    quota = usage_limit_message(stdout, stderr, transcript)
    if quota:
        raise HarnessError(
            quota,
            hint="Wait until the agent quota resets, then retry.",
            exit_code=2,
        )
    blocked = model_unavailable_message(stdout, stderr, transcript)
    if blocked is not None:
        raise HarnessError(
            blocked,
            hint="Pick an available model, then retry.",
            exit_code=2,
        )


def auth_failure_message(stdout: str, stderr: str, transcript: str = "") -> str | None:
    """Auth failure in harness stderr or JSONL error events only — not assistant prose."""
    if _AUTH_FAILURE_RE.search(stderr or ""):
        return "The agent is not signed in."
    for source in (stdout or "", transcript or ""):
        for line in source.splitlines():
            text = line.strip()
            if not text.startswith("{"):
                continue
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            kind = str(obj.get("type") or "")
            errored = kind == "error" or (kind == "result" and obj.get("is_error") is True)
            if not errored:
                continue
            blob = " ".join(str(obj.get(key) or "") for key in ("message", "error", "result"))
            if _AUTH_FAILURE_RE.search(blob):
                return "The agent is not signed in."
    return None


def _raise_if_auth_failed(
    stdout: str,
    stderr: str,
    transcript: str = "",
    *,
    capture: AuthFailureCapture | None = None,
) -> None:
    message = auth_failure_message(stdout, stderr, transcript)
    if message is None:
        return
    diagnostics = None
    if capture is not None:
        capture.stdout = stdout
        capture.stderr = stderr
        capture.transcript = transcript
        try:
            diagnostics = build_auth_diagnostics(capture)
        except Exception:  # noqa: BLE001 — diagnostics must not mask auth HarnessError
            diagnostics = {"kind": "auth_failure", "diagnostics_error": True}
    raise HarnessError(
        message,
        hint="Run `afinar login`.",
        exit_code=2,
        diagnostics=diagnostics,
    )
