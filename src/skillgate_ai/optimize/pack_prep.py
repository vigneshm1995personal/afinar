"""Sandbox pack copies and in-memory normalization."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from skillgate_ai.case_pack.models import PackCase
from skillgate_ai.case_pack.store import _dump_pack, load_case_pack
from skillgate_ai.errors import SkillGateError

if TYPE_CHECKING:
    from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.paths import pack_file_at


def _cases(data: dict[str, object]) -> list[object]:
    raw = data.get("cases")
    return raw if isinstance(raw, list) else []


EXCLUDED_DIRS = ("versions", ".git", ".skillgate", "evals/history")
_RUBRIC_RE = re.compile(r"\b(PASS|FAIL)\b")
EDITABLE_EXCLUDED = ("evals", "versions", "scripts", ".git", ".skillgate")


@dataclass(frozen=True)
class Normalization:
    notes: tuple[str, ...]
    excluded_dirs: tuple[str, ...]


def snapshot_source(pack: Path) -> dict[str, str]:
    pack = pack.resolve()
    out: dict[str, str] = {}
    for path in pack.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(pack).as_posix()
        if any(rel == d or rel.startswith(d + "/") for d in EXCLUDED_DIRS):
            continue
        out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _normalize_raw(raw: dict[str, object], notes: list[str]) -> dict[str, object]:
    data = dict(raw)
    if data.get("schema") is None:
        data["schema"] = 1
        notes.append("Added schema: 1.")
    golden_moves = 0
    for case in _cases(data):
        if not isinstance(case, dict):
            continue
        if case.get("status") is None:
            case["status"] = "pinned"
        g = case.get("golden")
        if isinstance(g, dict) and isinstance(g.get("path"), str):
            p = g["path"].replace("\\", "/")
            if p.startswith("evals/golden/"):
                g["path"] = "evals/goldens/" + p.split("/", 3)[-1]
                golden_moves += 1
        contains = case.get("contains") or []
        rubric_like = False
        for item in contains if isinstance(contains, list) else []:
            text = str(item)
            if len(text) > 200 or _RUBRIC_RE.search(text):
                rubric_like = True
                break
        if rubric_like and not case.get("pass_rubric"):
            joined = " ".join(str(x) for x in contains)
            case["pass_rubric"] = joined
            case["contains"] = []
    if golden_moves:
        notes.append(f"Moved {golden_moves} golden path(s) to evals/goldens/.")
    auto_pinned = 0
    for case in _cases(data):
        if isinstance(case, dict) and case.get("status") is None:
            auto_pinned += 1
    if auto_pinned:
        notes.append(f"Auto-pinned {auto_pinned} case(s).")
    return data


def load_source_cases(pack: Path) -> tuple[dict[str, object], Normalization]:
    pack = pack.resolve()
    cases_path = pack / "evals" / "cases.yaml"
    if not cases_path.is_file():
        raise SkillGateError("Missing evals/cases.yaml.", exit_code=2)
    raw = yaml.safe_load(cases_path.read_text(encoding="utf-8")) or {}
    notes: list[str] = []
    before_notes = len(notes)
    normalized = _normalize_raw(raw, notes)
    if before_notes == len(notes) and pack.name == "payroll-prep":
        pass
    norm = Normalization(notes=tuple(notes), excluded_dirs=EXCLUDED_DIRS)
    return normalized, norm


def _case_files(pack: Path, case: PackCase) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for f in case.input.files:
        src = pack_file_at(pack, f.src)
        if src.is_file():
            files[f.src] = src.read_bytes()
    if case.golden and case.golden.path:
        gp = pack_file_at(pack, case.golden.path)
        if gp.is_file():
            files[case.golden.path] = gp.read_bytes()
    return files


def _eval_root_for_pack(dest: Path) -> Path | None:
    dest = dest.resolve()
    if dest.parent.name == "skills":
        return dest.parent.parent
    return None


@contextmanager
def _skillgate_root_scope(root: Path | None) -> Iterator[None]:
    if root is None:
        yield
        return
    prev = os.environ.get("SKILLGATE_ROOT")
    os.environ["SKILLGATE_ROOT"] = str(root)
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("SKILLGATE_ROOT", None)
        else:
            os.environ["SKILLGATE_ROOT"] = prev


def _stage_case_bytes(
    cases: Sequence[CaseRecord],
    extra_files: Mapping[str, bytes],
) -> dict[str, bytes]:
    staged: dict[str, bytes] = {}
    for rec in cases:
        staged.update(rec.files)
    staged.update(extra_files)
    return staged


def write_skill_copy(dest: Path, *, source: Path, files: Mapping[str, str]) -> Path:
    dest = dest.resolve()
    source = source.resolve()
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    def skip_rel(rel: str) -> bool:
        if rel.startswith("evals/"):
            return True
        return any(rel == d or rel.startswith(d + "/") for d in EXCLUDED_DIRS)

    for path in source.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(source).as_posix()
        if skip_rel(rel):
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)

    for rel, text in files.items():
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return dest


def write_eval_pack(
    dest: Path,
    *,
    source: Path,
    files: Mapping[str, str],
    cases: Sequence[CaseRecord],
    extra_files: Mapping[str, bytes],
) -> Path:
    dest = dest.resolve()
    source = source.resolve()
    write_skill_copy(dest, source=source, files=files)

    case_pack = load_case_pack(source)
    if case_pack is None:
        raise SkillGateError("Source pack missing cases.", exit_code=2)
    subset = {c.id: c.case for c in cases}
    new_cases = [subset[c.id] for c in cases if c.id in subset]
    out_pack = case_pack.model_copy(update={"cases": new_cases})
    cases_yaml = dest / "evals" / "cases.yaml"
    cases_yaml.parent.mkdir(parents=True, exist_ok=True)
    cases_yaml.write_text(_dump_pack(out_pack), encoding="utf-8")

    for rel, blob in _stage_case_bytes(cases, extra_files).items():
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)

    eval_root = _eval_root_for_pack(dest)
    with _skillgate_root_scope(eval_root):
        if load_case_pack(dest) is None:
            raise SkillGateError(
                "Couldn't load this pack even after normalizing a sandbox copy.",
                hint="Fix evals/cases.yaml in the source pack.",
                exit_code=2,
            )
    return dest


def write_sibling_suite(
    eval_root: Path,
    *,
    sibling: Path,
    source: Path,
    files: Mapping[str, str],
    rec: CaseRecord,
) -> Path:
    from skillgate_ai.case_pack.suites import suite_from_pack
    from skillgate_ai.optimize.editable import load_editable_set

    eval_root = eval_root.resolve()
    sibling = sibling.resolve()
    source = source.resolve()
    sib_dest = write_eval_pack(
        eval_root / "skills" / sibling.name,
        source=sibling,
        files=load_editable_set(sibling).files,
        cases=[rec],
        extra_files=dict(rec.files),
    )
    write_skill_copy(eval_root / "skills" / source.name, source=source, files=files)
    with _skillgate_root_scope(eval_root):
        pack = load_case_pack(sib_dest)
        if pack is None:
            raise SkillGateError("Sibling pack missing cases.", exit_code=2)
        spec = suite_from_pack(pack, f"skills/{sibling.name}").model_copy(
            update={"skills": [f"skills/{sibling.name}", f"skills/{source.name}"]}
        )
    suite_path = eval_root / "suites" / f"{sibling.name}.yaml"
    suite_path.parent.mkdir(parents=True, exist_ok=True)
    suite_path.write_text(
        yaml.safe_dump(spec.model_dump(mode="json", exclude_none=True), sort_keys=False),
        encoding="utf-8",
    )
    return suite_path
