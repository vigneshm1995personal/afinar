#!/usr/bin/env python3
"""Atomically bump Afinar's version surfaces and promote CHANGELOG.md.

Updates:
- pyproject.toml (`[project].version`)
- src/afinar/__init__.py (`__version__`)
- shim/skillgate-ai/pyproject.toml (`[project].version` + all `afinar` pins)
- shim/skillgate-ai/README.md (`afinar>=X.Y.Z,<N` pin)
- plugin/.claude-plugin/plugin.json (`version`)
- plugin/.cursor-plugin/plugin.json (`version`)
- CHANGELOG.md (promotes `## Unreleased` to `## [X.Y.Z] - YYYY-MM-DD`)
- uv.lock (via `uv lock`, unless `--skip-uv-lock` or `--dry-run`)

Idempotent: re-running with the same target version is a clean no-op once all
surfaces and CHANGELOG.md already reflect that version.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

BumpKind = Literal["patch", "minor", "major"]

SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
INIT_VERSION_RE = re.compile(r'(?m)^(__version__\s*=\s*")[^"]+(")$')
SHIM_PIN_RE = re.compile(r"afinar(\[[a-zA-Z0-9_,]+\])?>=\d+\.\d+\.\d+,<\d+")
DOC_PIP_PIN_RE = re.compile(r"(afinar==)\d+\.\d+\.\d+")
DOC_ACTION_PIN_RE = re.compile(r'(version:\s*")\d+\.\d+\.\d+(")')
DOC_TRACKS_RE = re.compile(r"(This repo tracks )\d+\.\d+\.\d+")
UNRELEASED_HEADING_RE = re.compile(r"(?m)^## Unreleased[ \t]*\n")
ANY_H2_RE = re.compile(r"(?m)^## ")

VERSION_SURFACES = (
    "pyproject.toml",
    "src/afinar/__init__.py",
    "shim/skillgate-ai/pyproject.toml",
    "shim/skillgate-ai/README.md",
    "plugin/.claude-plugin/plugin.json",
    "plugin/.cursor-plugin/plugin.json",
    "README.md",
    "docs/quickstart.md",
    "docs/judge.md",
    "CHANGELOG.md",
)


@dataclass(frozen=True)
class BumpResult:
    previous_version: str
    target_version: str
    release_date: str
    changed_files: list[str]
    dry_run: bool
    changelog_excerpt: str
    uv_lock_updated: bool


def parse_semver(version: str) -> tuple[int, int, int]:
    """Validate and parse a strict MAJOR.MINOR.PATCH version string."""
    match = SEMVER_RE.match(version.strip())
    if not match:
        raise ValueError(f"Invalid semver version: {version!r} (expected MAJOR.MINOR.PATCH)")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def next_version(current: str, bump: BumpKind) -> str:
    """Compute the next semver version from `current`."""
    major, minor, patch = parse_semver(current)
    if bump == "patch":
        return f"{major}.{minor}.{patch + 1}"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    if bump == "major":
        return f"{major + 1}.0.0"
    raise ValueError(f"Unknown bump kind: {bump!r}")


def shim_pin(version: str) -> str:
    """Return the shim dependency constraint for `version` (e.g. `>=0.10.1,<1`)."""
    major, _, _ = parse_semver(version)
    return f">={version},<{major + 1}"


def read_current_version(repo_root: Path) -> str:
    """Read the canonical version from root `pyproject.toml`."""
    data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    version = data["project"]["version"]
    if not isinstance(version, str):
        raise ValueError("pyproject.toml [project].version is not a string")
    parse_semver(version)
    return version


def _replace_project_version(toml_text: str, target_version: str, label: str) -> str:
    """Replace `version = "..."` inside the `[project]` table of a pyproject.toml."""
    lines = toml_text.splitlines(keepends=True)
    in_project = False
    replaced = False
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_project = stripped == "[project]"
        elif in_project and not replaced:
            ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            m = re.match(r'^(\s*version\s*=\s*")[^"]+(".*)$', line.rstrip("\r\n"))
            if m:
                line = f"{m.group(1)}{target_version}{m.group(2)}{ending}"
                replaced = True
        out.append(line)
    if not replaced:
        raise ValueError(f"Could not find [project].version in {label}")
    return "".join(out)


def update_root_pyproject(text: str, target_version: str) -> str:
    return _replace_project_version(text, target_version, "pyproject.toml")


def update_init_py(text: str, target_version: str) -> str:
    updated, count = INIT_VERSION_RE.subn(rf"\g<1>{target_version}\g<2>", text)
    if count != 1:
        raise ValueError(
            f"Expected 1 __version__ assignment in src/afinar/__init__.py, got {count}"
        )
    return updated


def update_shim_pyproject(text: str, target_version: str) -> str:
    shim_data = tomllib.loads(text)
    extras = shim_data.get("project", {}).get("optional-dependencies", {})
    expected_pins = 1 + (len(extras) if isinstance(extras, dict) else 0)
    updated = _replace_project_version(text, target_version, "shim/skillgate-ai/pyproject.toml")
    pin = shim_pin(target_version)
    updated, count = SHIM_PIN_RE.subn(lambda m: f"afinar{m.group(1) or ''}{pin}", updated)
    if count != expected_pins:
        raise ValueError(
            f"Expected {expected_pins} afinar version pins in "
            f"shim/skillgate-ai/pyproject.toml, got {count}"
        )
    return updated


def update_shim_readme(text: str, target_version: str) -> str:
    pin = shim_pin(target_version)
    updated, count = SHIM_PIN_RE.subn(lambda m: f"afinar{m.group(1) or ''}{pin}", text)
    if count < 1:
        raise ValueError("Could not find afinar version pin in shim/skillgate-ai/README.md")
    return updated


def update_plugin_json(text: str, target_version: str) -> str:
    data = json.loads(text)
    if not isinstance(data, dict) or "version" not in data:
        raise ValueError("Plugin manifest JSON is missing top-level 'version' key")
    if data["version"] == target_version:
        return text
    data["version"] = target_version
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def update_doc_pins(text: str, target_version: str) -> str:
    """Update anchored `afinar==X.Y.Z`, `version: "X.Y.Z"`, and `This repo tracks X.Y.Z` pins."""
    updated = DOC_PIP_PIN_RE.sub(rf"\g<1>{target_version}", text)
    updated = DOC_ACTION_PIN_RE.sub(rf"\g<1>{target_version}\g<2>", updated)
    updated = DOC_TRACKS_RE.sub(rf"\g<1>{target_version}", updated)
    return updated


def _find_section_bounds(
    changelog_text: str, heading_pattern: re.Pattern[str]
) -> tuple[int, int, int] | None:
    """Return `(heading_start, body_start, section_end)` for a level-2 section."""
    match = heading_pattern.search(changelog_text)
    if not match:
        return None
    heading_start = match.start()
    body_start = match.end()
    next_h2 = ANY_H2_RE.search(changelog_text, body_start)
    section_end = next_h2.start() if next_h2 else len(changelog_text)
    return heading_start, body_start, section_end


def extract_unreleased_notes(changelog_text: str) -> str:
    """Return the trimmed body of `## Unreleased`, or empty string if empty."""
    bounds = _find_section_bounds(changelog_text, UNRELEASED_HEADING_RE)
    if bounds is None:
        raise ValueError("CHANGELOG.md is missing a '## Unreleased' heading")
    _, body_start, section_end = bounds
    return changelog_text[body_start:section_end].strip()


def extract_version_notes(changelog_text: str, version: str) -> str:
    """Return the trimmed body of `## [version]` (or `## version`), or empty string."""
    pattern = re.compile(rf"(?m)^## \[?{re.escape(version)}\]?(?:[ \t]+-[ \t]+[^\n]+)?[ \t]*\n")
    bounds = _find_section_bounds(changelog_text, pattern)
    if bounds is None:
        return ""
    _, body_start, section_end = bounds
    return changelog_text[body_start:section_end].strip()


def promote_changelog(
    changelog_text: str,
    target_version: str,
    release_date: str,
    *,
    allow_empty: bool = False,
    previous_version: str | None = None,
) -> tuple[str, str]:
    """Promote `## Unreleased` entries into `## [target_version] - release_date`.

    Returns `(updated_changelog_text, release_notes_excerpt)`.
    Idempotent if `## [target_version]` already exists as the latest release
    and `## Unreleased` is empty. Refuses to rewrite older historical sections.
    """
    unreleased_bounds = _find_section_bounds(changelog_text, UNRELEASED_HEADING_RE)
    if unreleased_bounds is None:
        raise ValueError("CHANGELOG.md is missing a '## Unreleased' heading")
    u_start, u_body_start, u_end = unreleased_bounds
    unreleased_body = changelog_text[u_body_start:u_end].strip()

    existing_pattern = re.compile(
        rf"(?m)^## \[?{re.escape(target_version)}\]?(?:[ \t]+-[ \t]+[^\n]+)?[ \t]*\n"
    )
    existing_bounds = _find_section_bounds(changelog_text, existing_pattern)

    if existing_bounds is not None:
        e_start, e_body_start, e_end = existing_bounds
        if not unreleased_body:
            if previous_version is not None and target_version != previous_version:
                raise ValueError(
                    f"CHANGELOG.md already contains historical section for {target_version}"
                )
            return changelog_text, changelog_text[e_body_start:e_end].strip()
        # Only allow merging into an existing section if it is the immediately
        # following H2 after ## Unreleased AND matches previous_version.
        is_latest_section = changelog_text[u_end:e_start].strip() == ""
        if not is_latest_section or (
            previous_version is not None and target_version != previous_version
        ):
            raise ValueError(
                "Refusing to merge ## Unreleased into historical CHANGELOG section "
                f"{target_version}"
            )
        existing_body = changelog_text[e_body_start:e_end].strip()
        merged_body = (
            f"{unreleased_body}\n{existing_body}".strip() if existing_body else unreleased_body
        )
        before_u = changelog_text[:u_start]
        between = changelog_text[u_end:e_body_start]
        after_e = changelog_text[e_end:].lstrip("\n")
        parts = [f"{before_u}## Unreleased\n\n{between}\n{merged_body}\n"]
        if after_e:
            parts.append(f"\n{after_e}")
        updated = "".join(parts).rstrip("\n") + "\n"
        return updated, merged_body

    if not unreleased_body and not allow_empty:
        raise ValueError(
            "CHANGELOG.md '## Unreleased' section is empty; "
            "add release notes or pass --allow-empty-changelog"
        )

    before_u = changelog_text[:u_start]
    after_u = changelog_text[u_end:].lstrip("\n")
    new_section = f"## [{target_version}] - {release_date}\n"
    if unreleased_body:
        new_section += f"\n{unreleased_body}\n"

    parts = [f"{before_u}## Unreleased\n\n{new_section}"]
    if after_u:
        parts.append(f"\n{after_u}")
    updated = "".join(parts).rstrip("\n") + "\n"
    return updated, unreleased_body


def _uv_lock_afinar_version(uv_lock_path: Path) -> str | None:
    if not uv_lock_path.is_file():
        return None
    data = tomllib.loads(uv_lock_path.read_text(encoding="utf-8"))
    for pkg in data.get("package", []):
        if pkg.get("name") == "afinar":
            ver = pkg.get("version")
            return ver if isinstance(ver, str) else None
    return None


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    orig_mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if orig_mode is not None:
            os.chmod(tmp_path, orig_mode)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def bump_release(
    repo_root: Path,
    *,
    target_version: str | None = None,
    bump: BumpKind | None = None,
    base_version: str | None = None,
    release_date: str | None = None,
    dry_run: bool = False,
    skip_uv_lock: bool = False,
    allow_empty_changelog: bool = False,
) -> BumpResult:
    """Atomically bump all version surfaces and promote CHANGELOG.md."""
    if (target_version is None) == (bump is None):
        raise ValueError("Specify exactly one of target_version or bump")

    previous_version = read_current_version(repo_root)
    resolved_target = (
        target_version.strip()
        if target_version is not None
        else next_version(base_version or previous_version, bump)  # type: ignore[arg-type]
    )
    if parse_semver(resolved_target) < parse_semver(previous_version):
        raise ValueError(
            f"Refusing to downgrade version from {previous_version} to {resolved_target}"
        )

    resolved_date = release_date or datetime.now(UTC).date().isoformat()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", resolved_date):
        raise ValueError(f"Invalid release_date: {resolved_date!r} (expected YYYY-MM-DD)")

    transforms: list[tuple[str, str, str]] = []
    changelog_excerpt = ""

    file_updaters = (
        ("pyproject.toml", update_root_pyproject),
        ("src/afinar/__init__.py", update_init_py),
        ("shim/skillgate-ai/pyproject.toml", update_shim_pyproject),
        ("shim/skillgate-ai/README.md", update_shim_readme),
        ("plugin/.claude-plugin/plugin.json", update_plugin_json),
        ("plugin/.cursor-plugin/plugin.json", update_plugin_json),
        ("README.md", update_doc_pins),
        ("docs/quickstart.md", update_doc_pins),
        ("docs/judge.md", update_doc_pins),
    )

    # Compute every change in memory before touching disk.
    for rel, updater in file_updaters:
        path = repo_root / rel
        if rel in ("README.md", "docs/quickstart.md", "docs/judge.md") and not path.is_file():
            continue
        original = path.read_text(encoding="utf-8")
        updated = updater(original, resolved_target)
        if updated != original:
            transforms.append((rel, original, updated))

    changelog_path = repo_root / "CHANGELOG.md"
    changelog_orig = changelog_path.read_text(encoding="utf-8")
    changelog_new, changelog_excerpt = promote_changelog(
        changelog_orig,
        resolved_target,
        resolved_date,
        allow_empty=allow_empty_changelog,
        previous_version=previous_version,
    )
    if changelog_new != changelog_orig:
        transforms.append(("CHANGELOG.md", changelog_orig, changelog_new))

    uv_lock_path = repo_root / "uv.lock"
    needs_uv_lock = (
        not skip_uv_lock
        and uv_lock_path.is_file()
        and (_uv_lock_afinar_version(uv_lock_path) != resolved_target)
    )

    changed_files = [rel for rel, _, _ in transforms]
    if needs_uv_lock:
        changed_files.append("uv.lock")

    if dry_run:
        return BumpResult(
            previous_version=previous_version,
            target_version=resolved_target,
            release_date=resolved_date,
            changed_files=changed_files,
            dry_run=True,
            changelog_excerpt=changelog_excerpt,
            uv_lock_updated=needs_uv_lock,
        )

    # Snapshot original bytes for rollback on any failure.
    backups: dict[Path, bytes] = {}
    for rel, orig_text, _ in transforms:
        backups[repo_root / rel] = orig_text.encode("utf-8")
    if needs_uv_lock:
        backups[uv_lock_path] = uv_lock_path.read_bytes()

    uv_lock_updated = False
    try:
        for rel, _, new_text in transforms:
            _atomic_write_bytes(repo_root / rel, new_text.encode("utf-8"))

        if needs_uv_lock:
            uv_bin = shutil.which("uv")
            if uv_bin is None:
                raise RuntimeError(
                    "uv executable not found in PATH; install uv or pass --skip-uv-lock"
                )
            # S603: fixed argv invoking resolved uv binary to regenerate uv.lock.
            proc = subprocess.run(  # noqa: S603
                [uv_bin, "lock"],
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"uv lock failed (exit {proc.returncode}): {proc.stderr.strip()}"
                )
            locked_version = _uv_lock_afinar_version(uv_lock_path)
            if locked_version != resolved_target:
                raise RuntimeError(
                    f"uv.lock afinar version is {locked_version!r} after uv lock, "
                    f"expected {resolved_target!r}"
                )
            uv_lock_updated = True
    except BaseException:
        for path, original_bytes in backups.items():
            with contextlib.suppress(OSError):
                _atomic_write_bytes(path, original_bytes)
        raise

    return BumpResult(
        previous_version=previous_version,
        target_version=resolved_target,
        release_date=resolved_date,
        changed_files=changed_files,
        dry_run=False,
        changelog_excerpt=changelog_excerpt,
        uv_lock_updated=uv_lock_updated,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Atomically bump Afinar's version surfaces and promote CHANGELOG.md."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--version", help="Explicit target semver version (e.g. 0.10.1)")
    group.add_argument("--bump", choices=("patch", "minor", "major"), help="Semver bump kind")
    parser.add_argument(
        "--base-version",
        help="Base version for --bump (defaults to pyproject.toml [project].version)",
    )
    parser.add_argument("--date", help="Release date YYYY-MM-DD (defaults to today UTC)")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root directory",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute changes without modifying any files or running uv lock",
    )
    parser.add_argument(
        "--skip-uv-lock",
        action="store_true",
        help="Skip regenerating uv.lock",
    )
    parser.add_argument(
        "--allow-empty-changelog",
        action="store_true",
        help="Allow promoting an empty ## Unreleased section",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON result")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        result = bump_release(
            args.repo_root.resolve(),
            target_version=args.version,
            bump=args.bump,
            base_version=args.base_version,
            release_date=args.date,
            dry_run=args.dry_run,
            skip_uv_lock=args.skip_uv_lock,
            allow_empty_changelog=args.allow_empty_changelog,
        )
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(asdict(result), indent=2))
    else:
        mode = "[dry-run] " if result.dry_run else ""
        if not result.changed_files:
            print(f"{mode}No changes needed (already at {result.target_version}).")
        else:
            print(
                f"{mode}Bumped {result.previous_version} -> "
                f"{result.target_version} ({result.release_date}):"
            )
            for rel in result.changed_files:
                print(f"  - {rel}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
