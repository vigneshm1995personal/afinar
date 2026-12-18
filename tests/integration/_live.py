"""Live smoke helpers. Pure functions; no network."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from afinar.compat_env import legacy_name, new_name

LIVE_HARNESS_NAMES: tuple[str, ...] = ("cursor-agent", "claude", "codex")
_ALIASES = {
    "cursor": "cursor-agent",
    "cursor-agent": "cursor-agent",
    "agent": "cursor-agent",
    "claude": "claude",
    "claude-code": "claude",
    "codex": "codex",
}
SMOKE_SKILL = "smoke-echo"
SMOKE_CASE_ID = "smoke-echo-write"
SMOKE_TOKEN = "AFINAR-SMOKE-OK"


def live_smoke_enabled(env: Mapping[str, str]) -> bool:
    return env.get(new_name("LIVE_SMOKE")) == "1" or env.get(legacy_name("LIVE_SMOKE")) == "1"


def parse_live_harnesses(raw: str | None) -> list[str]:
    """Comma list → canonical names in LIVE_HARNESS_NAMES order. Blank → all three."""
    if not raw or not str(raw).strip():
        return list(LIVE_HARNESS_NAMES)
    names: list[str] = []
    for piece in str(raw).split(","):
        name = _ALIASES.get(piece.strip().lower())
        if name is None:
            raise ValueError(
                f"Unknown harness {piece.strip()!r} in AFINAR_LIVE_SMOKE_HARNESSES; "
                "use cursor-agent, claude, codex."
            )
        if name not in names:
            names.append(name)
    return [h for h in LIVE_HARNESS_NAMES if h in names]


def live_smoke_root(env: Mapping[str, str]) -> Path | None:
    """Keyed workspace root from AFINAR_LIVE_SMOKE_ROOT (legacy alias via compat_env)."""
    for key in (new_name("LIVE_SMOKE_ROOT"), legacy_name("LIVE_SMOKE_ROOT")):
        raw = (env.get(key) or "").strip()
        if raw:
            path = Path(raw)
            return path if path.is_dir() else None
    return None


def harness_binary(name: str, env: Mapping[str, str]) -> str | None:
    from afinar.harness.bins import (
        _resolve_agent_bin,
        _resolve_claude_bin,
        _resolve_codex_bin,
    )

    if name == "cursor-agent":
        return _resolve_agent_bin(env.get("CURSOR_AGENT_BIN", "agent"))
    if name == "claude":
        return _resolve_claude_bin(env.get("CLAUDE_BIN", "claude"))
    if name == "codex":
        return _resolve_codex_bin(env.get("CODEX_BIN", "codex"))
    return None


def live_child_env(real_env: Mapping[str, str], *, root: Path) -> dict[str, str]:
    child = {k: v for k, v in real_env.items() if v}
    child[new_name("ROOT")] = str(root)
    child[legacy_name("ROOT")] = str(root)
    if "HOME" in real_env and real_env["HOME"]:
        child["HOME"] = real_env["HOME"]
        child["USERPROFILE"] = real_env.get("USERPROFILE") or real_env["HOME"]
    if "CODEX_HOME" in real_env and real_env["CODEX_HOME"]:
        child["CODEX_HOME"] = real_env["CODEX_HOME"]
    elif "CODEX_HOME" in child:
        del child["CODEX_HOME"]
    child.pop("CURSOR_API_KEY", None)
    child.pop("ANTHROPIC_API_KEY", None)
    child.pop("OPENAI_API_KEY", None)
    return child


def write_smoke_pack(dest: Path, *, with_instructions: bool = True) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    body = (
        "---\n"
        "name: smoke-echo\n"
        "description: Writes the confirmation word AFINAR-SMOKE-OK to output/smoke.txt "
        "when asked to run the smoke echo.\n"
        "---\n"
    )
    if with_instructions:
        body += (
            "# smoke-echo\n\n"
            "When asked to run the smoke echo, create `output/smoke.txt` containing "
            "exactly `AFINAR-SMOKE-OK`.\n"
        )
    else:
        body += "# smoke-echo\n"
    (dest / "SKILL.md").write_text(body, encoding="utf-8")
    (dest / "evals" / "history").mkdir(parents=True, exist_ok=True)
    if with_instructions:
        cases = (
            "schema: 1\n"
            "skill: smoke-echo\n"
            "cases:\n"
            "  - id: smoke-echo-write\n"
            "    status: pinned\n"
            '    prompt: "Run the smoke echo skill: write AFINAR-SMOKE-OK to output/smoke.txt"\n'
            "    should_trigger: true\n"
            "    contains:\n"
            "      - AFINAR-SMOKE-OK\n"
        )
        (dest / "evals" / "cases.yaml").write_text(cases, encoding="utf-8")
    return dest
