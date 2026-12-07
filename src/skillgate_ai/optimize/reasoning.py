"""Builtin vs authored judge questions for held-out leak protection."""

from __future__ import annotations

from skillgate_ai.judge_spec.model import RESERVED_IDS


def is_default_reasoning_question(q: object) -> bool:
    """True for Skill Gate builtin scoring questions (not pack-authored extras)."""
    builtin = getattr(q, "builtin", None)
    if builtin is True:
        return True
    qid = str(getattr(q, "id", "") or "").strip()
    if not qid:
        return False
    return qid in RESERVED_IDS
