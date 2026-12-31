"""Unit tests for Phase 1 autonomous release tooling (bump_release, release_plan, consistency)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import bump_release  # noqa: E402
import check_version_consistency  # noqa: E402
import release_plan  # noqa: E402


def _make_fake_repo(
    tmp_path: Path,
    *,
    version: str = "0.10.0",
    unreleased: str = "- Fix something important.\n",
    include_uv_lock: bool = True,
) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    major = int(version.split(".", 1)[0])
    pin = f">={version},<{major + 1}"

    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "afinar"\nversion = "{version}"\n\n'
        "[project.optional-dependencies]\n"
        'ui = ["fastapi>=0.115"]\n'
        'docs = ["pypdf>=4.2"]\n'
        'demo = ["reportlab>=4.2"]\n'
        'mcp = ["mcp>=1.9,<2"]\n'
        'all = ["afinar[ui,docs,mcp]"]\n'
        'dev = ["afinar[all]"]\n\n'
        '[tool.ruff]\ntarget-version = "py311"\n',
        encoding="utf-8",
    )
    (tmp_path / "src" / "afinar").mkdir(parents=True)
    (tmp_path / "src" / "afinar" / "__init__.py").write_text(
        f'"""Afinar AI."""\n\n__version__ = "{version}"\n',
        encoding="utf-8",
    )
    (tmp_path / "shim" / "skillgate-ai").mkdir(parents=True)
    (tmp_path / "shim" / "skillgate-ai" / "pyproject.toml").write_text(
        f'[project]\nname = "skillgate-ai"\nversion = "{version}"\n'
        f'dependencies = [\n  "afinar{pin}",\n]\n\n'
        "[project.optional-dependencies]\n"
        f'ui = ["afinar[ui]{pin}"]\n'
        f'docs = ["afinar[docs]{pin}"]\n'
        f'demo = ["afinar[demo]{pin}"]\n'
        f'mcp = ["afinar[mcp]{pin}"]\n'
        f'all = ["afinar[all]{pin}"]\n',
        encoding="utf-8",
    )
    (tmp_path / "shim" / "skillgate-ai" / "README.md").write_text(
        f"# skillgate-ai\n\n- It installs `afinar` (`afinar{pin}`).\n",
        encoding="utf-8",
    )
    for rel in (".claude-plugin/plugin.json", ".cursor-plugin/plugin.json"):
        p = tmp_path / "plugin" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps({"name": "afinar", "version": version}, indent=2) + "\n",
            encoding="utf-8",
        )
    (tmp_path / "README.md").write_text(
        f"pip install afinar=={version}\nThis repo tracks {version}.\n"
        'version: "' + version + '"\nDo not use 0.7.13 or 0.7.14.\n',
        encoding="utf-8",
    )
    (tmp_path / "docs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "docs" / "quickstart.md").write_text(
        f'pip install afinar=={version}\nversion: "{version}"\n',
        encoding="utf-8",
    )
    (tmp_path / "docs" / "judge.md").write_text(
        f'pip install afinar=={version}\nversion: "{version}"\n',
        encoding="utf-8",
    )
    (tmp_path / "CHANGELOG.md").write_text(
        f"# Changelog\n\n## Unreleased\n\n{unreleased}\n"
        f"## [{version}] - 2026-12-17\n\n- Prior.\n\n"
        "## [0.9.1] - 2026-12-17\n\n- Older.\n",
        encoding="utf-8",
    )
    if include_uv_lock:
        (tmp_path / "uv.lock").write_text(
            f'version = 1\n\n[[package]]\nname = "afinar"\nversion = "{version}"\n',
            encoding="utf-8",
        )
    return tmp_path


# --- bump_release tests ---


def test_parse_and_next_version() -> None:
    assert bump_release.next_version("0.10.0", "patch") == "0.10.1"
    assert bump_release.next_version("0.10.0", "minor") == "0.11.0"
    assert bump_release.next_version("0.10.0", "major") == "1.0.0"
    assert bump_release.shim_pin("0.10.1") == ">=0.10.1,<1"
    assert bump_release.shim_pin("1.2.3") == ">=1.2.3,<2"
    with pytest.raises(ValueError, match="Invalid semver"):
        bump_release.parse_semver("0.10")
    with pytest.raises(ValueError, match="Invalid semver"):
        bump_release.parse_semver("v0.10.0")


def test_bump_release_updates_all_surfaces_and_is_idempotent(tmp_path: Path) -> None:
    repo = _make_fake_repo(tmp_path)

    res1 = bump_release.bump_release(
        repo,
        bump="patch",
        release_date="2026-12-31",
        skip_uv_lock=True,
    )
    assert res1.previous_version == "0.10.0"
    assert res1.target_version == "0.10.1"
    assert not res1.dry_run
    assert set(res1.changed_files) == set(bump_release.VERSION_SURFACES)
    assert "Fix something important." in res1.changelog_excerpt

    # Verify every surface was updated consistently (including docs pins and preserving 0.7.13).
    assert tomllib.loads((repo / "pyproject.toml").read_text())["project"]["version"] == "0.10.1"
    assert '__version__ = "0.10.1"' in (repo / "src/afinar/__init__.py").read_text()
    shim_toml = tomllib.loads((repo / "shim/skillgate-ai/pyproject.toml").read_text())
    assert shim_toml["project"]["version"] == "0.10.1"
    assert shim_toml["project"]["dependencies"] == ["afinar>=0.10.1,<1"]
    for extra in ("ui", "docs", "demo", "mcp", "all"):
        assert shim_toml["project"]["optional-dependencies"][extra] == [
            f"afinar[{extra}]>=0.10.1,<1"
        ]
    assert "afinar>=0.10.1,<1" in (repo / "shim/skillgate-ai/README.md").read_text()
    for rel in (".claude-plugin/plugin.json", ".cursor-plugin/plugin.json"):
        assert json.loads((repo / "plugin" / rel).read_text())["version"] == "0.10.1"
    readme = (repo / "README.md").read_text()
    assert "afinar==0.10.1" in readme
    assert "This repo tracks 0.10.1" in readme
    assert "0.7.13 or 0.7.14" in readme
    assert "afinar==0.10.1" in (repo / "docs/quickstart.md").read_text()
    assert 'version: "0.10.1"' in (repo / "docs/judge.md").read_text()

    changelog = (repo / "CHANGELOG.md").read_text()
    assert "## Unreleased\n\n## [0.10.1] - 2026-12-31\n\n- Fix something important." in changelog
    assert bump_release.extract_unreleased_notes(changelog) == ""

    # Second run with the same target version is a clean no-op.
    res2 = bump_release.bump_release(
        repo,
        target_version="0.10.1",
        release_date="2026-12-31",
        skip_uv_lock=True,
    )
    assert res2.changed_files == []
    assert res2.target_version == "0.10.1"
    assert "Fix something important." in res2.changelog_excerpt


def test_bump_release_dry_run_touches_no_files(tmp_path: Path) -> None:
    repo = _make_fake_repo(tmp_path)
    before = {rel: (repo / rel).read_bytes() for rel in bump_release.VERSION_SURFACES}

    res = bump_release.bump_release(
        repo,
        bump="minor",
        release_date="2026-12-31",
        dry_run=True,
    )
    assert res.dry_run is True
    assert res.target_version == "0.11.0"
    assert "pyproject.toml" in res.changed_files
    assert "uv.lock" in res.changed_files

    after = {rel: (repo / rel).read_bytes() for rel in bump_release.VERSION_SURFACES}
    assert before == after


def test_bump_release_rejects_empty_unreleased_by_default(tmp_path: Path) -> None:
    repo = _make_fake_repo(tmp_path, unreleased="")
    with pytest.raises(ValueError, match="empty"):
        bump_release.bump_release(repo, bump="patch", skip_uv_lock=True)

    res = bump_release.bump_release(
        repo,
        bump="patch",
        release_date="2026-12-31",
        skip_uv_lock=True,
        allow_empty_changelog=True,
    )
    assert res.target_version == "0.10.1"
    assert "## [0.10.1] - 2026-12-31" in (repo / "CHANGELOG.md").read_text()


def test_bump_release_rolls_back_on_uv_lock_failure(tmp_path: Path) -> None:
    repo = _make_fake_repo(tmp_path)
    before = {rel: (repo / rel).read_bytes() for rel in (*bump_release.VERSION_SURFACES, "uv.lock")}

    failed_proc = mock.Mock(returncode=1, stderr="simulated lock failure")
    with (
        mock.patch.object(bump_release.shutil, "which", return_value="/usr/bin/uv"),
        mock.patch.object(bump_release.subprocess, "run", return_value=failed_proc),
        pytest.raises(RuntimeError, match="uv lock failed"),
    ):
        bump_release.bump_release(repo, bump="patch", release_date="2026-12-31")

    after = {rel: (repo / rel).read_bytes() for rel in (*bump_release.VERSION_SURFACES, "uv.lock")}
    assert before == after


def test_bump_release_refuses_downgrade_and_historical_changelog_rewrite(tmp_path: Path) -> None:
    repo = _make_fake_repo(tmp_path, version="0.10.0")
    with pytest.raises(ValueError, match="Refusing to downgrade"):
        bump_release.bump_release(repo, target_version="0.9.1", skip_uv_lock=True)

    changelog = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="historical"):
        bump_release.promote_changelog(changelog, "0.9.1", "2026-12-31", previous_version="0.10.0")


def test_bump_release_preserves_file_mode_and_rolls_back_mid_write(tmp_path: Path) -> None:
    repo = _make_fake_repo(tmp_path)
    target_file = repo / "pyproject.toml"
    os.chmod(target_file, 0o644)

    # Mid-write failure on 3rd file must restore files 1 and 2.
    before = {rel: (repo / rel).read_bytes() for rel in bump_release.VERSION_SURFACES}
    real_write = bump_release._atomic_write_bytes
    calls = 0

    def flaky_write(path: Path, data: bytes) -> None:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise OSError("disk full")
        real_write(path, data)

    with (
        mock.patch.object(bump_release, "_atomic_write_bytes", side_effect=flaky_write),
        pytest.raises(OSError, match="disk full"),
    ):
        bump_release.bump_release(repo, bump="patch", release_date="2026-12-31", skip_uv_lock=True)

    after = {rel: (repo / rel).read_bytes() for rel in bump_release.VERSION_SURFACES}
    assert before == after

    # Successful bump preserves 0o644 mode (not 0o600 from mkstemp).
    bump_release.bump_release(repo, bump="patch", release_date="2026-12-31", skip_uv_lock=True)
    assert stat.S_IMODE(target_file.stat().st_mode) == 0o644


def test_bump_release_cli_dry_run_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _make_fake_repo(tmp_path)
    rc = bump_release.main(
        [
            "--repo-root",
            str(repo),
            "--bump",
            "patch",
            "--date",
            "2026-12-31",
            "--dry-run",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["target_version"] == "0.10.1"
    assert payload["dry_run"] is True


# --- release_plan tests ---


def test_decide_bump_rules() -> None:
    bump, _ = release_plan.decide_bump(["fix: guard issue (#150)"])
    assert bump == "patch"

    bump, _ = release_plan.decide_bump(["feat(mcp): add trace_import (#145)"])
    assert bump == "minor"

    bump, _ = release_plan.decide_bump(["feat!: breaking change"])
    assert bump == "minor"

    bump, _ = release_plan.decide_bump(["fix: bug"], merged_pr_labels=["release:minor"])
    assert bump == "minor"

    bump, _ = release_plan.decide_bump(["fix: bug"], release_pr_labels=["release:minor"])
    assert bump == "minor"

    # Explicit release:patch on the release/next PR overrides feat: commits.
    bump, _ = release_plan.decide_bump(["feat: something"], release_pr_labels=["release:patch"])
    assert bump == "patch"

    # Manual workflow_dispatch override wins over everything.
    bump, _ = release_plan.decide_bump(
        ["fix: bug"], release_pr_labels=["release:patch"], override_bump="minor"
    )
    assert bump == "minor"


def test_build_release_plan_scenarios(tmp_path: Path) -> None:
    repo_empty = _make_fake_repo(tmp_path / "empty", unreleased="")
    plan_empty = release_plan.build_release_plan(
        repo_empty, pypi_version="0.10.0", commits=["fix: a"]
    )
    assert not plan_empty.should_release

    repo_patch = _make_fake_repo(tmp_path / "patch", unreleased="- Fix guard.\n")
    plan_patch = release_plan.build_release_plan(
        repo_patch, pypi_version="0.10.0", commits=["fix(guard): keep exe ro (#150)"]
    )
    assert plan_patch.should_release
    assert plan_patch.bump == "patch"
    assert plan_patch.next_version == "0.10.1"
    assert "Phase 1 Manual Release Checklist" in plan_patch.pr_body
    assert "never tags or publishes" in plan_patch.pr_body

    plan_minor = release_plan.build_release_plan(
        repo_patch,
        pypi_version="0.10.0",
        commits=["feat(mcp): expose OTLP tools (#145)"],
    )
    assert plan_minor.should_release
    assert plan_minor.bump == "minor"
    assert plan_minor.next_version == "0.11.0"

    # Already bumped ahead of PyPI on main: wait for owner to tag/publish instead of skipping.
    repo_ahead = _make_fake_repo(tmp_path / "ahead", version="0.10.1", unreleased="- Extra fix.\n")
    plan_ahead = release_plan.build_release_plan(
        repo_ahead, pypi_version="0.10.0", commits=["fix: extra"]
    )
    assert not plan_ahead.should_release
    assert "tag and publish v0.10.1" in plan_ahead.reason

    # Real temp git repo: no commits since v0.10.0 -> should_release is False.
    git_repo = _make_fake_repo(tmp_path / "gitrepo", version="0.10.0", unreleased="- Note.\n")
    subprocess.run(["git", "init"], cwd=git_repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=git_repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=git_repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=git_repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=git_repo, check=True, capture_output=True)
    subprocess.run(["git", "tag", "v0.10.0"], cwd=git_repo, check=True, capture_output=True)
    assert release_plan.git_tag_exists(git_repo, "v0.10.0")
    assert release_plan.git_commits_since_tag(git_repo, "v0.10.0") == []
    plan_not_ahead = release_plan.build_release_plan(git_repo, pypi_version="0.10.0")
    assert not plan_not_ahead.should_release


# --- check_version_consistency tests ---


def test_consistency_report_matches_and_detects_drift() -> None:
    ok_report = check_version_consistency.evaluate_published_surfaces(
        pypi_afinar="0.10.0",
        pypi_shim="0.10.0",
        latest_tag="0.10.0",
        github_release="0.10.0",
        ghcr_ok=True,
        ghcr_detail="ghcr.io/vigneshm1995personal/afinar:v0.10.0 present",
    )
    assert ok_report.all_consistent is True

    drift_report = check_version_consistency.evaluate_published_surfaces(
        pypi_afinar="0.10.0",
        pypi_shim="0.10.0",
        latest_tag="0.10.0",
        github_release="0.9.1",
        ghcr_ok=True,
        ghcr_detail="present",
        stale_pr=(52.5, "https://github.com/vigneshm1995personal/afinar/pull/999"),
    )
    assert drift_report.all_consistent is False
    md = check_version_consistency.format_markdown(drift_report)
    assert "MISMATCH" in md
    assert "52.5h" in md


def test_local_repo_surfaces_are_consistent(tmp_path: Path) -> None:
    surfaces = check_version_consistency.inspect_local_repo_surfaces(ROOT)
    assert all(s.ok for s in surfaces), surfaces

    # Stale [demo] pin in shim/skillgate-ai/pyproject.toml must be caught.
    drift_repo = _make_fake_repo(tmp_path / "demo_drift", version="0.10.1")
    shim_path = drift_repo / "shim" / "skillgate-ai" / "pyproject.toml"
    shim_path.write_text(
        shim_path.read_text(encoding="utf-8").replace(
            'demo = ["afinar[demo]>=0.10.1,<1"]', 'demo = ["afinar[demo]>=0.10.0,<1"]'
        ),
        encoding="utf-8",
    )
    drift_surfaces = {
        s.name: s for s in check_version_consistency.inspect_local_repo_surfaces(drift_repo)
    }
    assert drift_surfaces["repo:shim/skillgate-ai/pyproject.toml"].ok is False

    # Local repo behind PyPI must fail consistency check.
    behind_local = [
        check_version_consistency.SurfaceStatus("repo:pyproject.toml", "0.9.1", True, "local")
    ]
    report = check_version_consistency.evaluate_published_surfaces(
        pypi_afinar="0.10.0",
        pypi_shim="0.10.0",
        latest_tag="0.10.0",
        github_release="0.10.0",
        ghcr_ok=True,
        ghcr_detail="present",
        local_surfaces=behind_local,
    )
    assert report.all_consistent is False

    # Stale PR check uses created_at (ignores updated_at resets from force-pushes).
    fake_prs = [
        {
            "created_at": "2026-12-28T00:00:00Z",
            "updated_at": "2026-12-31T00:00:00Z",
            "html_url": "https://github.com/vigneshm1995personal/afinar/pull/999",
        }
    ]
    with mock.patch.object(check_version_consistency, "_http_json", return_value=fake_prs):
        age_h, url = check_version_consistency.check_stale_release_pr(
            "vigneshm1995personal/afinar",
            "tok",
            now=datetime(2026, 12, 31, 0, 0, tzinfo=UTC),
        )
    assert age_h == 72.0
    assert url == "https://github.com/vigneshm1995personal/afinar/pull/999"


# --- workflow guardrails ---


def test_phase1_workflows_respect_permissions_and_boundaries() -> None:
    release_pr_text = (ROOT / ".github/workflows/release-pr.yml").read_text(encoding="utf-8")
    release_pr = yaml.safe_load(release_pr_text)
    assert release_pr["permissions"] == {"contents": "write", "pull-requests": "write"}
    assert "concurrency" not in release_pr
    assert release_pr["jobs"]["release-pr"]["concurrency"] == {
        "group": "release-pr",
        "cancel-in-progress": False,
    }
    for forbidden in ("git tag", "pypi-publish", "gh release", "git push --tags", "refs/tags/"):
        assert forbidden not in release_pr_text

    consistency_text = (ROOT / ".github/workflows/version-consistency.yml").read_text(
        encoding="utf-8"
    )
    consistency = yaml.safe_load(consistency_text)
    assert consistency["permissions"] == {
        "contents": "read",
        "pull-requests": "read",
    }
    assert "schedule" in consistency[True] or "schedule" in consistency.get("on", {})
