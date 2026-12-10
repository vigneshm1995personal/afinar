"""Deterministic template lint for SKILL.md and related text files (public API)."""

from __future__ import annotations

from afinar.lint.finding import LintFinding
from afinar.lint.patterns import (
    EXCERPT_MAX,
    MAX_FILE_BYTES,
    RULE_IDS,
    SCAN_DIRS,
    TEXT_SUFFIXES,
)
from afinar.lint.scan import lint_skill as lint_skill
from afinar.lint.scan import lint_text as lint_text

__all__ = (
    "EXCERPT_MAX",
    "LintFinding",
    "MAX_FILE_BYTES",
    "RULE_IDS",
    "SCAN_DIRS",
    "TEXT_SUFFIXES",
    "lint_skill",
    "lint_text",
)
