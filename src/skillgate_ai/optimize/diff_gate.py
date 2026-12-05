"""Unified diff and candidate shape gates."""

from __future__ import annotations

import difflib
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from skillgate_ai.ingest import ingest_skill
from skillgate_ai.optimize.editable import EditableSet
from skillgate_ai.optimize.gates import ReasonCode


@dataclass(frozen=True)
class DiffStats:
    text: str
    changed_lines: int
    ratio: float
    changed_files: tuple[str, ...]


def _no_newline_marker(old: str, new: str) -> list[str]:
    lines: list[str] = []
    if old and not old.endswith("\n"):
        lines.append("\\ No newline at end of file")
    if new and not new.endswith("\n"):
        lines.append("\\ No newline at end of file")
    return lines


def combined_diff(original: Mapping[str, str], candidate: Mapping[str, str]) -> DiffStats:
    keys: list[str] = []
    if "SKILL.md" in original or "SKILL.md" in candidate:
        keys.append("SKILL.md")
    keys.extend(sorted(k for k in set(original) | set(candidate) if k != "SKILL.md"))
    parts: list[str] = []
    changed_files: list[str] = []
    changed_lines = 0
    for key in keys:
        old = original.get(key, "")
        new = candidate.get(key, "")
        if old == new:
            continue
        changed_files.append(key)
        header = [f"--- a/{key}", f"+++ b/{key}"]
        body = list(
            difflib.unified_diff(
                old.splitlines(),
                new.splitlines(),
                fromfile=f"a/{key}",
                tofile=f"b/{key}",
                lineterm="",
                n=3,
            )
        )
        block_lines = header + body
        parts.append("\n".join(block_lines))
        for line in body:
            if line.startswith(("---", "+++", "@@")):
                continue
            if line.startswith("+") or line.startswith("-"):
                changed_lines += 1
    text = "\n".join(parts)
    if text:
        text += "\n"

    def _line_count(text: str) -> int:
        if not text:
            return 0
        return text.count("\n") + (0 if text.endswith("\n") else 1)

    total_lines = sum(_line_count(original.get(k, "")) for k in original)
    ratio = changed_lines / total_lines if total_lines else 0.0
    return DiffStats(
        text=text,
        changed_lines=changed_lines,
        ratio=ratio,
        changed_files=tuple(changed_files),
    )


def added_lines_per_file(
    original: Mapping[str, str], candidate: Mapping[str, str]
) -> dict[str, list[str]]:
    """Return + body lines per edited file from combined_diff sections."""
    stats = combined_diff(original, candidate)
    out: dict[str, list[str]] = {}
    if not stats.text:
        return out
    current: str | None = None
    for line in stats.text.splitlines():
        if line.startswith("+++ b/"):
            current = line.removeprefix("+++ b/").strip()
            out.setdefault(current, [])
            continue
        if current is None:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            out[current].append(line[1:])
    return out


def check_candidate_shape(
    editable: EditableSet,
    candidate: Mapping[str, str],
    *,
    max_lines: int,
    max_ratio: float,
    skill_name: str,
) -> ReasonCode | None:
    if set(candidate.keys()) != set(editable.files.keys()):
        return ReasonCode.INVALID_SKILL
    for text in candidate.values():
        if "\x00" in text or text == "":
            return ReasonCode.INVALID_SKILL
    orig_name = _skill_name(editable.files.get("SKILL.md", ""))
    cand_name = _skill_name(candidate.get("SKILL.md", ""))
    if orig_name and cand_name and orig_name != cand_name:
        return ReasonCode.INVALID_SKILL
    stats = combined_diff(editable.files, candidate)
    if stats.changed_lines > max_lines or stats.ratio > max_ratio:
        return ReasonCode.DIFF_TOO_LARGE
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / skill_name
        root.mkdir(parents=True)
        for rel, text in candidate.items():
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        try:
            ingest_skill(root, strict=True)
        except (OSError, ValueError, TypeError):
            return ReasonCode.INVALID_SKILL
    return None


def _skill_name(skill_md: str) -> str | None:
    lines = skill_md.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith("name:"):
            return line.split(":", 1)[1].strip().strip('"').strip("'")
    return None
