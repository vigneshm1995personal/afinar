"""Editable file set for optimize candidates (SKILL.md and reference/ text files)."""

from __future__ import annotations

import hashlib
import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from afinar.compat_paths import PROJECT_DIRNAMES

EDITABLE_SUFFIXES = (".md", ".txt")
EXCLUDED_TOP = ("evals", "versions", "scripts", ".git", *PROJECT_DIRNAMES)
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
    return EditableSet(
        files=ordered,
        total_lines=total_lines,
        not_editable=tuple(sorted(skipped)),
    )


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


_COPY_SKIP_DIRS = frozenset({".git", "__pycache__", *PROJECT_DIRNAMES})
_COPY_SKIP_FILES = frozenset({".DS_Store", ".env"})


def copy_pack_tree(
    src: Path,
    dest: Path,
    *,
    include_evals: bool = True,
) -> None:
    """Copy a skill pack safely without following symlinks, dot-dirs, .env, or evals/history."""
    src_resolved = src.resolve()
    dest_resolved = dest.resolve()
    if (
        dest_resolved == src_resolved
        or dest_resolved.is_relative_to(src_resolved)
        or src_resolved.is_relative_to(dest_resolved)
    ):
        raise ValueError(f"Refusing overlapping pack copy: {src_resolved} -> {dest_resolved}")
    if dest.exists():
        shutil.rmtree(dest)

    def _ignore(directory: str, names: list[str]) -> set[str]:
        dir_path = Path(directory)
        try:
            rel = dir_path.resolve().relative_to(src_resolved)
        except ValueError:
            return set(names)
        ignored: set[str] = set()
        for name in names:
            item = dir_path / name
            if item.is_symlink():
                ignored.add(name)
                continue
            if name in _COPY_SKIP_DIRS or name in _COPY_SKIP_FILES or name.startswith(".env."):
                ignored.add(name)
                continue
            if not include_evals and rel == Path(".") and name == "evals":
                ignored.add(name)
                continue
            if rel == Path("evals") and name == "history":
                ignored.add(name)
        return ignored

    shutil.copytree(src_resolved, dest_resolved, ignore=_ignore)
