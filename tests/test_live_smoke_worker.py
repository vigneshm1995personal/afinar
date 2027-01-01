"""Unit tests for scripts/live_smoke_worker.py and ops/mac-mini/ LaunchDaemon assets."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import live_smoke_worker as lsw  # noqa: E402


def _fake_cli(bin_dir: Path, name: str, body: str) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_sample_repo(base: Path) -> Path:
    (base / "src" / "afinar").mkdir(parents=True)
    (base / "src" / "afinar" / "__init__.py").write_text(
        '"""afinar package."""\n__version__ = "0.10.1"\n',
        encoding="utf-8",
    )
    (base / "src" / "afinar" / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
    (base / "shim" / "compat-pkg" / "src" / "compat_shim").mkdir(parents=True)
    (base / "shim" / "compat-pkg" / "src" / "compat_shim" / "__init__.py").write_text(
        "ALIAS = True\n",
        encoding="utf-8",
    )
    (base / "shim" / "compat-pkg" / "README.md").write_text(
        "Version 0.10.1\n",
        encoding="utf-8",
    )
    (base / "shim" / "compat-pkg" / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools>=68"]\n'
        '[project]\nname = "compat-pkg"\nversion = "0.10.1"\n'
        'requires-python = ">=3.11"\ndependencies = ["afinar>=0.10.1,<1"]\n',
        encoding="utf-8",
    )
    (base / "web" / "src").mkdir(parents=True)
    (base / "web" / "src" / "App.tsx").write_text(
        "export const App = () => null;\n", encoding="utf-8"
    )
    (base / "tests" / "integration").mkdir(parents=True)
    (base / "tests" / "conftest.py").write_text("# conftest\n", encoding="utf-8")
    (base / "tests" / "integration" / "test_live_smoke.py").write_text(
        "def test_ok(): pass\n", encoding="utf-8"
    )
    (base / "tests" / "integration" / "_support.py").write_text("X = 1\n", encoding="utf-8")
    (base / "skills" / "pdf").mkdir(parents=True)
    (base / "skills" / "pdf" / "SKILL.md").write_text("---\nname: pdf\n---\n", encoding="utf-8")
    (base / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools>=68", "wheel"]\n'
        '[project]\nname = "afinar"\nversion = "0.10.1"\n'
        'requires-python = ">=3.11"\ndependencies = ["typer>=0.12", "httpx>=0.27"]\n'
        '[project.optional-dependencies]\ndocs = ["pypdf>=7.2"]\n',
        encoding="utf-8",
    )
    (base / "docs").mkdir(parents=True)
    (base / "docs" / "README.md").write_text("Initial docs\n", encoding="utf-8")
    (base / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    return base


class TestContentHash:
    def test_docs_and_version_bump_do_not_change_hash(self, tmp_path: Path) -> None:
        repo = _make_sample_repo(tmp_path / "repo")
        h0 = lsw.compute_content_hash(repo)

        # Docs-only + CHANGELOG change
        (repo / "docs" / "README.md").write_text("Updated docs!\n", encoding="utf-8")
        (repo / "CHANGELOG.md").write_text("# Changelog\n- new item\n", encoding="utf-8")
        assert lsw.compute_content_hash(repo) == h0

        # Version-only bump (mirrors scripts/bump_release.py)
        (repo / "src" / "afinar" / "__init__.py").write_text(
            '"""afinar package."""\n__version__ = "0.10.2"\n',
            encoding="utf-8",
        )
        (repo / "pyproject.toml").write_text(
            (repo / "pyproject.toml").read_text(encoding="utf-8").replace("0.10.1", "0.10.2"),
            encoding="utf-8",
        )
        (repo / "shim" / "compat-pkg" / "pyproject.toml").write_text(
            (repo / "shim" / "compat-pkg" / "pyproject.toml")
            .read_text(encoding="utf-8")
            .replace("0.10.1", "0.10.2"),
            encoding="utf-8",
        )
        (repo / "shim" / "compat-pkg" / "README.md").write_text(
            "Version 0.10.2\n", encoding="utf-8"
        )
        assert lsw.compute_content_hash(repo) == h0

    @pytest.mark.parametrize(
        ("rel_path", "new_content"),
        [
            ("src/afinar/core.py", "VALUE = 2\n"),
            ("src/afinar/__init__.py", '"""changed."""\n__version__ = "0.10.1"\n'),
            ("shim/compat-pkg/src/compat_shim/__init__.py", "ALIAS = False\n"),
            ("web/src/App.tsx", "export const App = () => 'hi';\n"),
            ("tests/integration/test_live_smoke.py", "def test_ok(): assert True\n"),
            ("tests/integration/_support.py", "X = 2\n"),
            ("tests/conftest.py", "# changed\n"),
            ("skills/pdf/SKILL.md", "---\nname: pdf\n---\nchanged\n"),
            (
                "pyproject.toml",
                '[build-system]\nrequires = ["setuptools>=68", "wheel"]\n'
                '[project]\nname = "afinar"\nversion = "0.10.1"\n'
                'requires-python = ">=3.11"\ndependencies = ["typer>=0.13", "httpx>=0.27"]\n'
                '[project.optional-dependencies]\ndocs = ["pypdf>=7.2"]\n',
            ),
            (
                "pyproject.toml",
                '[build-system]\nrequires = ["setuptools>=68", "wheel"]\n'
                '[project]\nname = "afinar"\nversion = "0.10.1"\n'
                'requires-python = ">=3.11"\ndependencies = ["typer>=0.12", "httpx>=0.27"]\n'
                '[project.scripts]\nafinar = "afinar.cli:main"\n'
                '[project.optional-dependencies]\ndocs = ["pypdf>=7.2"]\n',
            ),
        ],
    )
    def test_runtime_web_test_or_dep_change_busts_hash(
        self, tmp_path: Path, rel_path: str, new_content: str
    ) -> None:
        repo = _make_sample_repo(tmp_path / "repo")
        h0 = lsw.compute_content_hash(repo)
        (repo / rel_path).write_text(new_content, encoding="utf-8")
        assert lsw.compute_content_hash(repo) != h0


class TestSmokeCache:
    def test_record_lookup_and_ttl_expiry(self, tmp_path: Path) -> None:
        cache = lsw.SmokeCache(tmp_path / "cache.json")
        harnesses = ("cursor-agent", "claude", "codex")
        results = [lsw.HarnessResult(h, True, 1, 12.5) for h in harnesses]
        t0 = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)

        assert cache.lookup("abc123", harnesses, now=t0) is None
        cache.record(
            content_hash="abc123",
            harnesses=harnesses,
            source_sha="1111111",
            results=results,
            now=t0,
        )

        hit = cache.lookup("abc123", harnesses, ttl_hours=24, now=t0 + timedelta(hours=23))
        assert hit is not None
        assert hit.source_sha == "1111111"
        assert hit.passed is True

        # Expired beyond TTL
        assert cache.lookup("abc123", harnesses, ttl_hours=24, now=t0 + timedelta(hours=25)) is None
        # Different harness set misses cache
        assert (
            cache.lookup("abc123", ("claude",), ttl_hours=24, now=t0 + timedelta(hours=1)) is None
        )

    def test_failed_run_is_not_cached_and_corrupt_file_recovers(self, tmp_path: Path) -> None:
        cache_file = tmp_path / "cache.json"
        cache = lsw.SmokeCache(cache_file)
        cache.record(
            content_hash="deadbeef",
            harnesses=("claude",),
            source_sha="2222222",
            results=[lsw.HarnessResult("claude", False, 2, 10.0, "boom")],
        )
        assert cache.lookup("deadbeef", ("claude",)) is None

        cache_file.write_text("{not valid json", encoding="utf-8")
        assert cache.lookup("deadbeef", ("claude",)) is None


class TestWorkerLock:
    def test_lock_blocks_concurrent_acquisition_and_releases(self, tmp_path: Path) -> None:
        lock_file = tmp_path / "state" / "worker.lock"
        with lsw.WorkerLock(lock_file) as lock1:
            assert lock1.acquired is True
            with lsw.WorkerLock(lock_file) as lock2:
                assert lock2.acquired is False

        # After release, a new lock succeeds.
        with lsw.WorkerLock(lock_file) as lock3:
            assert lock3.acquired is True


class TestTokenLoading:
    def test_rejects_world_or_group_readable_token_file(self, tmp_path: Path) -> None:
        token_file = tmp_path / "github_token"
        token_file.write_text("github_pat_test_secret\n", encoding="utf-8")
        os.chmod(token_file, 0o644)
        with pytest.raises(PermissionError, match="chmod 600"):
            lsw.load_github_token(token_file=token_file, keychain_service="", env={})

    def test_reads_0600_token_file_and_env_fallback(self, tmp_path: Path) -> None:
        token_file = tmp_path / "github_token"
        token_file.write_text("github_pat_file_token\n", encoding="utf-8")
        os.chmod(token_file, 0o600)
        assert (
            lsw.load_github_token(token_file=token_file, keychain_service="", env={})
            == "github_pat_file_token"
        )
        assert (
            lsw.load_github_token(
                token_file=tmp_path / "missing",
                keychain_service="",
                env={"AFINAR_SMOKE_GITHUB_TOKEN": "github_pat_env_token"},
            )
            == "github_pat_env_token"
        )


class TestPRSelectionAndChecks:
    def test_select_candidate_prs_enforces_same_repo_and_author(self) -> None:
        prs = [
            {
                "number": 200,
                "html_url": "https://github.com/vigneshm1995personal/afinar/pull/200",
                "user": {"login": "github-actions[bot]"},
                "base": {"ref": "main"},
                "head": {
                    "ref": "release/next",
                    "sha": "aaaaaaa1111111",
                    "repo": {"full_name": "vigneshm1995personal/afinar"},
                },
                "labels": [],
            },
            {
                # Fork PR trying to spoof release/next — MUST be rejected
                "number": 201,
                "html_url": "https://github.com/vigneshm1995personal/afinar/pull/201",
                "user": {"login": "attacker"},
                "base": {"ref": "main"},
                "head": {
                    "ref": "release/next",
                    "sha": "bbbbbbb2222222",
                    "repo": {"full_name": "attacker/afinar"},
                },
                "labels": [{"name": "live-smoke"}],
            },
            {
                # Same-repo PR by owner with live-smoke label — accepted when trigger_label set
                "number": 202,
                "html_url": "https://github.com/vigneshm1995personal/afinar/pull/202",
                "user": {"login": "vigneshm1995personal"},
                "base": {"ref": "main"},
                "head": {
                    "ref": "feat/harness-fix",
                    "sha": "ccccccc3333333",
                    "repo": {"full_name": "vigneshm1995personal/afinar"},
                },
                "labels": [{"name": "live-smoke"}],
            },
        ]
        selected = lsw.select_candidate_prs(
            prs,
            repo="vigneshm1995personal/afinar",
            trigger_label="live-smoke",
        )
        assert [c.pr_number for c in selected] == [200, 202]

        release_only = lsw.select_candidate_prs(prs, repo="vigneshm1995personal/afinar")
        assert [c.pr_number for c in release_only] == [200]

    def test_existing_status_and_required_check(self) -> None:
        combined = {
            "statuses": [
                {"context": "other/check", "state": "success"},
                {"context": "live-smoke/mac-mini", "state": "success"},
            ]
        }
        assert lsw.existing_status_state(combined) == "success"
        assert lsw.existing_status_state({"statuses": []}) is None

        runs = [
            {"name": "lint", "status": "completed", "conclusion": "success"},
            {"name": "all-gates", "status": "completed", "conclusion": "success"},
        ]
        assert lsw.required_check_passed(runs, "all-gates") is True
        assert (
            lsw.required_check_passed([{"name": "all-gates", "status": "in_progress"}], "all-gates")
            is False
        )
        rerun_failed = [
            {
                "id": 10,
                "name": "all-gates",
                "head_sha": "abc1234",
                "app": {"slug": "github-actions"},
                "status": "completed",
                "conclusion": "success",
            },
            {
                "id": 20,
                "name": "all-gates",
                "head_sha": "abc1234",
                "app": {"slug": "github-actions"},
                "status": "completed",
                "conclusion": "failure",
            },
        ]
        assert lsw.required_check_passed(rerun_failed, "all-gates", head_sha="abc1234") is False

    def test_bot_release_next_falls_back_to_base_sha_gate_when_head_has_no_runs(self) -> None:
        class _FakeCheckGH:
            def get_check_runs(self, _repo: str, sha: str) -> list[dict[str, Any]]:
                if sha == "head111":
                    return []
                if sha == "base000":
                    return [
                        {
                            "id": 1,
                            "name": "all-gates",
                            "head_sha": "base000",
                            "app": {"slug": "github-actions"},
                            "status": "completed",
                            "conclusion": "success",
                        }
                    ]
                return []

        bot_cand = lsw.CandidateTarget(
            sha="head111",
            pr_number=300,
            pr_url=None,
            branch="release/next",
            author="github-actions[bot]",
            base_sha="base000",
        )
        human_cand = lsw.CandidateTarget(
            sha="head111",
            pr_number=301,
            pr_url=None,
            branch="feat/x",
            author="vigneshm1995personal",
            base_sha="base000",
        )
        gh = _FakeCheckGH()
        assert lsw.candidate_gate_ready(gh, "a/b", bot_cand, required_check="all-gates") is True  # type: ignore[arg-type]
        assert lsw.candidate_gate_ready(gh, "a/b", human_cand, required_check="all-gates") is False  # type: ignore[arg-type]


class TestRetryAndStatusFormatting:
    def test_retry_succeeds_on_second_attempt(self) -> None:
        calls = {"n": 0}

        def flaky(_harness: str) -> tuple[bool, float, str]:
            calls["n"] += 1
            if calls["n"] == 1:
                return False, 5.0, "transient rate limit"
            return True, 7.5, ""

        res = lsw.run_harness_with_retry("claude", runner=flaky, max_retries=1)
        assert res.passed is True
        assert res.attempts == 2
        assert res.duration_s == pytest.approx(12.5)

    @pytest.mark.parametrize("max_retries", [0, 1, 3])
    def test_pr_comment_shows_every_failed_attempt(self, max_retries: int) -> None:
        causes = [f"cause-{i}" for i in range(max_retries + 1)]
        tails = iter(["x" * 3000 + cause for cause in causes])
        res = lsw.run_harness_with_retry(
            "codex", runner=lambda _h: (False, 1.0, next(tails)), max_retries=max_retries
        )
        comment = lsw.format_pr_comment(
            lsw.SmokeOutcome(
                sha="5" * 40,
                pr_number=1,
                content_hash="abc",
                cached=False,
                passed=False,
                results=[res],
                status_state="failure",
                status_description="",
            )
        )
        for attempt, cause in enumerate(causes, start=1):
            assert f"[attempt {attempt}]" in comment
            assert cause in comment

    def test_runner_redacts_before_truncating(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A cut through a key drops the prefix the redaction patterns match on."""
        body = "k" * 40
        # The 3000-char slice would start just after "sk-ant-".
        output = "sk-ant-" + body + "z" * (3000 - len(body))

        def fake_cmd(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr=output)

        monkeypatch.setattr(lsw, "_run_cmd", fake_cmd)
        run = lsw.make_pytest_harness_runner(
            worktree_dir=tmp_path, venv_python=tmp_path / "python", keyed_root=tmp_path
        )
        passed, _duration, tail = run("codex")
        assert passed is False
        assert body not in tail

    def test_retry_fails_after_exhausting_attempts(self) -> None:
        res = lsw.run_harness_with_retry(
            "codex",
            runner=lambda _h: (False, 3.0, "auth error"),
            max_retries=1,
        )
        assert res.passed is False
        assert res.attempts == 2
        assert "auth error" in res.output_tail

    def test_status_description_within_github_140_char_limit(self) -> None:
        results = [
            lsw.HarnessResult("cursor-agent", True, 1, 18.2),
            lsw.HarnessResult("claude", True, 2, 24.7),
            lsw.HarnessResult("codex", True, 1, 15.0),
        ]
        desc_fresh = lsw.format_status_description(
            results, content_hash="abcdef1234567890", cached=False
        )
        desc_cached = lsw.format_status_description(
            results, content_hash="abcdef1234567890", cached=True
        )
        assert desc_fresh.startswith("PASS:")
        assert "(try 2)" in desc_fresh
        assert len(desc_fresh) <= 140
        assert "cached abcdef1234" in desc_cached
        assert len(desc_cached) <= 140


class _FakeGitHub:
    def __init__(self, *, allow_comments: bool = True) -> None:
        self.statuses: list[dict[str, Any]] = []
        self.comments: list[tuple[int, str]] = []
        self.allow_comments = allow_comments

    def post_commit_status(
        self,
        repo: str,
        sha: str,
        *,
        state: str,
        description: str,
        context: str = lsw.STATUS_CONTEXT,
        target_url: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "repo": repo,
            "sha": sha,
            "state": state,
            "description": description,
            "context": context,
            "target_url": target_url,
        }
        self.statuses.append(payload)
        return payload

    def upsert_pr_comment(self, repo: str, pr_number: int, body: str) -> str | None:
        if not self.allow_comments:
            return None
        self.comments.append((pr_number, body))
        return f"https://github.com/{repo}/pull/{pr_number}#issuecomment-1"


class TestExecuteTargetEndToEnd:
    def test_fresh_run_then_cached_rerun_posts_expected_statuses(self, tmp_path: Path) -> None:
        repo_dir = _make_sample_repo(tmp_path / "checkout")
        state_dir = tmp_path / "state"
        cache = lsw.SmokeCache(state_dir / "cache.json")
        gh = _FakeGitHub()
        invocations: list[str] = []

        def fake_runner(harness: str) -> tuple[bool, float, str]:
            invocations.append(harness)
            return True, 4.0, ""

        target1 = lsw.CandidateTarget(
            sha="1111111111111111",
            pr_number=99,
            pr_url="https://github.com/vigneshm1995personal/afinar/pull/99",
            branch="release/next",
            author="github-actions[bot]",
        )
        out1 = lsw.execute_target(
            target1,
            repo="vigneshm1995personal/afinar",
            repo_url="https://github.com/vigneshm1995personal/afinar.git",
            state_dir=state_dir,
            keyed_root=tmp_path,
            harnesses=("cursor-agent", "claude", "codex"),
            cache=cache,
            gh=gh,  # type: ignore[arg-type]
            local_checkout=repo_dir,
            harness_runner_override=fake_runner,
        )
        assert out1.passed is True
        assert out1.cached is False
        assert invocations == ["cursor-agent", "claude", "codex"]
        assert [s["state"] for s in gh.statuses] == ["pending", "success"]
        assert gh.statuses[-1]["context"] == "live-smoke/mac-mini"
        assert (
            gh.statuses[-1]["target_url"]
            == "https://github.com/vigneshm1995personal/afinar/pull/99#issuecomment-1"
        )

        # Docs-only change + new SHA -> cache hit, zero harness runs
        (repo_dir / "CHANGELOG.md").write_text("# Updated\n", encoding="utf-8")
        target2 = lsw.CandidateTarget(
            sha="2222222222222222",
            pr_number=99,
            pr_url="https://github.com/vigneshm1995personal/afinar/pull/99",
            branch="release/next",
            author="github-actions[bot]",
        )
        out2 = lsw.execute_target(
            target2,
            repo="vigneshm1995personal/afinar",
            repo_url="https://github.com/vigneshm1995personal/afinar.git",
            state_dir=state_dir,
            keyed_root=tmp_path,
            harnesses=("cursor-agent", "claude", "codex"),
            cache=cache,
            gh=gh,  # type: ignore[arg-type]
            local_checkout=repo_dir,
            harness_runner_override=fake_runner,
        )
        assert out2.passed is True
        assert out2.cached is True
        assert len(invocations) == 3  # no extra runs!
        assert gh.statuses[-1]["sha"] == "2222222222222222"
        assert gh.statuses[-1]["state"] == "success"
        assert "cached" in gh.statuses[-1]["description"]

    def test_run_files_live_in_state_dir_not_system_tmp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """macOS dirhelper purges $TMPDIR files with old atimes, which uv-cloned wheels keep."""
        state_dir = tmp_path / "state"
        seen: dict[str, Path] = {}

        def fake_checkout(*, dest_dir: Path, **_kwargs: Any) -> None:
            _make_sample_repo(dest_dir)
            seen["checkout"] = dest_dir

        def fake_venv(_worktree: Path, venv_dir: Path, **_kwargs: Any) -> Path:
            seen["venv"] = venv_dir
            return _fake_cli(venv_dir / "bin", "python", "exit 0")

        monkeypatch.setattr(lsw, "prepare_clean_checkout", fake_checkout)
        monkeypatch.setattr(lsw, "install_checkout_venv", fake_venv)
        monkeypatch.setattr(
            lsw, "make_pytest_harness_runner", lambda **_kwargs: lambda _h: (True, 1.0, "")
        )
        monkeypatch.setattr(lsw, "check_agent_clis", lambda _names: {"codex": "codex-cli 9.9.9"})
        out = lsw.execute_target(
            lsw.CandidateTarget(
                sha="4444444444444444", pr_number=None, pr_url=None, branch=None, author=None
            ),
            repo="vigneshm1995personal/afinar",
            repo_url="https://github.com/vigneshm1995personal/afinar.git",
            state_dir=state_dir,
            keyed_root=tmp_path,
            harnesses=("codex",),
            cache=lsw.SmokeCache(state_dir / "cache.json"),
            gh=None,
        )
        assert out.passed is True
        comment = lsw.format_pr_comment(out)
        assert "codex `codex-cli 9.9.9`" in comment
        assert f"last tested `{lsw.TESTED_CODEX_VERSION}`" in comment
        work_root = state_dir / "work"
        assert seen["checkout"].is_relative_to(work_root)
        assert seen["venv"].is_relative_to(work_root)
        assert list(work_root.iterdir()) == []

    def test_main_sweeps_only_run_dirs_too_old_to_be_live(self, tmp_path: Path) -> None:
        state_dir = tmp_path / "state"
        stale = state_dir / "work" / "run-dead"
        recent = state_dir / "work" / "run-live"
        for run_dir in (stale, recent):
            (run_dir / "venv").mkdir(parents=True)
        two_days_ago = datetime.now(UTC).timestamp() - 2 * 86400
        os.utime(stale, (two_days_ago, two_days_ago))
        args = ["--keyed-root", str(tmp_path), "--state-dir", str(state_dir), "--dry-run"]
        args += ["--token-file", str(tmp_path / "none"), "--sha", "not-a-sha"]

        assert lsw.main(args) == 2
        assert not stale.exists()
        # May belong to a worker on another --lock-file, or to a killed worker's children.
        assert (recent / "venv").is_dir()

    def test_run_dir_stays_fresh_however_many_harnesses_run(self, tmp_path: Path) -> None:
        state_dir = tmp_path / "state"
        ages: list[float] = []

        def runner(_harness: str) -> tuple[bool, float, str]:
            (run_dir,) = (state_dir / "work").iterdir()
            ages.append(datetime.now(UTC).timestamp() - run_dir.stat().st_mtime)
            os.utime(run_dir, (0, 0))  # as if this harness had run for a very long time
            return True, 1.0, ""

        lsw.execute_target(
            lsw.CandidateTarget(
                sha="6666666666666666", pr_number=None, pr_url=None, branch=None, author=None
            ),
            repo="vigneshm1995personal/afinar",
            repo_url="https://github.com/vigneshm1995personal/afinar.git",
            state_dir=state_dir,
            keyed_root=tmp_path,
            harnesses=("codex", "codex", "codex"),
            cache=lsw.SmokeCache(state_dir / "cache.json"),
            gh=None,
            local_checkout=_make_sample_repo(tmp_path / "checkout"),
            harness_runner_override=runner,
        )
        assert len(ages) == 3
        assert max(ages) < lsw.STALE_RUN_SEC

    def test_main_refuses_symlinked_work_dir(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        elsewhere = tmp_path / "elsewhere"
        unrelated = elsewhere / "run-unrelated"
        unrelated.mkdir(parents=True)
        os.utime(unrelated, (0, 0))
        state_dir = tmp_path / "state"
        state_dir.mkdir()
        (state_dir / "work").symlink_to(elsewhere)
        args = ["--keyed-root", str(tmp_path), "--state-dir", str(state_dir), "--dry-run"]
        assert lsw.main([*args, "--sha", "not-a-sha"]) == 2
        assert "symlink" in capsys.readouterr().err
        assert unrelated.is_dir()

    @pytest.mark.parametrize("value", ["-1", "4", "95"])
    def test_max_retries_is_bounded(self, value: str) -> None:
        """Keeps runs well under STALE_RUN_SEC and every attempt's share of the tail positive."""
        with pytest.raises(SystemExit):
            lsw.build_parser().parse_args(["--keyed-root", ".", "--max-retries", value])

    def test_github_client_rejects_non_github_host(self) -> None:
        with pytest.raises(ValueError, match="Unsupported GitHub API"):
            lsw.GitHubClient("tok", api_base="https://evil.example.com")

    def test_upsert_pr_comment_handles_403_gracefully(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = lsw.GitHubClient("tok")

        def raise_403(*_args: Any, **_kwargs: Any) -> Any:
            raise urllib.error.HTTPError(
                "https://api.github.com/repos/a/b/issues/1/comments",
                403,
                "Forbidden",
                {},  # type: ignore[arg-type]
                None,
            )

        monkeypatch.setattr(client, "_request", raise_403)
        assert client.upsert_pr_comment("a/b", 1, "body") is None

    def test_exception_during_run_posts_error_status_instead_of_stuck_pending(
        self, tmp_path: Path
    ) -> None:
        repo_dir = _make_sample_repo(tmp_path / "checkout")
        state_dir = tmp_path / "state"
        cache = lsw.SmokeCache(state_dir / "cache.json")
        gh = _FakeGitHub()

        def boom(_harness: str) -> tuple[bool, float, str]:
            raise RuntimeError(f"install failed at {tmp_path} with sk-ant-secret1234567890")

        target = lsw.CandidateTarget(
            sha="3333333333333333",
            pr_number=101,
            pr_url="https://github.com/vigneshm1995personal/afinar/pull/101",
            branch="release/next",
            author="github-actions[bot]",
        )
        out = lsw.execute_target(
            target,
            repo="vigneshm1995personal/afinar",
            repo_url="https://github.com/vigneshm1995personal/afinar.git",
            state_dir=state_dir,
            keyed_root=tmp_path,
            harnesses=("claude",),
            cache=cache,
            gh=gh,  # type: ignore[arg-type]
            local_checkout=repo_dir,
            harness_runner_override=boom,
        )
        assert out.status_state == "error"
        assert [s["state"] for s in gh.statuses] == ["pending", "error"]
        assert "sk-ant-secret1234567890" not in gh.statuses[-1]["description"]

    def test_redact_output_scrubs_secrets_paths_and_code_fences(self, tmp_path: Path) -> None:
        (tmp_path / ".afinar").mkdir()
        (tmp_path / ".afinar" / "keys").write_text(
            "OPENAI_API_KEY=custom_workspace_secret_value\n",
            encoding="utf-8",
        )
        raw = (
            f"Error at {tmp_path}/foo with sk-ant-abcdef1234567890 and "
            "github_pat_1234567890abcdefghij and custom_workspace_secret_value\n"
            "```bash\necho pwn\n```"
        )
        redacted = lsw.redact_output(raw, keyed_root=tmp_path)
        assert "sk-ant-" not in redacted
        assert "github_pat_" not in redacted
        assert "custom_workspace_secret_value" not in redacted
        assert str(tmp_path) not in redacted
        assert "```" not in redacted

    def test_upsert_pr_comment_ignores_hijacked_marker_from_other_user(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = lsw.GitHubClient("tok")
        calls: list[tuple[str, str]] = []

        def fake_request(method: str, path: str, payload: Any = None, **_kw: Any) -> Any:
            calls.append((method, path))
            if method == "GET" and path.endswith("/comments?per_page=100"):
                return [
                    {
                        "id": 999,
                        "user": {"login": "external-attacker"},
                        "body": f"{lsw.COMMENT_MARKER}\nspoofed",
                    }
                ]
            if method == "POST":
                return {"html_url": "https://github.com/a/b/pull/1#issuecomment-1000"}
            return {}

        monkeypatch.setattr(client, "_request", fake_request)
        url = client.upsert_pr_comment("a/b", 1, "real body", author_login="afinar-bot")
        assert url == "https://github.com/a/b/pull/1#issuecomment-1000"
        assert ("POST", "/repos/a/b/issues/1/comments") in calls
        assert all(m != "PATCH" for m, _ in calls)


class TestLaunchdAssets:
    def test_plist_template_is_valid_xml_with_expected_keys(self) -> None:
        raw = (ROOT / "ops" / "mac-mini" / "com.afinar.live-smoke.plist.template").read_text(
            encoding="utf-8"
        )
        rendered = (
            raw.replace("__SMOKE_USER__", "afinar-smoke")
            .replace("__PYTHON_BIN__", "/opt/homebrew/bin/python3")
            .replace("__WORKER_SCRIPT__", "/Users/afinar-smoke/bin/live_smoke_worker.py")
            .replace("__GITHUB_REPO__", "vigneshm1995personal/afinar")
            .replace("__KEYED_ROOT__", "/Users/afinar-smoke/keyed-workspace")
            .replace("__STATE_DIR__", "/Users/afinar-smoke/.local/state/afinar-live-smoke")
            .replace("__TOKEN_FILE__", "/Users/afinar-smoke/.config/afinar-live-smoke/github_token")
            .replace("__SMOKE_HOME__", "/Users/afinar-smoke")
            .replace("__LOG_DIR__", "/Users/afinar-smoke/logs")
        )
        plist = plistlib.loads(rendered.encode("utf-8"))
        assert plist["Label"] == "com.afinar.live-smoke"
        assert plist["UserName"] == "afinar-smoke"
        assert plist["StartInterval"] == 600
        assert plist["LowPriorityIO"] is True
        assert plist["ProcessType"] == "Background"
        assert "--keyed-root" in plist["ProgramArguments"]


def _write_files(root: Path, *names: str) -> None:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")


class TestRunEnvironment:
    def _env(
        self, tmp_path: Path, *, probe: list[bool] | None = None
    ) -> tuple[lsw.RunEnvironment, list[int]]:
        builds: list[int] = []
        probes = iter(probe or [])

        def build() -> None:
            builds.append(1)
            _write_files(tmp_path / "checkout", "src/a.py")
            _write_files(tmp_path / "venv", "lib/pytest/__init__.py", "lib/pytest/__main__.py")

        def run_probe() -> str | None:
            return None if next(probes, True) else "No module named pytest"

        env = lsw.RunEnvironment(
            roots=(tmp_path / "checkout", tmp_path / "venv"), build=build, probe=run_probe
        )
        return env, builds

    def test_builds_once_while_intact(self, tmp_path: Path) -> None:
        env, builds = self._env(tmp_path)
        env.ensure()
        env.ensure()
        assert len(builds) == 1
        assert env.rebuilds == 0

    @pytest.mark.parametrize("victim", ["venv/lib/pytest/__main__.py", "checkout/src/a.py"])
    def test_rebuilds_when_any_file_disappears(self, tmp_path: Path, victim: str) -> None:
        env, builds = self._env(tmp_path)
        env.ensure()
        (tmp_path / victim).unlink()
        assert env.damaged()
        env.ensure()
        assert (tmp_path / victim).is_file()
        assert len(builds) == 2
        assert env.rebuilds == 1

    def test_ignores_bytecode_churn(self, tmp_path: Path) -> None:
        env, builds = self._env(tmp_path)
        _write_files(tmp_path / "venv", "lib/__pycache__/x.pyc")
        env.ensure()
        _write_files(tmp_path / "venv", "lib/__pycache__/y.pyc")
        (tmp_path / "venv/lib/__pycache__/y.pyc").unlink()
        env.ensure()
        assert len(builds) == 1

    def test_rebuilds_once_when_the_probe_fails(self, tmp_path: Path) -> None:
        env, builds = self._env(tmp_path, probe=[False, True])
        env.ensure()
        assert len(builds) == 2

    def test_gives_up_with_a_clear_error(self, tmp_path: Path) -> None:
        env, _builds = self._env(tmp_path, probe=[False, False])
        with pytest.raises(lsw.EnvironmentNotReadyError, match="No module named pytest"):
            env.ensure()


class TestGuardedRunner:
    def _guarded(
        self, tmp_path: Path, outcomes: list[tuple[bool, bool]]
    ) -> tuple[Any, list[str], lsw.RunEnvironment]:
        """Each outcome is (passed, a file vanishes during the attempt)."""
        calls: list[str] = []
        steps = iter(outcomes)

        def build() -> None:
            _write_files(tmp_path / "venv", "pytest.py")

        env = lsw.RunEnvironment(roots=(tmp_path / "venv",), build=build, probe=lambda: None)

        def runner(harness: str) -> tuple[bool, float, str]:
            calls.append(harness)
            passed, vanish = next(steps)
            if vanish:
                (tmp_path / "venv" / "pytest.py").unlink()
            return passed, 1.0, "tail"

        return lsw.guard_runner(runner, env), calls, env

    def test_mid_run_damage_does_not_cost_an_attempt(self, tmp_path: Path) -> None:
        run, calls, env = self._guarded(tmp_path, [(False, True), (True, False)])
        res = lsw.run_harness_with_retry("codex", runner=run, max_retries=0)
        assert res.passed is True
        assert res.attempts == 1
        assert calls == ["codex", "codex"]
        assert env.rebuilds == 1

    def test_real_failure_is_not_rerun(self, tmp_path: Path) -> None:
        run, calls, _env = self._guarded(tmp_path, [(False, False)])
        assert run("codex")[0] is False
        assert calls == ["codex"]

    def test_repeated_damage_is_an_environment_error(self, tmp_path: Path) -> None:
        run, _calls, _env = self._guarded(tmp_path, [(False, True), (False, True)])
        with pytest.raises(lsw.EnvironmentNotReadyError, match="pytest.py"):
            run("codex")


class TestSelfHealEndToEnd:
    def _execute(self, tmp_path: Path, gh: Any) -> lsw.SmokeOutcome:
        return lsw.execute_target(
            lsw.CandidateTarget(
                sha="5555555555555555", pr_number=None, pr_url=None, branch=None, author=None
            ),
            repo="o/r",
            repo_url="https://example.invalid/r.git",
            state_dir=tmp_path / "state",
            keyed_root=tmp_path,
            harnesses=("claude", "codex"),
            cache=lsw.SmokeCache(tmp_path / "cache.json"),
            gh=gh,
        )

    def test_purge_between_harnesses_is_rebuilt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Replays the 0.11.0 failure: files of the run vanish before the codex leg."""
        runs: list[str] = []

        def runner_factory(*, worktree_dir: Path, venv_python: Path, **_kwargs: Any) -> Any:
            def run(harness: str) -> tuple[bool, float, str]:
                runs.append(harness)
                intact = venv_python.is_file() and (worktree_dir / "pyproject.toml").is_file()
                if harness == "claude":
                    venv_python.unlink()
                    (worktree_dir / "pyproject.toml").unlink()
                return intact, 1.0, "No module named pytest"

            return run

        monkeypatch.setattr(
            lsw, "prepare_clean_checkout", lambda *, dest_dir, **_k: _make_sample_repo(dest_dir)
        )
        monkeypatch.setattr(
            lsw,
            "install_checkout_venv",
            lambda _tree, venv, **_k: _fake_cli(venv / "bin", "python", "exit 0"),
        )
        monkeypatch.setattr(lsw, "make_pytest_harness_runner", runner_factory)
        monkeypatch.setattr(lsw, "check_agent_clis", lambda _names: {})
        out = self._execute(tmp_path, None)
        assert out.passed is True
        assert runs == ["claude", "codex"]
        assert out.env_rebuilds == 1
        assert "rebuilt 1x" in lsw.format_pr_comment(out)

    def test_environment_problem_is_an_error_not_a_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            lsw, "prepare_clean_checkout", lambda *, dest_dir, **_k: _make_sample_repo(dest_dir)
        )

        def no_cli(_names: Any) -> dict[str, str]:
            raise lsw.EnvironmentNotReadyError("codex CLI not found")

        monkeypatch.setattr(lsw, "check_agent_clis", no_cli)
        out = self._execute(tmp_path, None)
        assert out.status_state == "error"
        assert out.status_description == "ERROR: environment not ready: codex CLI not found"


class TestAgentCliCheck:
    def test_reports_versions(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _fake_cli(tmp_path / "bin", "codex", "echo codex-cli 1.2.3")
        _fake_cli(tmp_path / "bin", "cursor-agent", "echo 2026.12.29-abc")
        monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
        monkeypatch.setenv("HOME", str(tmp_path))
        assert lsw.check_agent_clis(("cursor-agent", "codex")) == {
            "cursor-agent": "2026.12.29-abc",
            "codex": "codex-cli 1.2.3",
        }

    @pytest.mark.parametrize("body", ["exit 3", None])
    def test_missing_or_broken_cli_is_an_environment_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str | None
    ) -> None:
        if body is not None:
            _fake_cli(tmp_path / "bin", "claude", body)
        monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
        monkeypatch.setenv("HOME", str(tmp_path))
        with pytest.raises(lsw.EnvironmentNotReadyError, match="claude"):
            lsw.check_agent_clis(("claude",))
