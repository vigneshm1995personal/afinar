"""build_config wrapper that supplies a default optimize agent model."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from skillgate_ai.optimize.config import OptimizeConfig, build_config

DEFAULT_TEST_AGENT_MODEL = "claude-haiku-5-5"
UNPRICED_AGENT_MODEL = "unpriced-test-model"


def build_cfg(pack: Path, cli: Mapping[str, Any] | None = None, **overrides: Any) -> OptimizeConfig:
    merged: dict[str, Any] = {**(cli or {}), **overrides}
    merged.setdefault("agent_model", DEFAULT_TEST_AGENT_MODEL)
    merged.setdefault("parallel", 1)
    return build_config(pack, merged)
