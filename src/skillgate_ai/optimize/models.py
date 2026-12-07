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


def resolve_train_judge_model(cfg: LLMConfig, judge: str) -> str:
    del cfg
    return resolve_judge_model(judge, None) or judge


def validate_role_models(cfg: OptimizeConfig, *, train_judge_model: str) -> list[str]:
    opt = normalize_model_id(
        f"{cfg.optimizer.cli}:{cfg.optimizer.model}" if cfg.optimizer.cli else cfg.optimizer.model
    )
    train_j = normalize_model_id(train_judge_model)
    if opt and train_j and opt == train_j:
        raise SkillGateError(
            "The optimizer model cannot be the same as the train judge model.",
            exit_code=2,
        )
    return []


def default_llm_config() -> LLMConfig:
    return get_llm_config()
