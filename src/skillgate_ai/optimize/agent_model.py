"""Agent model resolution and harness model listings for optimize."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from skillgate_ai.errors import SkillGateError
from skillgate_ai.harness.agents import (
    ClaudeCodeHarness,
    CodexCliHarness,
    CursorAgentHarness,
)
from skillgate_ai.harness.base import LIVE_HARNESS_NAMES
from skillgate_ai.harness.local import OllamaHarness

AgentModelSource = Literal["flag", "config"]
RoleModelSource = Literal["default", "config", "flag"]

AGENT_HARNESS_NAMES: tuple[str, ...] = ("claude", "cursor-agent", "codex", "ollama")

RUNG_HARNESSES = frozenset(LIVE_HARNESS_NAMES) | {"local"}

_HARNESS_MODELS: dict[str, tuple[str, ...]] = {
    "claude": ClaudeCodeHarness.supported_models,
    "claude-code": ClaudeCodeHarness.supported_models,
    "cursor-agent": CursorAgentHarness.supported_models,
    "cursor": CursorAgentHarness.supported_models,
    "codex": CodexCliHarness.supported_models,
    "ollama": OllamaHarness.supported_models,
    "local": OllamaHarness.supported_models,
}


@dataclass(frozen=True)
class ModelChoice:
    harness: str | None
    model: str
    raw: str

    @property
    def label(self) -> str:
        return f"{self.harness}:{self.model}" if self.harness else self.model


def parse_model_choice(raw: str) -> ModelChoice:
    text = (raw or "").strip()
    if not text:
        raise SkillGateError("Empty ladder rung.", exit_code=2)
    if ":" in text:
        harness_s, model = text.split(":", 1)
        harness_key = harness_s.strip().lower()
        if harness_key in RUNG_HARNESSES:
            harness = harness_key
            if harness == "claude-code":
                harness = "claude"
            elif harness == "local":
                harness = "ollama"
            return ModelChoice(harness=harness, model=model.strip(), raw=text)
    return ModelChoice(harness=None, model=text, raw=text)


def parse_model_list(raw: object) -> tuple[ModelChoice, ...]:
    entries: list[str]
    if isinstance(raw, str):
        entries = [p.strip() for p in raw.split(",")]
    elif isinstance(raw, list):
        entries = [str(x).strip() for x in raw]
    else:
        entries = []
    seen: set[str] = set()
    out: list[ModelChoice] = []
    for entry in entries:
        if not entry:
            continue
        choice = parse_model_choice(entry)
        if choice.label in seen:
            raise SkillGateError(f"Duplicate model in --model-ladder: {choice.label}", exit_code=2)
        seen.add(choice.label)
        out.append(choice)
    return tuple(out)


def supported_models_for_harness(name: str | None) -> tuple[str, ...]:
    return _HARNESS_MODELS.get((name or "").strip().lower(), ())


def missing_agent_model_error(harness: str | None) -> SkillGateError:
    from skillgate_ai.config import get_llm_config
    from skillgate_ai.optimize.prices import resolve_harness_name

    raw = (harness or "").strip().lower()
    name = "" if raw in {"", "auto"} else resolve_harness_name(raw, get_llm_config())
    models = supported_models_for_harness(name)
    if models:
        listing = f"Supported models for {name}: {', '.join(models)}."
    else:
        listing = (
            "Supported models: "
            + "; ".join(
                f"{h}: {', '.join(supported_models_for_harness(h))}" for h in AGENT_HARNESS_NAMES
            )
            + "."
        )
    return SkillGateError(
        "skillgate optimize needs --agent-model (the agent-under-test model) "
        f"or models.agent in evals/optimize.yaml. {listing}",
        hint=(
            "ANTHROPIC_MODEL, CURSOR_MODEL, CODEX_MODEL, SKILLGATE_LOCAL_MODEL and the "
            "Claude CLI default are not used as the optimize agent model."
        ),
        exit_code=2,
    )


def resolve_agent_model(
    cli: Mapping[str, Any],
    models: Mapping[str, object],
    *,
    harness: object,
) -> tuple[str, AgentModelSource]:
    agent_model = str(cli.get("agent_model") or "").strip()
    agent_model_source: AgentModelSource = "flag"
    if not agent_model:
        yaml_agent = models.get("agent")
        agent_model = str(yaml_agent).strip() if yaml_agent is not None else ""
        agent_model_source = "config"
    if not agent_model:
        h = harness if isinstance(harness, str) else None
        raise missing_agent_model_error(h)
    return agent_model, agent_model_source


def merge_yaml_models_with_cli(
    cli: Mapping[str, Any],
    sidecar_models: Mapping[str, object],
    file_models: Mapping[str, object],
) -> tuple[dict[str, object], RoleModelSource]:
    models = dict(sidecar_models)
    models.update(file_models)
    optimizer_source: RoleModelSource = "default"
    if "optimizer" in file_models or "optimizer" in sidecar_models:
        optimizer_source = "config"
    if cli.get("optimizer_model"):
        models["optimizer"] = cli["optimizer_model"]
        optimizer_source = "flag"
    return models, optimizer_source


def _coerce_float(val: Any, default: float) -> float:
    if val is None:
        return default
    return float(val)


def resolve_agent_run_usd(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, object],
    sidecar: Mapping[str, object],
) -> float | None:
    agent_run_usd_raw = cli.get("agent_run_usd")
    if agent_run_usd_raw is None:
        defaults_f = file_cfg.get("defaults")
        defaults_s = sidecar.get("defaults")
        file_defaults = defaults_f if isinstance(defaults_f, dict) else {}
        side_defaults = defaults_s if isinstance(defaults_s, dict) else {}
        ar = file_defaults.get("agent_run_usd")
        if ar is None:
            ar = side_defaults.get("agent_run_usd")
        agent_run_usd_raw = ar
    if agent_run_usd_raw is None:
        return None
    agent_run_usd = _coerce_float(agent_run_usd_raw, 0)
    if agent_run_usd < 0 or agent_run_usd > 50:
        raise SkillGateError("--agent-run-usd must be between 0 and 50.", exit_code=2)
    return agent_run_usd
