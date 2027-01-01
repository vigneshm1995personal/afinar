"""github_release.py: notes come from CHANGELOG, and only the newest v0 tag is Latest."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import github_release  # noqa: E402

CHANGELOG = """# Changelog

## Unreleased

- not yet

## [0.11.1] - 2027-01-01

- newest fix

## [0.11.0] - 2027-01-01

- older feature
"""


def _release(tag: str, *, draft: bool = False, prerelease: bool = False) -> dict[str, object]:
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease}


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    calls: list[tuple[list[str], str | None]] = []
    releases: list[dict[str, object]] = []

    def fake(args: list[str], stdin: str | None = None) -> str:
        calls.append((args, stdin))
        if args[0] != "api":
            return ""
        assert args[1:3] == ["--paginate", "--slurp"], "without both, later pages are lost"
        return json.dumps([releases[:1], releases[1:]])

    monkeypatch.setattr(github_release, "_gh", fake)

    def run(tag: str, *existing: dict[str, object]) -> list[tuple[list[str], str | None]]:
        releases[:] = existing
        calls.clear()
        assert github_release.main(["--tag", tag, "--repo", "o/r", "--root", str(tmp_path)]) == 0
        return [call for call in calls if call[0][0] != "api"]

    return run


def _latest(tag: str) -> tuple[list[str], None]:
    return ["release", "edit", tag, "--repo", "o/r", "--latest"], None


def test_new_release_gets_its_own_notes_and_becomes_latest(gh) -> None:
    # v1.0.0 is the GitHub Action, not a newer package.
    (args, notes), latest = gh("v0.11.1", _release("v1.0.0"), _release("v0.9.1"))
    assert args[:3] == ["release", "create", "v0.11.1"]
    assert {"--verify-tag", "--latest=false"} <= set(args)
    assert args[args.index("--title") + 1] == "afinar 0.11.1"
    assert notes == "- newest fix\n"
    assert latest == _latest("v0.11.1")


def test_older_tag_points_latest_at_the_newest_release(gh) -> None:
    """Also repairs a Latest that two close releases, or a person, left on the wrong one."""
    (args, notes), latest = gh("v0.11.0", _release("v0.9.1"), _release("v0.11.1"))
    assert args[:3] == ["release", "create", "v0.11.0"]
    assert notes == "- older feature\n"
    assert latest == _latest("v0.11.1")


def test_existing_release_keeps_its_notes(gh) -> None:
    others = (_release("v0.9.1"), _release("v0.11.1"), _release("v0.11.0"))
    assert gh("v0.11.0", *others) == [_latest("v0.11.1")]


@pytest.mark.parametrize("state", ["draft", "prerelease"])
def test_unpublished_releases_are_never_latest(gh, state: str) -> None:
    newer = _release("v0.11.1", **{state: True})
    assert gh("v0.11.0", newer)[-1] == _latest("v0.11.0")
    with pytest.raises(SystemExit, match="v0.11.1 is a draft or pre-release"):
        gh("v0.11.1", newer)


@pytest.mark.parametrize("tag", ["v1.0.0", "v1", "0.11.1", "v0.11", "v0.11.1-rc1", "v0.01.1"])
def test_only_package_tags_are_accepted(gh, tag: str) -> None:
    with pytest.raises(SystemExit, match="v0"):
        gh(tag)


def test_missing_changelog_section_fails(gh) -> None:
    with pytest.raises(SystemExit, match=r"0\.12\.0"):
        gh("v0.12.0")


def test_gh_failure_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    failed = subprocess.CompletedProcess(["gh"], 1, "", "HTTP 403: nope")
    monkeypatch.setattr(github_release.subprocess, "run", lambda *_a, **_k: failed)
    with pytest.raises(SystemExit, match="403"):
        github_release._gh(["api", "x"])


@pytest.mark.parametrize("version", ["0.11.1", "0.11.0", "0.9.0"])
def test_real_changelog_has_notes_for_published_versions(version: str) -> None:
    assert github_release.release_notes(ROOT, version).startswith("- ")
