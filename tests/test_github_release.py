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
        # `gh api --paginate --slurp` returns a list of pages.
        return json.dumps([releases[:1], releases[1:]]) if args[0] == "api" else ""

    monkeypatch.setattr(github_release, "_gh", fake)

    def run(tag: str, *existing: dict[str, object]) -> list[tuple[list[str], str | None]]:
        releases[:] = existing
        calls.clear()
        assert github_release.main(["--tag", tag, "--repo", "o/r", "--root", str(tmp_path)]) == 0
        return [call for call in calls if call[0][0] != "api"]

    return run


def test_newest_tag_is_created_as_latest_with_its_own_notes(gh) -> None:
    # v1.0.0 is the GitHub Action, not a newer package.
    ((args, notes),) = gh("v0.11.1", _release("v1.0.0"), _release("v0.9.1"))
    assert args[:3] == ["release", "create", "v0.11.1"]
    assert {"--verify-tag", "--latest=true"} <= set(args)
    assert args[args.index("--title") + 1] == "afinar 0.11.1"
    assert notes == "- newest fix\n"


def test_rerun_of_an_older_tag_never_takes_latest(gh) -> None:
    ((args, notes),) = gh("v0.11.0", _release("v0.11.1"))
    assert "--latest=false" in args
    assert notes == "- older feature\n"
    assert gh("v0.11.0", _release("v0.11.1"), _release("v0.11.0")) == []


def test_versions_compare_as_numbers_and_drafts_do_not_count(gh) -> None:
    assert "--latest=true" in gh("v0.11.1", _release("v0.9.1"))[0][0]
    assert "--latest=true" in gh("v0.11.0", _release("v0.11.1", draft=True))[0][0]
    assert "--latest=true" in gh("v0.11.0", _release("v0.11.1", prerelease=True))[0][0]


def test_rerun_keeps_existing_notes_and_restores_latest(gh) -> None:
    calls = gh("v0.11.1", _release("v0.9.1"), _release("v0.11.1"))
    assert calls == [(["release", "edit", "v0.11.1", "--repo", "o/r", "--latest"], None)]


@pytest.mark.parametrize("tag", ["v1.0.0", "v1", "0.11.1", "v0.11", "v0.11.1-rc1"])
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
