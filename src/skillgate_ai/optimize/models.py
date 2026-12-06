"""Model id normalization and optimizer≠judge validation."""

from __future__ import annotations

import re

from skillgate_ai.config import LLMConfig, get_llm_config
from skillgate_ai.errors import SkillGateError
from skillgate_ai.judge_setup import resolve_model as resolve_judge_model
from skillgate_ai.optimize.config import OptimizeConfig

EFFORT_SUFFIXES = (
    "-xhigh",
    "-high",
    "-medium",
    "-low",
    "-minimal",
    "-max",
    "-thinking",
    "-fast",
)


def normalize_model_id(raw: str) -> str:
    text = (raw or "").strip()
    if ":" in text and text.split(":", 1)[0] in {"claude", "cursor-agent"}:
        text = text.split(":", 1)[1]
    text = text.strip().lower()
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    date_suffix = re.search(r"-\d{8}$", text)
    if date_suffix and text.startswith("claude-"):
        text = text[: date_suffix.start()]
    for suf in EFFORT_SUFFIXES:
        if text.endswith(suf):
            text = text[: -len(suf)]
            break
    return text


def _family(model: str) -> str:
    base = normalize_model_id(model)
    if base.startswith("grok-"):
        parts = base.split("-")
        return "-".join(parts[:2]) if len(parts) >= 2 else base
    if base.startswith("claude-"):
        parts = base.split("-")
        return "-".join(parts[:3]) if len(parts) >= 3 else base
    return base.split("-")[0] if base else ""


def resolve_train_judge_model(cfg: LLMConfig, judge: str) -> str:
    del cfg
    return resolve_judge_model(judge, None) or judge


def validate_role_models(cfg: OptimizeConfig, *, train_judge_model: str) -> list[str]:
    warnings: list[str] = []
    opt = normalize_model_id(
        f"{cfg.optimizer.cli}:{cfg.optimizer.model}" if cfg.optimizer.cli else cfg.optimizer.model
    )
    train_j = normalize_model_id(train_judge_model)
    held = normalize_model_id(cfg.held_out_judge.model)
    agent = normalize_model_id(cfg.agent_model or "")

    if opt and train_j and opt == train_j:
        raise SkillGateError(
            "The optimizer model cannot be the same as the train judge model.",
            exit_code=2,
        )
    if opt and held and _family(opt) == _family(held) and opt == held:
        raise SkillGateError(
            "The optimizer and held-out judge must not use the same model.",
            exit_code=2,
        )
    if "grok" in opt and "grok" in held and opt != held and _family(opt) == _family(held):
        raise SkillGateError(
            "Grok optimizer and Grok held-out judge must differ in effort tier.",
            exit_code=2,
        )
    if held and train_j and normalize_model_id(held) == normalize_model_id(train_j):
        raise SkillGateError(
            "The held-out judge cannot be the same as the train judge model.",
            exit_code=2,
        )
    if agent and held and _family(agent) == _family(held):
        warnings.append(
            "Agent-under-test model is the same family as the held-out judge; "
            "results may correlate."
        )
    if cfg.held_out_judge.provider is None:
        warnings.append(
            f"Held-out judge {cfg.held_out_judge.cli}:{cfg.held_out_judge.model} is a reasoning "
            "CLI model (opt-in). Skill Gate checks are judged by decision models; "
            "use --held-out-judge openrouter:cloudflare/clef (default), clef or clef-flash."
        )
    return warnings


def default_llm_config() -> LLMConfig:
    return get_llm_config()
