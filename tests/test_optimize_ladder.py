from __future__ import annotations

import pytest

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.config import parse_ladder_rung, parse_ladder_rungs


def test_parse_ladder_rung_syntax() -> None:
    r = parse_ladder_rung("ollama:qwen3.5:9b")
    assert r.harness == "ollama" and r.model == "qwen3.5:9b"
    r = parse_ladder_rung("claude-code:x")
    assert r.harness == "claude" and r.model == "x"
    r = parse_ladder_rung("local:m")
    assert r.harness == "ollama" and r.model == "m"
    r = parse_ladder_rung("qwen3.5:9b")
    assert r.harness is None and r.model == "qwen3.5:9b"
    r = parse_ladder_rung("claude-haiku-5-5")
    assert r.harness is None and r.model == "claude-haiku-5-5"
    with pytest.raises(SkillGateError, match="Duplicate"):
        parse_ladder_rungs(["a", "a"], goal="ladder")
