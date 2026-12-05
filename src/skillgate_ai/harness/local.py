"""Local-model agent: Claude Code CLI against a loopback Ollama endpoint."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import skillgate_ai.harness.bins as bins
import skillgate_ai.harness.selection as selection
from skillgate_ai.config import LLMConfig
from skillgate_ai.errors import HarnessError
from skillgate_ai.harness.base import _AGENT_INSTALL, HarnessResult, harness_usage
from skillgate_ai.harness.commands import (
    _CLAUDE_PREAMBLE,
    _CLAUDE_WORKSPACE_TOOLS,
    _claude_code_exec_command,
    _sandbox_run,
)
from skillgate_ai.harness.messages import _raise_if_cannot_run
from skillgate_ai.harness.prompts import _agent_prompt
from skillgate_ai.harness.transcripts import (
    _claude_used_model,
    _cursor_transcript,
    _jsonl_spans,
)
from skillgate_ai.ingest import Skill
from skillgate_ai.sandbox import Sandbox
from skillgate_ai.scorers import TriggerEvidence

LOCAL_HARNESS = "ollama"
LOCAL_ALIASES = frozenset({"ollama", "local"})
LOCAL_MIN_TIMEOUT_SEC = 900
LOCAL_PROBE_TIMEOUT_SEC = 2.0
# S105: placeholder token for Claude Code; Ollama does not use it
LOCAL_AUTH_TOKEN = "ollama"  # noqa: S105
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_OLLAMA_INSTALL = "brew install ollama"

_MODEL_NOT_FOUND = re.compile(
    r"model ['\"]?[^'\"\s]+['\"]? not found|not found, try pulling",
    re.I,
)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def validate_local_endpoint(raw: str) -> str:
    parsed = urllib.parse.urlsplit(raw.strip())
    if parsed.scheme not in {"http", "https"}:
        raise _endpoint_error()
    host = parsed.hostname
    if host not in _LOOPBACK_HOSTS:
        raise _endpoint_error()
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise _endpoint_error()
    if parsed.path not in {"", "/"}:
        raise _endpoint_error()
    if parsed.query or parsed.fragment:
        raise _endpoint_error()
    return f"{parsed.scheme}://{parsed.netloc}"


def _endpoint_error() -> HarnessError:
    return HarnessError(
        "SKILLGATE_LOCAL_ENDPOINT must point at this machine.",
        hint=(
            "Use http://127.0.0.1:11434 (localhost, 127.0.0.1 or ::1 only). "
            "Remote hosts are refused so no data leaves the machine."
        ),
        exit_code=2,
    )


def list_local_models(endpoint: str) -> list[str]:
    url = f"{endpoint.rstrip('/')}/api/tags"
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
    )
    request = urllib.request.Request(url, method="GET")  # noqa: S310 - loopback URL validated
    try:
        with opener.open(request, timeout=LOCAL_PROBE_TIMEOUT_SEC) as response:
            payload = json.loads(response.read().decode())
    except (
        urllib.error.URLError,
        OSError,
        TimeoutError,
        ValueError,
        json.JSONDecodeError,
    ) as exc:
        raise _unreachable_error(endpoint) from exc
    models = payload.get("models") or []
    names: list[str] = []
    for item in models:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if isinstance(name, str) and name:
            names.append(name)
    return names


def _unreachable_error(endpoint: str) -> HarnessError:
    return HarnessError(
        f"Ollama is not reachable at {endpoint}.",
        hint="Start it: `ollama serve` (install: `brew install ollama`).",
        exit_code=2,
    )


def local_model_present(model: str, names: list[str]) -> bool:
    if model in names:
        return True
    if ":" not in model:
        return f"{model}:latest" in names
    return False


def require_local_model(cfg: LLMConfig) -> tuple[str, str]:
    endpoint = validate_local_endpoint(cfg.local_endpoint)
    model = (cfg.local_model or "").strip()
    if not model:
        raise HarnessError(
            "The local agent needs a model.",
            hint="Pass --model <name>, e.g. --model qwen3.5:9b (see `ollama list`).",
            exit_code=2,
        )
    names = list_local_models(endpoint)
    if not local_model_present(model, names):
        raise HarnessError(
            f"Model {model!r} is not pulled in Ollama.",
            hint=f"Run: ollama pull {model}",
            exit_code=2,
        )
    return endpoint, model


def local_ready(cfg: LLMConfig) -> bool:
    try:
        require_local_model(cfg)
    except HarnessError:
        return False
    return bins._resolve_claude_bin(cfg.claude_bin) is not None


def local_child_env(workspace: Path, *, endpoint: str, model: str, task: str) -> dict[str, str]:
    home = workspace / ".skillgate" / "claude-home"
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    loopback = "127.0.0.1,localhost,::1"
    return {
        "SKILLGATE_TASK": task,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1",
        "ANTHROPIC_BASE_URL": endpoint,
        "ANTHROPIC_AUTH_TOKEN": LOCAL_AUTH_TOKEN,
        "ANTHROPIC_MODEL": model,
        "ANTHROPIC_SMALL_FAST_MODEL": model,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "DISABLE_AUTOUPDATER": "1",
        "API_TIMEOUT_MS": str(LOCAL_MIN_TIMEOUT_SEC * 1000),
        "NO_PROXY": loopback,
        "no_proxy": loopback,
        "HTTP_PROXY": "",
        "HTTPS_PROXY": "",
        "http_proxy": "",
        "https_proxy": "",
    }


class OllamaHarness:
    """Claude Code CLI against a loopback Ollama `/v1/messages` endpoint."""

    name = "ollama"
    supported_models: tuple[str, ...] = ("qwen3.5:9b",)
    min_timeout_sec = LOCAL_MIN_TIMEOUT_SEC

    def __init__(self, cfg: LLMConfig):
        self.cfg = cfg

    def run(
        self,
        sandbox: Sandbox,
        prompt: str,
        skills: list[Skill],
        timeout_sec: int,
    ) -> HarnessResult:
        from skillgate_ai.harness.base import AUTH_LOCAL

        endpoint, model = require_local_model(self.cfg)
        binary = bins._resolve_claude_bin(self.cfg.claude_bin)
        if binary is None:
            raise HarnessError(
                "Code agent CLI was not found (`claude`).",
                hint=(
                    f"Install this agent's CLI with `{_AGENT_INSTALL['claude']}`, "
                    "or set CLAUDE_BIN."
                ),
            )
        agent_prompt = _agent_prompt(sandbox.workspace, prompt, skills, native_claude=True)
        command = _claude_code_exec_command(
            binary,
            _CLAUDE_PREAMBLE + agent_prompt,
            model=model,
            tools=_CLAUDE_WORKSPACE_TOOLS,
        )
        env = local_child_env(sandbox.workspace, endpoint=endpoint, model=model, task=prompt)
        proc = _sandbox_run(sandbox, command, env=env, timeout=timeout_sec)
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        _raise_if_cannot_run(stdout, stderr)
        combined = f"{stdout}\n{stderr}"
        if _MODEL_NOT_FOUND.search(combined):
            raise HarnessError(
                f"Ollama could not load {model!r}.",
                hint=f"Run: ollama pull {model}",
                exit_code=2,
            )
        transcript = _cursor_transcript(stdout, stderr)
        spans = _jsonl_spans(stdout)
        selected, read_paths = selection._resolve_trigger_evidence(
            sandbox.workspace,
            transcript,
            skills,
            stdout=stdout,
            spans=spans,
        )
        selection._write_selection(sandbox.workspace, selected)
        return HarnessResult(
            trigger=TriggerEvidence(
                selected_skill=selected,
                read_paths=read_paths,
                transcript=transcript,
            ),
            stdout=proc.stdout,
            stderr=proc.stderr,
            transcript=transcript,
            spans=spans,
            returncode=proc.returncode,
            usage=harness_usage(stdout),
            auth_mode=AUTH_LOCAL,
            model=_claude_used_model(stdout) or model,
        )
