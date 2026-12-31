#!/usr/bin/env python3
"""Determine whether to open/update the rolling `release/next` PR and what version to target.

Rules (Phase 1 autonomous release design):
1. `CHANGELOG.md` `## Unreleased` must be non-empty.
2. `main` must be ahead of the latest published PyPI `afinar` version (either commits
   exist after `v<pypi_version>`, or `pyproject.toml` is ahead of PyPI).
3. Bump level on `0.x`:
   - Explicit override on open `release/next` PR: `release:minor` -> minor,
     `release:patch` -> patch.
   - Otherwise: `minor` if any commit since `v<base_version>` has a Conventional Commits
     `feat:` / `feat(scope):` / `feat!:` subject OR any merged PR since that tag carries
     the `release:minor` label.
   - Default: `patch`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

# Import sibling bump_release helpers without requiring package install.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bump_release  # noqa: E402

BumpDecision = Literal["patch", "minor"]

FEAT_COMMIT_RE = re.compile(r"^feat(?:\([^)]+\))?!?:")
PR_NUMBER_RE = re.compile(r"\(#(\d+)\)\s*$")
PYPI_AFINAR_URL = "https://pypi.org/pypi/afinar/json"


@dataclass(frozen=True)
class ReleasePlan:
    should_release: bool
    reason: str
    pypi_version: str | None
    current_version: str
    base_version: str
    bump: BumpDecision
    next_version: str | None
    commit_count: int
    unreleased_notes: str
    pr_title: str
    pr_body: str


def fetch_pypi_version(package: str = "afinar", timeout: float = 15.0) -> str | None:
    """Fetch the latest published version of `package` from PyPI JSON API."""
    url = f"https://pypi.org/pypi/{package}/json"
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "afinar-release-plan"},
    )
    try:
        # S310: fixed HTTPS PyPI JSON API URL.
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    version = payload.get("info", {}).get("version")
    return version if isinstance(version, str) else None


def _run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    git_bin = shutil.which("git")
    if git_bin is None:
        raise RuntimeError("git executable not found in PATH")
    # S603: fixed argv invoking resolved git binary inside repo_root.
    return subprocess.run(  # noqa: S603
        [git_bin, *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )


def git_tag_exists(repo_root: Path, tag: str) -> bool:
    proc = _run_git(repo_root, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}")
    return proc.returncode == 0


def git_commits_since_tag(repo_root: Path, tag: str) -> list[str]:
    """Return commit subjects in `tag..HEAD` (newest first)."""
    if not git_tag_exists(repo_root, tag):
        return []
    proc = _run_git(repo_root, "log", "--format=%s", f"{tag}..HEAD")
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def fetch_pr_labels_github(
    repo: str, pr_number: int, token: str, timeout: float = 15.0
) -> list[str]:
    """Fetch label names for a GitHub PR via REST API."""
    url = f"https://api.github.com/repos/{repo}/issues/{pr_number}/labels"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "afinar-release-plan",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        # S310: fixed HTTPS GitHub REST API URL.
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            items = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError):
        return []
    return [
        item["name"]
        for item in items
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    ]


def decide_bump(
    commits: list[str],
    *,
    release_pr_labels: list[str] | None = None,
    merged_pr_labels: list[str] | None = None,
    override_bump: Literal["auto", "patch", "minor"] = "auto",
) -> tuple[BumpDecision, str]:
    """Decide `patch` vs `minor` and return `(bump, rationale)`."""
    if override_bump in ("patch", "minor"):
        return override_bump, f"manual workflow override (`{override_bump}`)"

    pr_labels = set(release_pr_labels or [])
    if "release:minor" in pr_labels:
        return "minor", "`release:minor` label on the `release/next` PR"
    if "release:patch" in pr_labels:
        return "patch", "`release:patch` label on the `release/next` PR"

    if "release:minor" in set(merged_pr_labels or []):
        return "minor", "`release:minor` label on a merged PR since the last release"

    for subject in commits:
        if FEAT_COMMIT_RE.match(subject):
            return "minor", f"`feat:` commit since last release (`{subject}`)"

    return "patch", "default patch bump on 0.x (add `release:minor` label to promote to minor)"


def render_pr_body(
    *,
    target_version: str,
    base_version: str,
    pypi_version: str | None,
    bump: BumpDecision,
    rationale: str,
    unreleased_notes: str,
) -> str:
    pypi_display = pypi_version or "none"
    return (
        f"## Release `afinar` `{target_version}`\n\n"
        f"- **Previous PyPI version:** `{pypi_display}`\n"
        f"- **Base version:** `{base_version}`\n"
        f"- **Bump:** `{bump}` ({rationale})\n"
        "- **Override bump:** add label `release:minor` or `release:patch` "
        "on this PR and re-run `release-pr`.\n\n"
        f"### Changelog (`## [{target_version}]`)\n\n"
        f"{unreleased_notes}\n\n"
        "### Phase 1 Manual Release Checklist\n\n"
        "- [ ] Trigger CI on this PR head (pushes via `GITHUB_TOKEN` do not auto-trigger "
        "`gate.yml`; close/reopen this PR or push an empty commit) and confirm "
        "`gate.yml`, `web-build`, and `docker` are green\n"
        "- [ ] Mac mini 3-harness live smoke (`cursor-agent`, `claude`, `codex`) "
        "passed on this tree (`docs/releasing.md`)\n"
        f"- [ ] Squash-merge this PR to `main`, then manually tag `v{target_version}` "
        "and push the tag to trigger `release.yml`\n\n"
        "> Maintained automatically by `.github/workflows/release-pr.yml` "
        "(Phase 1: never tags or publishes; force-pushes from `main` overwrite manual commits).\n"
    )


def build_release_plan(
    repo_root: Path,
    *,
    pypi_version: str | None,
    commits: list[str] | None = None,
    release_pr_labels: list[str] | None = None,
    merged_pr_labels: list[str] | None = None,
    override_bump: Literal["auto", "patch", "minor"] = "auto",
) -> ReleasePlan:
    """Compute the full release plan from repo state, PyPI version, and git/PR signals."""
    current_version = bump_release.read_current_version(repo_root)
    changelog_text = (repo_root / "CHANGELOG.md").read_text(encoding="utf-8")
    unreleased_notes = bump_release.extract_unreleased_notes(changelog_text)

    if not unreleased_notes:
        return ReleasePlan(
            should_release=False,
            reason="CHANGELOG.md ## Unreleased is empty",
            pypi_version=pypi_version,
            current_version=current_version,
            base_version=current_version,
            bump="patch",
            next_version=None,
            commit_count=0,
            unreleased_notes="",
            pr_title="",
            pr_body="",
        )

    current_tuple = bump_release.parse_semver(current_version)
    pypi_tuple = bump_release.parse_semver(pypi_version) if pypi_version else None

    if pypi_tuple is not None and current_tuple > pypi_tuple:
        # A previous release PR was merged to main but not yet tagged/published to PyPI.
        # Do not skip that version; wait for the owner to tag and publish it first.
        return ReleasePlan(
            should_release=False,
            reason=(
                f"main is already at {current_version} (ahead of PyPI {pypi_version}); "
                f"tag and publish v{current_version} before preparing the next release"
            ),
            pypi_version=pypi_version,
            current_version=current_version,
            base_version=current_version,
            bump="patch",
            next_version=None,
            commit_count=0,
            unreleased_notes=unreleased_notes,
            pr_title="",
            pr_body="",
        )

    base_version = pypi_version or current_version
    tag_for_log = f"v{base_version}"

    resolved_commits = (
        commits if commits is not None else git_commits_since_tag(repo_root, tag_for_log)
    )

    ahead_of_pypi = (
        pypi_tuple is None
        or current_tuple > pypi_tuple
        or len(resolved_commits) > 0
        or not git_tag_exists(repo_root, tag_for_log)
    )
    if not ahead_of_pypi:
        return ReleasePlan(
            should_release=False,
            reason=f"main has no commits ahead of PyPI {pypi_version} (tag {tag_for_log})",
            pypi_version=pypi_version,
            current_version=current_version,
            base_version=base_version,
            bump="patch",
            next_version=None,
            commit_count=0,
            unreleased_notes=unreleased_notes,
            pr_title="",
            pr_body="",
        )

    bump, rationale = decide_bump(
        resolved_commits,
        release_pr_labels=release_pr_labels,
        merged_pr_labels=merged_pr_labels,
        override_bump=override_bump,
    )
    target = bump_release.next_version(base_version, bump)
    title = f"chore(release): prepare afinar {target}"
    body = render_pr_body(
        target_version=target,
        base_version=base_version,
        pypi_version=pypi_version,
        bump=bump,
        rationale=rationale,
        unreleased_notes=unreleased_notes,
    )
    return ReleasePlan(
        should_release=True,
        reason=rationale,
        pypi_version=pypi_version,
        current_version=current_version,
        base_version=base_version,
        bump=bump,
        next_version=target,
        commit_count=len(resolved_commits),
        unreleased_notes=unreleased_notes,
        pr_title=title,
        pr_body=body,
    )


def _collect_merged_pr_labels(repo: str, commits: list[str], token: str) -> list[str]:
    labels: list[str] = []
    seen_prs: set[int] = set()
    for subject in commits:
        match = PR_NUMBER_RE.search(subject)
        if not match:
            continue
        pr_num = int(match.group(1))
        if pr_num in seen_prs:
            continue
        seen_prs.add(pr_num)
        labels.extend(fetch_pr_labels_github(repo, pr_num, token))
    return labels


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Compute rolling release/next PR plan.")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root directory",
    )
    parser.add_argument(
        "--pypi-version",
        help="Override PyPI version (skips live PyPI HTTP fetch when provided)",
    )
    parser.add_argument(
        "--release-pr-labels",
        default="",
        help="Comma-separated labels currently on the open release/next PR",
    )
    parser.add_argument(
        "--override-bump",
        choices=("auto", "patch", "minor"),
        default="auto",
        help="Manual override for bump level",
    )
    parser.add_argument(
        "--github-repo",
        default=os.environ.get("GITHUB_REPOSITORY", ""),
        help="owner/repo for querying merged PR labels via GitHub API",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()

    pypi_ver = args.pypi_version if args.pypi_version is not None else fetch_pypi_version("afinar")
    pr_labels = [lbl.strip() for lbl in args.release_pr_labels.split(",") if lbl.strip()]

    current_version = bump_release.read_current_version(repo_root)
    base_tag = f"v{pypi_ver or current_version}"
    commits = git_commits_since_tag(repo_root, base_tag)

    merged_labels: list[str] = []
    token = os.environ.get("GITHUB_TOKEN", "")
    if token and args.github_repo and commits:
        merged_labels = _collect_merged_pr_labels(args.github_repo, commits, token)

    plan = build_release_plan(
        repo_root,
        pypi_version=pypi_ver,
        commits=commits,
        release_pr_labels=pr_labels,
        merged_pr_labels=merged_labels,
        override_bump=args.override_bump,
    )

    if args.json:
        print(json.dumps(asdict(plan), indent=2))
    else:
        if plan.should_release:
            print(f"Release needed: {plan.next_version} ({plan.bump}: {plan.reason})")
        else:
            print(f"No release needed: {plan.reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
