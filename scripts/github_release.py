#!/usr/bin/env python3
"""Create the GitHub Release for a published `v0.x.y` tag, with its CHANGELOG section as notes.

Latest is always set explicitly. GitHub's automatic choice goes by date and version, so it can
pick v1.0.0, which is the GitHub Action and not the package, or an old tag that was re-run.
A release that already exists keeps its notes.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

# Import sibling bump_release helpers without requiring package install.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bump_release  # noqa: E402

PACKAGE_TAG_RE = re.compile(r"v(0\.\d+\.\d+)")


def _gh(args: list[str], stdin: str | None = None) -> str:
    proc = subprocess.run(  # noqa: S603 - fixed gh subcommands; the tag is validated first
        ["gh", *args],  # noqa: S607 - gh resolved from PATH by design
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"gh {args[0]} {args[1]} failed: {proc.stderr.strip()}")
    return proc.stdout


def package_version(tag: str) -> tuple[int, int, int] | None:
    match = PACKAGE_TAG_RE.fullmatch(tag)
    return bump_release.parse_semver(match.group(1)) if match else None


def release_notes(root: Path, version: str) -> str:
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    notes = bump_release.extract_version_notes(changelog, version)
    if not notes:
        raise SystemExit(f"CHANGELOG.md has no notes for {version}")
    return notes + "\n"


def publish(tag: str, *, repo: str, root: Path) -> str:
    version = package_version(tag)
    if version is None:
        raise SystemExit(f"{tag!r} is not a v0.x.y package tag")
    pages = json.loads(_gh(["api", "--paginate", "--slurp", f"repos/{repo}/releases?per_page=100"]))
    releases = [release for page in pages for release in page]
    published = [
        package_version(r["tag_name"]) for r in releases if not (r["draft"] or r["prerelease"])
    ]
    newest = all(version >= other for other in published if other is not None)
    if any(r["tag_name"] == tag for r in releases):
        if newest:
            _gh(["release", "edit", tag, "--repo", repo, "--latest"])
        return f"{tag} already exists; latest={newest}"
    title = f"afinar {tag[1:]}"
    flags = ["--repo", repo, "--title", title, "--notes-file", "-", "--verify-tag"]
    _gh(
        ["release", "create", tag, *flags, f"--latest={str(newest).lower()}"],
        release_notes(root, tag[1:]),
    )
    return f"{tag} created; latest={newest}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="published package tag, e.g. v0.11.1")
    parser.add_argument("--repo", required=True, help="GitHub owner/repo")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    print(publish(args.tag, repo=args.repo, root=args.root))
    return 0


if __name__ == "__main__":
    sys.exit(main())
