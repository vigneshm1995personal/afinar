"""Agent skill install directories (env override or default under user home)."""

from __future__ import annotations

from pathlib import Path

from skillgate_ai.compat_env import env_str


def _override_root(suffix: str) -> Path | None:
    env = env_str(suffix)
    return Path(env).expanduser().resolve() if env else None


def cursor_skills_root() -> Path:
    return _override_root("CURSOR_SKILLS") or (Path.home() / ".cursor" / "skills").resolve()


def codex_skills_root() -> Path:
    return _override_root("CODEX_SKILLS") or (Path.home() / ".codex" / "skills").resolve()


def claude_skills_root() -> Path:
    return _override_root("CLAUDE_SKILLS") or (Path.home() / ".claude" / "skills").resolve()
