"""Lint finding model and slot-name helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from afinar.lint.patterns import (
    ANGLE,
    EXAMPLE_MARKER,
    EXCERPT_MAX,
    HTML_TAG,
    LABEL_PREFIX,
    MUSTACHE,
    SINGULARIZE,
    SQUARE,
)


@dataclass(frozen=True)
class LintFinding:
    rule_id: str
    file: str
    line: int
    excerpt: str
    slot_name: str
    severity: Literal["warn"] = "warn"

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "file": self.file,
            "line": self.line,
            "excerpt": self.excerpt,
            "slot_name": self.slot_name,
            "severity": self.severity,
        }


def excerpt(line: str) -> str:
    stripped = line.strip()
    if len(stripped) <= EXCERPT_MAX:
        return stripped
    return stripped[: EXCERPT_MAX - 1] + "…"


def normalize_slot(text: str) -> str:
    cleaned = " ".join(text.lower().split()).strip(" \t\n\r.,;:!?\"'")
    if len(cleaned) > 40:
        cleaned = cleaned[:40].rstrip()
    return cleaned or "slot"


def is_example_label(label: str) -> bool:
    return bool(EXAMPLE_MARKER.match(label.strip()))


def singularize_noun(noun: str) -> str:
    low = noun.lower().strip()
    if low in SINGULARIZE:
        return SINGULARIZE[low]
    if low.endswith("s"):
        return low.rstrip("s")
    return low


def placeholder_candidates(line: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for m in ANGLE.finditer(line):
        inner = m.group(1)
        if HTML_TAG.match(inner.strip()):
            continue
        low = inner.strip().lower()
        if low.startswith(("http://", "https://", "!--", "mailto:")):
            continue
        out.append(("angle", inner, m.group(0)))
    for m in SQUARE.finditer(line):
        inner = m.group(1)
        if inner in (" ", "x", "X"):
            continue
        if re.match(r"^\^?\d+$", inner.strip()):
            continue
        out.append(("square", inner, m.group(0)))
    for m in MUSTACHE.finditer(line):
        out.append(("mustache", m.group(1), m.group(0)))
    return out


def slot_from_placeholder_inner(inner: str) -> str | None:
    inner_stripped = inner.strip()
    if EXAMPLE_MARKER.match(inner_stripped):
        return None
    if ":" not in inner_stripped:
        return None
    label, _rest = inner_stripped.split(":", 1)
    label = label.strip()
    if not label or is_example_label(label):
        return None
    if re.search(r"\be\.?g\.?$", label, re.I):
        return None
    return normalize_slot(label)


def heading_for_slot(heading: str) -> str:
    head = heading.strip()
    if re.match(r"^(?:example|sample)\s*$", head, re.I):
        return ""
    return re.sub(r"^(?:example|sample)\b\s*", "", head, flags=re.I).strip()


def slot_name(line: str, inner: str, heading: str, *, tl03_noun: str | None = None) -> str:
    from_ph = slot_from_placeholder_inner(inner)
    if from_ph:
        return from_ph
    lm = LABEL_PREFIX.match(line)
    if lm and not is_example_label(lm.group(1)):
        return normalize_slot(lm.group(1))
    if tl03_noun:
        return normalize_slot(singularize_noun(tl03_noun))
    head = heading_for_slot(heading)
    if head:
        return normalize_slot(head)
    return "slot"


def line_heading_update(line: str, stack: list[tuple[int, str]]) -> None:
    from afinar.lint.patterns import HEADING

    hm = HEADING.match(line)
    if not hm:
        return
    level = len(hm.group(1))
    while stack and stack[-1][0] >= level:
        stack.pop()
    stack.append((level, hm.group(2).strip()))
