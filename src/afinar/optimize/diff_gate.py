"""Unified diff and candidate shape gates."""

from __future__ import annotations

import difflib
import os
import shutil
import tempfile
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from afinar.errors import IngestError
from afinar.ingest import ingest_skill
from afinar.optimize.editable import EditableSet


class ReasonCode(StrEnum):
    INVALID_SKILL = "INVALID_SKILL"
    DIFF_TOO_LARGE = "DIFF_TOO_LARGE"
    LEAKAGE = "LEAKAGE"
    DESCRIPTION_ONLY = "DESCRIPTION_ONLY"
    OK = "OK"


@dataclass(frozen=True)
class DiffStats:
    text: str
    changed_lines: int
    ratio: float
    changed_files: tuple[str, ...]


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
        # difflib includes its own ---/+++ lines; avoid duplicating them.
        trimmed = body[2:] if len(body) >= 2 and body[0].startswith("---") else body
        parts.append("\n".join(header + trimmed))
        for line in trimmed:
            if line.startswith(("---", "+++", "@@")):
                continue
            if line.startswith("+") or line.startswith("-"):
                changed_lines += 1
    text = "\n".join(parts)
    if text:
        text += "\n"

    def _line_count(blob: str) -> int:
        if not blob:
            return 0
        return blob.count("\n") + (0 if blob.endswith("\n") else 1)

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


def _split_frontmatter(skill_md: str) -> tuple[str, str]:
    lines = skill_md.splitlines()
    if not lines or lines[0].strip() != "---":
        return "", skill_md
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            return "\n".join(lines[1:idx]), "\n".join(lines[idx + 1 :])
    return "", skill_md


def _skill_name(skill_md: str) -> str | None:
    fm, _ = _split_frontmatter(skill_md)
    for line in fm.splitlines():
        if line.startswith("name:"):
            return line.split(":", 1)[1].strip().strip('"').strip("'")
    return None


@contextmanager
def _afinar_root_scope(root: Path | None) -> Iterator[None]:
    if root is None:
        yield
        return
    prev = os.environ.get("AFINAR_ROOT")
    os.environ["AFINAR_ROOT"] = str(root)
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("AFINAR_ROOT", None)
        else:
            os.environ["AFINAR_ROOT"] = prev


def check_candidate_shape(
    editable: EditableSet,
    candidate: Mapping[str, str],
    *,
    skill_name: str,
    max_lines: int | None = None,
    max_ratio: float | None = None,
    staging_root: Path | None = None,
    require_body_change: bool = True,
) -> ReasonCode | None:
    if set(candidate.keys()) != set(editable.files.keys()):
        return ReasonCode.INVALID_SKILL
    for text in candidate.values():
        if "\x00" in text or text == "":
            return ReasonCode.INVALID_SKILL
    orig_skill = editable.files.get("SKILL.md", "")
    cand_skill = candidate.get("SKILL.md", "")
    orig_name = _skill_name(orig_skill)
    cand_name = _skill_name(cand_skill)
    if orig_name and cand_name and orig_name != cand_name:
        return ReasonCode.INVALID_SKILL
    if require_body_change:
        _, orig_body = _split_frontmatter(orig_skill)
        _, cand_body = _split_frontmatter(cand_skill)
        ref_changed = any(
            k != "SKILL.md" and editable.files.get(k) != candidate.get(k) for k in editable.files
        )
        if orig_body.strip() == cand_body.strip() and not ref_changed:
            return ReasonCode.DESCRIPTION_ONLY
    if max_lines is not None or max_ratio is not None:
        stats = combined_diff(editable.files, candidate)
        if max_lines is not None and stats.changed_lines > max_lines:
            return ReasonCode.DIFF_TOO_LARGE
        if max_ratio is not None and stats.ratio > max_ratio:
            return ReasonCode.DIFF_TOO_LARGE

    tmp_holder: tempfile.TemporaryDirectory[str] | None = None
    if staging_root is not None:
        gate = staging_root
        staging = gate / ".shape-staging" / uuid.uuid4().hex[:12]
        root = staging / "skills" / skill_name
        cleanup = staging
    else:
        tmp_holder = tempfile.TemporaryDirectory(prefix="afinar-shape-")
        gate = Path(tmp_holder.name)
        root = gate / "skills" / skill_name
        cleanup = gate
    try:
        root.mkdir(parents=True)
        for rel, text in candidate.items():
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        with _afinar_root_scope(gate):
            try:
                ingest_skill(root, strict=True)
            except (IngestError, OSError, ValueError, TypeError):
                return ReasonCode.INVALID_SKILL
    finally:
        if tmp_holder is not None:
            tmp_holder.cleanup()
        else:
            shutil.rmtree(cleanup, ignore_errors=True)
    return None
