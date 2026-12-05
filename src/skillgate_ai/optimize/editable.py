"""Editable file set for optimize candidates."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from skillgate_ai.errors import SkillGateError

EDITABLE_SUFFIXES = (".md", ".txt")
EXCLUDED_TOP = ("evals", "versions", "scripts", ".git", ".skillgate")
MAX_FILE_BYTES = 256 * 1024
PathErrorCode = Literal[
    "absolute",
    "parent_ref",
    "excluded_dir",
    "symlink",
    "not_in_editable_set",
    "not_text",
]


class EditPathError(ValueError):
    def __init__(self, code: PathErrorCode, path: str) -> None:
        super().__init__(f"{code}:{path}")
        self.code = code
        self.path = path


@dataclass(frozen=True)
class EditableSet:
    files: Mapping[str, str]
    total_lines: int
    not_editable: tuple[str, ...]


def _is_text(blob: bytes) -> bool:
    return b"\x00" not in blob


def load_editable_set(pack: Path) -> EditableSet:
    pack = pack.resolve()
    files: dict[str, str] = {}
    skipped: list[str] = []

    def maybe_add(rel: str, path: Path) -> None:
        if path.is_symlink() or any(part.startswith(".") for part in Path(rel).parts):
            skipped.append(rel)
            return
        if path.suffix not in EDITABLE_SUFFIXES:
            skipped.append(rel)
            return
        try:
            blob = path.read_bytes()
        except OSError:
            skipped.append(rel)
            return
        if len(blob) > MAX_FILE_BYTES or not _is_text(blob):
            skipped.append(rel)
            return
        real = os.path.realpath(path)
        if not str(real).startswith(str(pack) + os.sep):
            skipped.append(rel)
            return
        files[rel] = blob.decode("utf-8")

    skill = pack / "SKILL.md"
    if skill.is_file() and not skill.is_symlink():
        maybe_add("SKILL.md", skill)
    ref = pack / "reference"
    if ref.is_dir():
        for path in sorted(ref.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(pack).as_posix()
            maybe_add(rel, path)

    ordered: dict[str, str] = {}
    if "SKILL.md" in files:
        ordered["SKILL.md"] = files["SKILL.md"]
    for key in sorted(k for k in files if k != "SKILL.md"):
        ordered[key] = files[key]
    total_lines = sum(
        text.count("\n") + (0 if text.endswith("\n") or not text else 1)
        for text in ordered.values()
    )
    return EditableSet(files=ordered, total_lines=total_lines, not_editable=tuple(sorted(skipped)))


def check_edit_path(rel: str, editable: EditableSet, *, pack: Path) -> str:
    raw = rel.replace("\\", "/")
    if raw.startswith("/") or raw.startswith("~") or (len(raw) > 1 and raw[1] == ":"):
        raise EditPathError("absolute", rel)
    if (
        not raw
        or raw.startswith(".")
        or "/../" in f"/{raw}/"
        or raw.endswith("/..")
        or ".." in Path(raw).parts
    ):
        raise EditPathError("parent_ref", rel)
    top = raw.split("/", 1)[0]
    if top in EXCLUDED_TOP:
        raise EditPathError("excluded_dir", rel)
    (pack / raw).resolve()
    check = pack / raw
    if check.is_symlink() or any(p.is_symlink() for p in check.parents if p != pack):
        raise EditPathError("symlink", rel)
    if raw not in editable.files:
        raise EditPathError("not_in_editable_set", rel)
    return raw


def apply_edits(
    base: Mapping[str, str],
    edits: Mapping[str, str],
    editable: EditableSet,
    *,
    pack: Path,
) -> dict[str, str]:
    out = dict(base)
    for rel, text in edits.items():
        norm = check_edit_path(rel, editable, pack=pack)
        out[norm] = text
    return out


def load_candidate(path: Path, editable: EditableSet, *, pack: Path) -> dict[str, str]:
    path = path.expanduser().resolve()
    if path.is_file():
        text = path.read_text(encoding="utf-8")
        return apply_edits(dict(editable.files), {"SKILL.md": text}, editable, pack=pack)
    if not path.is_dir():
        raise SkillGateError(f"Not a candidate path: {path}", exit_code=2)
    base = dict(editable.files)
    edits: dict[str, str] = {}
    for rel in editable.files:
        cand = path / rel
        if cand.is_file():
            if not cand.is_relative_to(path):
                raise SkillGateError(f"Bad candidate path: {cand}", exit_code=2)
            edits[rel] = cand.read_text(encoding="utf-8")
    for extra in path.rglob("*"):
        if not extra.is_file():
            continue
        rel = extra.relative_to(path).as_posix()
        if rel not in editable.files and extra.read_text(encoding="utf-8") != "":
            try:
                check_edit_path(rel, editable, pack=pack)
            except EditPathError as exc:
                raise SkillGateError(
                    f"Candidate contains non-editable file: {rel} ({exc.code})",
                    exit_code=2,
                ) from exc
    return apply_edits(base, edits, editable, pack=pack)


def candidate_sha(files: Mapping[str, str]) -> str:
    h = hashlib.sha256()
    for key in sorted(files):
        h.update(key.encode())
        h.update(b"\0")
        h.update(files[key].encode())
        h.update(b"\0")
    return h.hexdigest()


def changed_paths(original: Mapping[str, str], candidate: Mapping[str, str]) -> tuple[str, ...]:
    return tuple(sorted(k for k in original if original.get(k) != candidate.get(k)))
