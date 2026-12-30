"""Read and write eval packs on disk."""

from __future__ import annotations

from pathlib import Path

from afinar.pack.pathsafe import _path_under_skill


def _inside_other_skill(
    path: Path,
    skill_root: Path,
    *,
    allowed_roots: tuple[Path, ...] = (),
) -> bool:
    resolved = path.resolve()
    roots = [skill_root.resolve(), *(item.resolve() for item in allowed_roots)]
    for allowed in roots:
        try:
            resolved.relative_to(allowed)
            return False
        except ValueError:
            pass
    root_set = set(roots)
    for parent in resolved.parents:
        if parent in root_set:
            return False
        if (parent / "SKILL.md").is_file():
            return True
    return False


def _accept_input_file(
    candidate: Path | None,
    skill_root: Path | None,
    *,
    pack_root: Path | None = None,
) -> Path | None:
    if candidate is None or not candidate.is_file():
        return None
    allowed = (pack_root,) if pack_root is not None else ()
    if skill_root is not None and _inside_other_skill(candidate, skill_root, allowed_roots=allowed):
        return None
    return candidate


def resolve_input_file(
    rel: str,
    *,
    skill_root: Path | None = None,
    root: Path | None = None,
    suite_dir: Path | None = None,
    pack_root: Path | None = None,
) -> Path | None:
    """Eval-pack first (delta/override), then skill-root, then project/suite."""
    raw = (rel or "").strip()
    if not raw:
        return None
    path = Path(raw)
    if path.is_absolute() and path.is_file():
        accepted = _accept_input_file(path, skill_root, pack_root=pack_root)
        if accepted is not None:
            return accepted
    if pack_root is not None:
        candidate = _path_under_skill(pack_root, raw)
        accepted = _accept_input_file(candidate, skill_root, pack_root=pack_root)
        if accepted is not None:
            return accepted
    if skill_root is not None:
        candidate = _path_under_skill(skill_root, raw)
        accepted = _accept_input_file(candidate, skill_root, pack_root=pack_root)
        if accepted is not None:
            return accepted
    if root is None:
        return None
    suite = suite_dir or root / "evals"
    for base in (root, suite, suite.parent):
        candidate = (base / path).resolve()
        accepted = _accept_input_file(candidate, skill_root, pack_root=pack_root)
        if accepted is not None:
            return accepted
    return _accept_input_file((root / path).resolve(), skill_root, pack_root=pack_root)


def file_copy_from_rel(rel: str) -> dict[str, str]:
    cleaned = rel.replace("\\", "/").lstrip("/")
    return {"src": cleaned, "dest": Path(cleaned).name}
