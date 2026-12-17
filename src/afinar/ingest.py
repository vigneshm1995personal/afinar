"""Strict agentskills / SKILL.md ingest."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from afinar.errors import IngestError

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FRONTMATTER_RE = re.compile(r"\A---[ \t]*\n(.*?\n)---[ \t]*(?:\n|$)", re.DOTALL)
# Dockerfile CMD is `check /pack`; Compose bind-mounts the skill at that path.
# The agentskills name==folder rule is a warning for source packs; generic mounts are exempt.
GENERIC_MOUNT_NAMES = frozenset({"pack"})


def folder_matches_skill(folder: str, name: str) -> bool:
    """True when SKILL.md `name:` matches the folder, or a generic Docker mount."""
    if name == folder or folder in GENERIC_MOUNT_NAMES:
        return True
    return folder_slug(Path(folder)) == name


def slugify_skill_name(name: str) -> str:
    """Normalize a display name to agentskills slug form."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower())
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug


def canonical_skill_name(value: object, skills: list[Skill]) -> str | None:
    """Map a router/folder pick onto the SKILL.md name (Docker `/pack` included)."""
    if value is None:
        return None
    name = str(value).strip()
    if name.lower() in {"", "none", "null"}:
        return None
    for skill in skills:
        if skill.name == name or skill.path.name == name or skill.display_name == name:
            return skill.name
    if name in GENERIC_MOUNT_NAMES and len(skills) == 1:
        return skills[0].name
    return name


OPTIONAL_STRING_FIELDS = ("license", "compatibility", "allowed-tools")
KNOWN_FIELDS = {
    "name",
    "description",
    "license",
    "compatibility",
    "metadata",
    "allowed-tools",
}


@dataclass
class Skill:
    path: Path
    name: str
    description: str
    body: str
    license: str | None = None
    compatibility: str | None = None
    allowed_tools: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    extra_frontmatter: dict[str, Any] = field(default_factory=dict)
    display_name: str = ""
    warning: str | None = None

    def __post_init__(self) -> None:
        if not self.display_name:
            self.display_name = self.name

    @property
    def skill_md(self) -> Path:
        return self.path / "SKILL.md"


def folder_slug(folder: Path) -> str:
    """Stable id from the folder name. Display names live in frontmatter."""
    name = folder.name.strip()
    if NAME_RE.match(name):
        return name
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "skill"


def ingest_skill(path: str | Path, *, strict: bool = True) -> Skill:
    from afinar.examples import is_bundled_example_path
    from afinar.pack_io import is_pack_file, read_pack_text
    from afinar.paths import PathTraversalError, skill_pack_root

    if not strict and is_bundled_example_path(Path(path)):
        return _ingest_lenient(Path(path))
    try:
        folder = skill_pack_root(path)
    except PathTraversalError as exc:
        raise IngestError(f"Skill folder not found: {Path(path)}") from exc
    if not strict:
        return _ingest_lenient(folder)
    from afinar.contained_fs import isdir_at
    from afinar.paths import pack_access_root

    try:
        anchor, prefix = pack_access_root(folder)
    except PathTraversalError as exc:
        raise IngestError(f"Skill folder not found: {folder}") from exc
    if not isdir_at(anchor, *prefix):
        raise IngestError(f"Skill folder not found: {folder}")
    if not is_pack_file(folder, "SKILL.md"):
        raise IngestError(
            f"Missing SKILL.md in {folder.name}/",
            hint="A skill is a folder with a SKILL.md file (agentskills spec).",
        )
    text = read_pack_text(folder, "SKILL.md")
    match = FRONTMATTER_RE.match(text)
    if not match:
        raise IngestError(
            f"{folder.name}/SKILL.md must start with YAML frontmatter delimited by ---",
            hint="First line should be --- then name/description, then --- again.",
        )
    raw_fm = match.group(1)
    body = text[match.end() :]
    try:
        parsed = yaml.safe_load(raw_fm) or {}
    except yaml.YAMLError:
        raise IngestError(f"{folder.name}/SKILL.md frontmatter is not valid YAML.") from None
    if not isinstance(parsed, dict):
        raise IngestError(f"{folder.name}/SKILL.md frontmatter must be a mapping of fields")

    name, name_warning = _require_name(parsed.get("name"), folder)
    description = _require_description(parsed.get("description"), folder)
    clean_meta, extra, compatibility = _frontmatter_extras(parsed, folder, strict=True)
    display = name
    raw_name = parsed.get("name")
    if isinstance(raw_name, str) and raw_name.strip() and raw_name.strip() != name:
        display = raw_name.strip()

    skill = Skill(
        path=folder,
        name=name,
        display_name=display,
        description=description,
        body=body,
        license=_opt_str(parsed.get("license")),
        compatibility=_opt_str(compatibility),
        allowed_tools=_opt_str(parsed.get("allowed-tools")),
        metadata=clean_meta,
        extra_frontmatter=extra,
        warning=name_warning,
    )
    _attach_tool_warnings(skill)
    _require_cases_match(folder)
    return skill


def _require_cases_match(folder: Path) -> None:
    from afinar.pack_validate import validate_skill_pack_cases

    validate_skill_pack_cases(folder)


def ingest_skills(paths: list[str | Path], *, strict: bool = True) -> list[Skill]:
    skills = [ingest_skill(p, strict=strict) for p in paths]
    names = [s.name for s in skills]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        raise IngestError(f"Duplicate skill names: {', '.join(sorted(dupes))}")
    return skills


def discover_skills(skills_root: str | Path) -> list[Skill]:
    root = Path(skills_root)
    if not root.is_dir():
        raise IngestError(f"skills/ folder not found: {root}")
    found: list[Skill] = []
    errors: list[str] = []
    for child in sorted(root.iterdir()):
        if child.is_dir() and (child / "SKILL.md").exists():
            try:
                found.append(ingest_skill(child))
            except IngestError as exc:
                errors.append(exc.message)
    if not found:
        if errors:
            raise IngestError("No valid skills in skills/", hint="\n".join(errors))
        raise IngestError(
            "No SKILL.md folders in skills/",
            hint=(
                "Bundled seeds should live at $AFINAR_ROOT/skills, or pass a pack "
                "to `afinar check`."
            ),
        )
    return found


def _ingest_lenient(folder: Path) -> Skill:
    """List and run real-world skills. Slug is the folder; keep the display name.

    Never raises. Broken SKILL.md is listed with a friendly warning.
    """
    slug = folder_slug(folder) if folder.name else "skill"
    from afinar.contained_fs import isdir_at
    from afinar.paths import PathTraversalError, pack_access_root

    try:
        anchor, prefix = pack_access_root(folder)
        missing = not isdir_at(anchor, *prefix)
    except PathTraversalError:
        missing = True
    if missing:
        return Skill(
            path=folder,
            name=slug,
            display_name=folder.name or slug,
            description="",
            body="",
            warning="This skill folder is missing.",
        )
    from afinar.pack_io import is_pack_file, read_pack_text

    if not is_pack_file(folder, "SKILL.md"):
        return Skill(
            path=folder,
            name=slug,
            display_name=folder.name,
            description="",
            body="",
            warning="This skill is missing its SKILL.md file.",
        )
    try:
        text = read_pack_text(folder, "SKILL.md")
    except (OSError, UnicodeError):
        return Skill(
            path=folder,
            name=slug,
            display_name=folder.name,
            description="",
            body="",
            warning="Couldn't read this skill’s details.",
        )
    match = FRONTMATTER_RE.match(text)
    if not match:
        return Skill(
            path=folder,
            name=slug,
            display_name=folder.name,
            description="",
            body=text,
            warning="This skill’s SKILL.md is missing its header.",
        )
    body = text[match.end() :]
    try:
        parsed = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        return Skill(
            path=folder,
            name=slug,
            display_name=folder.name,
            description="",
            body=body,
            warning="Couldn't read this skill’s details.",
        )
    if not isinstance(parsed, dict):
        return Skill(
            path=folder,
            name=slug,
            display_name=folder.name,
            description="",
            body=body,
            warning="Couldn't read this skill’s details.",
        )
    raw_name = parsed.get("name")
    display = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else folder.name
    name = slug
    if folder.name in GENERIC_MOUNT_NAMES and isinstance(raw_name, str):
        declared = raw_name.strip()
        if NAME_RE.match(declared):
            name = declared
    description = ""
    warning = None
    raw_desc = parsed.get("description")
    if isinstance(raw_desc, str) and raw_desc.strip():
        description = raw_desc.strip()
        if len(description) > 1024:
            description = description[:1024]
            warning = "This skill’s description was truncated."
    elif raw_desc is None or (isinstance(raw_desc, str) and not raw_desc.strip()):
        warning = "This skill is missing a description."
    else:
        warning = "This skill is missing a description."
    try:
        clean_meta, extra, compatibility = _frontmatter_extras(parsed, folder, strict=False)
    except (TypeError, ValueError, IngestError):
        clean_meta, extra, compatibility = {}, {}, None
        warning = warning or "Couldn't read this skill’s details."
    skill = Skill(
        path=folder,
        name=name,
        display_name=display,
        description=description,
        body=body,
        license=_opt_str(parsed.get("license")),
        compatibility=_opt_str(compatibility) if compatibility is not None else None,
        allowed_tools=_opt_str(parsed.get("allowed-tools")),
        metadata=clean_meta,
        extra_frontmatter=extra,
        warning=warning,
    )
    _attach_tool_warnings(skill)
    return skill


def _attach_tool_warnings(skill: Skill) -> None:
    from afinar.skill_tools import missing_tool_warnings

    extra = missing_tool_warnings(skill)
    if not extra:
        return
    note = " ".join(extra)
    skill.warning = f"{skill.warning} {note}".strip() if skill.warning else note


def _frontmatter_extras(
    parsed: dict[str, Any], folder: Path, *, strict: bool
) -> tuple[dict[str, Any], dict[str, Any], Any]:
    metadata = parsed.get("metadata") or {}
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, dict):
        if strict:
            raise IngestError(f"{folder.name}: metadata must be a map of string keys to values")
        metadata = {}
    clean_meta: dict[str, Any] = {}
    for key, value in metadata.items():
        if not isinstance(key, str):
            if strict:
                raise IngestError(f"{folder.name}: metadata keys must be strings")
            continue
        if value is None:
            continue
        if isinstance(value, (str, int, float, bool)):
            clean_meta[str(key)] = value if isinstance(value, str) else str(value)
        elif isinstance(value, (dict, list)):
            clean_meta[str(key)] = value
        elif strict:
            bad_type = type(value).__name__
            raise IngestError(
                f"{folder.name}: metadata value for {key!r} has unsupported type {bad_type}"
            )
    extra = {k: v for k, v in parsed.items() if k not in KNOWN_FIELDS}
    compatibility = parsed.get("compatibility")
    if compatibility is not None:  # noqa: SIM102
        if not isinstance(compatibility, str) or not (1 <= len(compatibility) <= 500):
            if strict:
                raise IngestError(f"{folder.name}: compatibility must be 1–500 characters if set")
            compatibility = None
    return clean_meta, extra, compatibility


def _require_name(value: Any, folder: Path) -> tuple[str, str | None]:
    if not isinstance(value, str) or not value.strip():
        raise IngestError(f"{folder.name}/SKILL.md is missing required frontmatter field `name`")
    raw = value.strip()
    if not (1 <= len(raw) <= 64):
        raise IngestError(f"{folder.name}: name must be 1–64 characters (got {len(raw)})")
    warning: str | None = None
    if NAME_RE.match(raw):
        name = raw
    else:
        name = slugify_skill_name(raw)
        if not name or not NAME_RE.match(name):
            raise IngestError(
                f"{folder.name}: name {raw!r} is invalid",
                hint=(
                    "Use lowercase letters, numbers, and single hyphens; "
                    "no leading/trailing/double hyphens."
                ),
            )
        warning = f"Skill name {raw!r} was normalized to {name!r}."
    if not folder_matches_skill(folder.name, name):
        fid = folder_slug(folder)
        mismatch = (
            f"Skill name {name!r} differs from the folder name {folder.name!r} "
            f"(Agent Skills spec expects them to match); using {fid!r} as the skill id."
        )
        warning = f"{warning} {mismatch}".strip() if warning else mismatch
        return fid, warning
    return name, warning


def _require_description(value: Any, folder: Path) -> str:
    if isinstance(value, str):
        description = value.strip()
    elif value is None:
        description = ""
    else:
        raise IngestError(f"{folder.name}: description must be a string")
    if not description:
        raise IngestError(
            f"{folder.name}/SKILL.md is missing required frontmatter field `description`"
        )
    if len(description) > 1024:
        raise IngestError(f"{folder.name}: description is {len(description)} characters (max 1024)")
    return description


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)
