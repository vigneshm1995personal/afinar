#!/usr/bin/env python3
"""Pull-based Mac mini live 3-harness smoke worker (Phase 2 autonomous release).

Polls GitHub for the open `release/next` PR (and optionally PRs carrying a
configured trigger label), verifies trust boundaries (same-repo head, allowed
author, green CI check), checks a content-hash cache over `src/`, `shim/`,
`web/`, smoke tests, and dependency blocks, runs the live 3-harness smoke
(`cursor-agent`, `claude`, `codex`) in a clean checkout with 1x flake retry,
and posts the `live-smoke/mac-mini` commit status.

Designed to run under a dedicated macOS user (`afinar-smoke`) via `launchd`
with a least-privilege fine-grained GitHub token (`statuses:write` on this
repo only). Never prints secrets.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import fcntl
import functools
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

STATUS_CONTEXT = "live-smoke/mac-mini"
DEFAULT_REPO = "vigneshm1995personal/afinar"
DEFAULT_RELEASE_BRANCH = "release/next"
DEFAULT_ALLOWED_AUTHORS: tuple[str, ...] = ("github-actions[bot]", "vigneshm1995personal")
DEFAULT_REQUIRED_CHECK = "all-gates"
DEFAULT_HARNESSES: tuple[str, ...] = ("cursor-agent", "claude", "codex")
DEFAULT_CACHE_TTL_HOURS = 168
DEFAULT_MAX_RETRIES = 1
DEFAULT_HARNESS_TIMEOUT_SEC = 1800
DEFAULT_KEYCHAIN_SERVICE = "afinar-live-smoke-github-token"
GITHUB_API_BASE = "https://api.github.com"
DESCRIPTION_MAX_LEN = 140
COMMENT_MARKER = "<!-- afinar-live-smoke -->"
WORK_DIR_NAME = "work"
MAX_RETRIES_LIMIT = 3
STALE_RUN_SEC = 24 * 3600  # live runs touch their dir per harness, at most 2 h apart
COMMENT_TAIL_CHARS = 2000
ATTEMPT_LABEL_CHARS = 20
# Last codex release the live smoke ran on. Not a fix for openai/codex#53537: no release has one.
TESTED_CODEX_VERSION = "0.180.0"
AGENT_CLI_NAMES: dict[str, tuple[str, ...]] = {
    "cursor-agent": ("agent", "cursor-agent"),
    "claude": ("claude",),
    "codex": ("codex",),
}

_VERSION_LINE_RE = re.compile(r'^__version__\s*=\s*["\'][^"\']+["\']\s*$', re.MULTILINE)
_SHIM_AFINAR_PIN_RE = re.compile(r"^afinar\s*([<>=!~].*)?$", re.IGNORECASE)
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_SKIP_DIR_NAMES = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
        "dist",
        ".vite",
        "coverage",
        ".git",
    }
)
_SKIP_FILE_NAMES = frozenset({".DS_Store"})
_SKIP_SUFFIXES = frozenset({".pyc", ".pyo"})


@dataclass(frozen=True)
class HarnessResult:
    harness: str
    passed: bool
    attempts: int
    duration_s: float
    output_tail: str = ""


@dataclass(frozen=True)
class CacheEntry:
    content_hash: str
    harnesses: list[str]
    source_sha: str
    passed: bool
    results: list[dict[str, Any]]
    recorded_at: str


@dataclass(frozen=True)
class CandidateTarget:
    sha: str
    pr_number: int | None
    pr_url: str | None
    branch: str | None
    author: str | None
    base_sha: str | None = None


@dataclass(frozen=True)
class SmokeOutcome:
    sha: str
    pr_number: int | None
    content_hash: str
    cached: bool
    passed: bool
    results: list[HarnessResult]
    status_state: str
    status_description: str
    target_url: str | None = None
    cli_versions: dict[str, str] = dataclasses.field(default_factory=dict)
    env_rebuilds: int = 0


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _truncate(text: str, limit: int = DESCRIPTION_MAX_LEN) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def load_github_token(
    *,
    token_file: Path | None = None,
    keychain_service: str = DEFAULT_KEYCHAIN_SERVICE,
    env: dict[str, str] | None = None,
) -> str | None:
    """Load the least-privilege GitHub token from a 0600 file, env, or macOS Keychain.

    Raises PermissionError if `token_file` exists with permissions broader than 0600.
    """
    source_env = os.environ if env is None else env

    if token_file is not None and token_file.exists():
        mode = stat.S_IMODE(token_file.stat().st_mode)
        if mode & 0o077:
            raise PermissionError(
                f"Refusing to read token file {token_file} with mode {oct(mode)}; "
                "run `chmod 600` on it first."
            )
        token = token_file.read_text(encoding="utf-8").strip()
        if token:
            return token

    env_token = (source_env.get("AFINAR_SMOKE_GITHUB_TOKEN") or "").strip()
    if env_token:
        return env_token

    if sys.platform == "darwin" and keychain_service:
        security_bin = shutil.which("security")
        if security_bin:
            # S603: fixed argv querying macOS Keychain for the configured service name.
            proc = subprocess.run(  # noqa: S603
                [security_bin, "find-generic-password", "-s", keychain_service, "-w"],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()

    return None


class WorkerLock:
    """Non-blocking global flock preventing concurrent live smoke runs."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fd: int | None = None
        self.acquired = False

    def __enter__(self) -> WorkerLock:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            self.acquired = False
            return self
        self._fd = fd
        self.acquired = True
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        payload = json.dumps(
            {"pid": os.getpid(), "started_at": _utc_now().isoformat()},
            sort_keys=True,
        )
        os.write(fd, (payload + "\n").encode("utf-8"))
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None
                self.acquired = False


def _iter_tree_files(root: Path, rel_root: Path) -> list[Path]:
    target = root / rel_root
    if not target.is_dir():
        return []
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES)
        for name in sorted(filenames):
            if name in _SKIP_FILE_NAMES:
                continue
            path = Path(dirpath) / name
            if path.suffix in _SKIP_SUFFIXES or path.is_symlink():
                continue
            if path.is_file():
                files.append(path)
    return files


_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{12,}"),
    re.compile(r"(?i)((?:API_KEY|TOKEN|SECRET|PASSWORD)\s*[=:]\s*)[^\s\"']{8,}"),
)


def _extract_workspace_secrets(keyed_root: Path | None) -> list[str]:
    if keyed_root is None:
        return []
    secrets: list[str] = []
    keys_file = keyed_root / ".afinar" / "keys"
    if not keys_file.is_file():
        return []
    try:
        text = keys_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        for sep in ("=", ":"):
            if sep in stripped:
                val = stripped.split(sep, 1)[1].strip().strip("\"'")
                if len(val) >= 8:
                    secrets.append(val)
                break
    return secrets


def redact_output(
    text: str,
    *,
    extra_secrets: Sequence[str] = (),
    keyed_root: Path | None = None,
) -> str:
    """Scrub API keys, tokens, home/keyed-root paths, and code fences for public PR comments."""
    cleaned = text
    all_secrets = list(extra_secrets) + _extract_workspace_secrets(keyed_root)
    for secret in all_secrets:
        if secret and len(secret) >= 8:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    for pat in _SECRET_PATTERNS:
        if pat.groups:
            cleaned = pat.sub(r"\1[REDACTED]", cleaned)
        else:
            cleaned = pat.sub("[REDACTED]", cleaned)
    if keyed_root is not None:
        cleaned = cleaned.replace(str(keyed_root), "<keyed-root>")
    cleaned = cleaned.replace(str(Path.home()), "<home>")
    cleaned = cleaned.replace("```", "` ` `")
    return cleaned


def _sanitized_child_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    for key in list(env):
        if key in (
            "AFINAR_SMOKE_GITHUB_TOKEN",
            "AFINAR_SMOKE_WEBHOOK_KEY",
            "AFINAR_SMOKE_WEBHOOK_URL",
            "GH_TOKEN",
            "GITHUB_TOKEN",
        ) or key.startswith("GROK_BOT_WEBHOOK_"):
            env.pop(key, None)
    return env


def _normalized_deps_json(pyproject_path: Path, *, normalize_afinar_pin: bool = False) -> str:
    if not pyproject_path.is_file():
        return "{}"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = data.get("project", {})
    deps = list(project.get("dependencies", []))
    if normalize_afinar_pin:
        deps = ["afinar" if _SHIM_AFINAR_PIN_RE.match(d.strip()) else d.strip() for d in deps]
    pytest_opts = data.get("tool", {}).get("pytest", {}).get("ini_options", {})
    summary = {
        "build-system": data.get("build-system", {}),
        "requires-python": project.get("requires-python", ""),
        "dependencies": sorted(deps),
        "optional-dependencies": {
            k: sorted(v) for k, v in sorted(project.get("optional-dependencies", {}).items())
        },
        "scripts": dict(sorted(project.get("scripts", {}).items())),
        "entry-points": {
            k: dict(sorted(v.items()))
            for k, v in sorted(project.get("entry-points", {}).items())
            if isinstance(v, dict)
        },
        "pytest-ini-options": pytest_opts,
    }
    return json.dumps(summary, sort_keys=True, separators=(",", ":"))


def compute_content_hash(repo_dir: Path) -> str:
    """Compute a deterministic SHA-256 over runtime code, web UI, skills, smoke tests, and deps.

    Excludes docs, CHANGELOG, and version-only bumps (`__version__` literal in
    `src/afinar/__init__.py`, `version` in `pyproject.toml`, and the shim's
    `afinar>=X.Y.Z,<1` pin) so docs-only or version-only rebases reuse cached
    passing smoke runs.
    """
    hasher = hashlib.sha256()

    def feed(label: str, data: bytes) -> None:
        hasher.update(label.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(str(len(data)).encode("ascii"))
        hasher.update(b"\0")
        hasher.update(data)
        hasher.update(b"\n")

    for tree in (Path("src"), Path("web"), Path("skills")):
        for path in _iter_tree_files(repo_dir, tree):
            rel = path.relative_to(repo_dir).as_posix()
            raw = path.read_bytes()
            if rel == "src/afinar/__init__.py":
                text = raw.decode("utf-8")
                text = _VERSION_LINE_RE.sub('__version__ = "<normalized>"', text)
                raw = text.encode("utf-8")
            feed(f"file:{rel}", raw)

    shim_root = repo_dir / "shim"
    if shim_root.is_dir():
        for pkg_dir in sorted(p for p in shim_root.iterdir() if p.is_dir()):
            rel_src = pkg_dir.relative_to(repo_dir) / "src"
            for path in _iter_tree_files(repo_dir, rel_src):
                rel = path.relative_to(repo_dir).as_posix()
                feed(f"file:{rel}", path.read_bytes())
            shim_pyproject = pkg_dir / "pyproject.toml"
            if shim_pyproject.is_file():
                rel_py = shim_pyproject.relative_to(repo_dir).as_posix()
                feed(
                    f"deps:{rel_py}",
                    _normalized_deps_json(shim_pyproject, normalize_afinar_pin=True).encode(
                        "utf-8"
                    ),
                )

    for single in (
        "tests/conftest.py",
        "tests/integration/test_live_smoke.py",
        "tests/integration/_live.py",
        "tests/integration/_support.py",
    ):
        path = repo_dir / single
        if path.is_file():
            feed(f"file:{single}", path.read_bytes())

    feed("deps:pyproject.toml", _normalized_deps_json(repo_dir / "pyproject.toml").encode("utf-8"))
    return hasher.hexdigest()


class SmokeCache:
    """Disk-backed content-hash cache of passing live smoke runs."""

    def __init__(self, cache_path: Path) -> None:
        self.cache_path = cache_path

    @staticmethod
    def _key(content_hash: str, harnesses: Sequence[str]) -> str:
        return f"{content_hash}:{','.join(harnesses)}"

    def _load_all(self) -> dict[str, dict[str, Any]]:
        if not self.cache_path.is_file():
            return {}
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def lookup(
        self,
        content_hash: str,
        harnesses: Sequence[str],
        *,
        ttl_hours: int = DEFAULT_CACHE_TTL_HOURS,
        now: datetime | None = None,
    ) -> CacheEntry | None:
        records = self._load_all()
        raw = records.get(self._key(content_hash, harnesses))
        if not isinstance(raw, dict) or not raw.get("passed"):
            return None
        try:
            recorded_at = datetime.fromisoformat(str(raw["recorded_at"]))
            if recorded_at.tzinfo is None:
                recorded_at = recorded_at.replace(tzinfo=UTC)
        except (KeyError, ValueError):
            return None
        current = _utc_now() if now is None else now
        if current - recorded_at > timedelta(hours=ttl_hours):
            return None
        return CacheEntry(
            content_hash=str(raw["content_hash"]),
            harnesses=list(raw["harnesses"]),
            source_sha=str(raw["source_sha"]),
            passed=bool(raw["passed"]),
            results=list(raw.get("results", [])),
            recorded_at=str(raw["recorded_at"]),
        )

    def record(
        self,
        *,
        content_hash: str,
        harnesses: Sequence[str],
        source_sha: str,
        results: Sequence[HarnessResult],
        now: datetime | None = None,
    ) -> None:
        if not all(r.passed for r in results):
            return
        records = self._load_all()
        entry = CacheEntry(
            content_hash=content_hash,
            harnesses=list(harnesses),
            source_sha=source_sha,
            passed=True,
            results=[asdict(r) for r in results],
            recorded_at=(_utc_now() if now is None else now).isoformat(),
        )
        records[self._key(content_hash, harnesses)] = asdict(entry)
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.cache_path.with_suffix(".tmp")
        fd = os.open(tmp_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(records, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp_path, self.cache_path)


class GitHubClient:
    """Minimal stdlib GitHub REST API client (strictly pinned to api.github.com)."""

    def __init__(self, token: str | None, *, api_base: str = GITHUB_API_BASE) -> None:
        parsed = urllib.parse.urlparse(api_base)
        if parsed.scheme != "https" or parsed.netloc != "api.github.com":
            raise ValueError(f"Unsupported GitHub API base URL: {api_base!r}")
        self._token = token
        self._api_base = api_base.rstrip("/")

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float = 20.0,
    ) -> Any:
        url = f"{self._api_base}/{path.lstrip('/')}"
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "afinar-live-smoke-worker",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        # S310: URL scheme and host validated to https://api.github.com in __init__.
        req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310
        # S310: URL scheme and host validated to https://api.github.com in __init__.
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else None

    def list_open_prs(self, repo: str) -> list[dict[str, Any]]:
        data = self._request("GET", f"/repos/{repo}/pulls?state=open&per_page=100")
        return data if isinstance(data, list) else []

    def get_combined_status(self, repo: str, sha: str) -> dict[str, Any]:
        data = self._request("GET", f"/repos/{repo}/commits/{sha}/status")
        return data if isinstance(data, dict) else {}

    def get_check_runs(self, repo: str, sha: str) -> list[dict[str, Any]]:
        data = self._request("GET", f"/repos/{repo}/commits/{sha}/check-runs?per_page=100")
        if isinstance(data, dict) and isinstance(data.get("check_runs"), list):
            return data["check_runs"]
        return []

    def post_commit_status(
        self,
        repo: str,
        sha: str,
        *,
        state: str,
        description: str,
        context: str = STATUS_CONTEXT,
        target_url: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "state": state,
            "context": context,
            "description": _truncate(description),
        }
        if target_url:
            payload["target_url"] = target_url
        data = self._request("POST", f"/repos/{repo}/statuses/{sha}", payload)
        return data if isinstance(data, dict) else {}

    def get_authenticated_login(self) -> str | None:
        if not self._token:
            return None
        try:
            data = self._request("GET", "/user")
        except urllib.error.HTTPError:
            return None
        login = data.get("login") if isinstance(data, dict) else None
        return str(login) if login else None

    def upsert_pr_comment(
        self,
        repo: str,
        pr_number: int,
        body: str,
        *,
        author_login: str | None = None,
    ) -> str | None:
        """Create or update the worker's summary comment on a PR.

        Only edits comments authored by `author_login` (when known) so external
        users cannot hijack the marker. Returns None if the token lacks comment
        permission (e.g., a least-privilege statuses:write-only token).
        """
        try:
            login = author_login if author_login is not None else self.get_authenticated_login()
            comments = self._request(
                "GET", f"/repos/{repo}/issues/{pr_number}/comments?per_page=100"
            )
            existing_id: int | None = None
            if isinstance(comments, list):
                for item in comments:
                    if not isinstance(item, dict):
                        continue
                    if COMMENT_MARKER not in str(item.get("body", "")):
                        continue
                    comment_user = str((item.get("user") or {}).get("login") or "")
                    if login and comment_user.lower() != login.lower():
                        continue
                    existing_id = int(item["id"])
                    break
            if existing_id is not None:
                updated = self._request(
                    "PATCH",
                    f"/repos/{repo}/issues/comments/{existing_id}",
                    {"body": body},
                )
                return str(updated.get("html_url")) if isinstance(updated, dict) else None
            created = self._request(
                "POST",
                f"/repos/{repo}/issues/{pr_number}/comments",
                {"body": body},
            )
            return str(created.get("html_url")) if isinstance(created, dict) else None
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 404):
                return None
            raise


def select_candidate_prs(
    prs: Sequence[dict[str, Any]],
    *,
    repo: str,
    release_branch: str = DEFAULT_RELEASE_BRANCH,
    trigger_label: str | None = None,
    allowed_authors: Sequence[str] = DEFAULT_ALLOWED_AUTHORS,
) -> list[CandidateTarget]:
    """Filter open PRs to trusted, same-repo release or labeled candidates."""
    allowed = {a.lower() for a in allowed_authors}
    repo_lower = repo.lower()
    candidates: list[CandidateTarget] = []
    for pr in prs:
        head = pr.get("head") or {}
        base = pr.get("base") or {}
        head_repo = (head.get("repo") or {}).get("full_name") or ""
        if head_repo.lower() != repo_lower:
            continue
        if base.get("ref") != "main":
            continue
        author = str((pr.get("user") or {}).get("login") or "")
        if author.lower() not in allowed:
            continue
        branch = str(head.get("ref") or "")
        labels = {str(lbl.get("name") or "") for lbl in pr.get("labels") or []}
        is_release = branch == release_branch
        is_labeled = bool(trigger_label and trigger_label in labels)
        if not (is_release or is_labeled):
            continue
        sha = str(head.get("sha") or "")
        if not _SHA_RE.match(sha):
            continue
        base_sha = str(base.get("sha") or "") or None
        candidates.append(
            CandidateTarget(
                sha=sha,
                pr_number=int(pr["number"]) if pr.get("number") is not None else None,
                pr_url=str(pr.get("html_url") or "") or None,
                branch=branch,
                author=author,
                base_sha=base_sha,
            )
        )
    return candidates


def existing_status_state(
    combined_status: dict[str, Any], context: str = STATUS_CONTEXT
) -> str | None:
    """Return the latest state for `context` from a GitHub combined status payload."""
    for st in combined_status.get("statuses") or []:
        if isinstance(st, dict) and st.get("context") == context:
            state = st.get("state")
            return str(state) if state else None
    return None


def required_check_passed(
    check_runs: Sequence[dict[str, Any]],
    required_check: str,
    *,
    head_sha: str | None = None,
) -> bool:
    """Return True if the latest GitHub Actions `required_check` run succeeded."""
    matching: list[dict[str, Any]] = []
    for run in check_runs:
        if run.get("name") != required_check:
            continue
        app = run.get("app")
        if isinstance(app, dict) and app.get("slug") and app.get("slug") != "github-actions":
            continue
        if head_sha and run.get("head_sha") and run.get("head_sha") != head_sha:
            continue
        matching.append(run)
    if not matching:
        return False
    latest = max(matching, key=lambda r: int(r.get("id") or 0))
    return latest.get("status") == "completed" and latest.get("conclusion") == "success"


def candidate_gate_ready(
    gh: GitHubClient,
    repo: str,
    cand: CandidateTarget,
    *,
    required_check: str,
    release_branch: str = DEFAULT_RELEASE_BRANCH,
) -> bool:
    """Check whether `required_check` passed on `cand.sha` (with bot release/next fallback).

    Because `release-pr.yml` uses `GITHUB_TOKEN`, GitHub does not automatically
    trigger `gate.yml` on `release/next` pushes. When `cand` is a bot-authored
    `release/next` PR with no `github-actions` check runs on `cand.sha` yet,
    verify that `cand.base_sha` (`main`) passed `required_check` instead.
    """
    if not required_check:
        return True
    head_runs = gh.get_check_runs(repo, cand.sha)
    if required_check_passed(head_runs, required_check, head_sha=cand.sha):
        return True
    has_any_head_actions = any(
        (not isinstance(r.get("app"), dict) or r["app"].get("slug") in (None, "github-actions"))
        and r.get("name") == required_check
        for r in head_runs
    )
    if (
        not has_any_head_actions
        and cand.branch == release_branch
        and (cand.author or "").lower() == "github-actions[bot]"
        and cand.base_sha
    ):
        base_runs = gh.get_check_runs(repo, cand.base_sha)
        return required_check_passed(base_runs, required_check, head_sha=cand.base_sha)
    return False


def format_status_description(
    results: Sequence[HarnessResult],
    *,
    content_hash: str,
    cached: bool,
) -> str:
    short_hash = content_hash[:10]
    if all(r.passed for r in results):
        if cached:
            names = ", ".join(r.harness for r in results)
            return _truncate(f"PASS (cached {short_hash}): {names}")
        parts = [
            f"{r.harness} {int(round(r.duration_s))}s"
            + (f" (try {r.attempts})" if r.attempts > 1 else "")
            for r in results
        ]
        return _truncate(f"PASS: {', '.join(parts)}")
    failed = [f"{r.harness} ({r.attempts} tries)" for r in results if not r.passed]
    passed = [r.harness for r in results if r.passed]
    suffix = f"; pass: {', '.join(passed)}" if passed else ""
    return _truncate(f"FAIL: {', '.join(failed)}{suffix}")


def _environment_lines(outcome: SmokeOutcome) -> list[str]:
    lines: list[str] = []
    if outcome.cli_versions:
        shown = ", ".join(f"{name} `{ver}`" for name, ver in outcome.cli_versions.items())
        lines.append(f"- **Agent CLIs:** {shown}")
    codex = outcome.cli_versions.get("codex")
    if codex and TESTED_CODEX_VERSION not in codex.split():
        lines.append(f"- **Note:** codex differs from the last tested `{TESTED_CODEX_VERSION}`")
    if outcome.env_rebuilds:
        lines.append(f"- **Environment:** rebuilt {outcome.env_rebuilds}x (files went missing)")
    return lines


def format_pr_comment(
    outcome: SmokeOutcome,
    *,
    source_sha: str | None = None,
    keyed_root: Path | None = None,
    extra_secrets: Sequence[str] = (),
) -> str:
    badge = "PASS" if outcome.passed else "FAIL"
    mode = (
        f"cached from `{source_sha[:10]}` (content hash `{outcome.content_hash[:12]}` unchanged)"
        if outcome.cached and source_sha
        else f"fresh 3-harness run (content hash `{outcome.content_hash[:12]}`)"
    )
    lines = [
        COMMENT_MARKER,
        f"### Mac mini live smoke (`{STATUS_CONTEXT}`): **{badge}**",
        "",
        f"- **Commit:** `{outcome.sha[:12]}`",
        f"- **Mode:** {mode}",
        *_environment_lines(outcome),
        "",
        "| Harness | Result | Attempts | Duration |",
        "| --- | --- | ---: | ---: |",
    ]
    for r in outcome.results:
        status = "PASS" if r.passed else "FAIL"
        lines.append(f"| `{r.harness}` | {status} | {r.attempts} | {r.duration_s:.1f}s |")
    failed_tails = [r for r in outcome.results if not r.passed and r.output_tail]
    if failed_tails:
        lines.append("")
        for r in failed_tails:
            redacted = redact_output(
                r.output_tail.strip()[-COMMENT_TAIL_CHARS:],
                extra_secrets=extra_secrets,
                keyed_root=keyed_root,
            )
            lines.append(f"<details><summary>{r.harness} failure tail</summary>\n")
            lines.append("```text")
            lines.append(redacted)
            lines.append("```")
            lines.append("</details>")
    return "\n".join(lines) + "\n"


def _run_cmd(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int | None = None,
) -> subprocess.CompletedProcess[str]:
    # S603: all callers pass explicit executable paths + argument lists, never shell=True.
    return subprocess.run(  # noqa: S603
        list(argv),
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def prepare_clean_checkout(
    *,
    mirror_dir: Path,
    repo_url: str,
    sha: str,
    dest_dir: Path,
) -> None:
    """Fetch `sha` into a bare mirror and export a clean tree via `git archive`."""
    git_bin = shutil.which("git")
    if not git_bin:
        raise RuntimeError("git executable not found in PATH")
    mirror_dir.parent.mkdir(parents=True, exist_ok=True)
    if not (mirror_dir / "HEAD").is_file():
        proc = _run_cmd([git_bin, "clone", "--bare", repo_url, str(mirror_dir)], timeout=300)
        if proc.returncode != 0:
            raise RuntimeError(f"git clone --bare failed: {proc.stderr.strip()}")
    else:
        proc = _run_cmd(
            [git_bin, "--git-dir", str(mirror_dir), "fetch", "origin", "--prune"],
            timeout=180,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git fetch origin failed: {proc.stderr.strip()}")

    # Ensure the exact commit SHA is present even for PR head refs.
    check = _run_cmd(
        [git_bin, "--git-dir", str(mirror_dir), "cat-file", "-e", f"{sha}^{{commit}}"],
        timeout=30,
    )
    if check.returncode != 0:
        fetch_sha = _run_cmd(
            [git_bin, "--git-dir", str(mirror_dir), "fetch", "origin", sha],
            timeout=180,
        )
        if fetch_sha.returncode != 0:
            raise RuntimeError(f"git fetch origin {sha} failed: {fetch_sha.stderr.strip()}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    archive_path = dest_dir.parent / f"{dest_dir.name}.tar"
    try:
        arch = _run_cmd(
            [
                git_bin,
                "--git-dir",
                str(mirror_dir),
                "archive",
                "--format=tar",
                "-o",
                str(archive_path),
                sha,
            ],
            timeout=120,
        )
        if arch.returncode != 0:
            raise RuntimeError(f"git archive {sha} failed: {arch.stderr.strip()}")
        with tarfile.open(archive_path, "r") as tf:
            tf.extractall(dest_dir, filter="data")
    finally:
        if archive_path.exists():
            archive_path.unlink()


def install_checkout_venv(worktree_dir: Path, venv_dir: Path, *, python_spec: str = "3.12") -> Path:
    """Create a fresh venv for the checked-out commit and install `.[dev]`."""
    clean_env = _sanitized_child_env()
    uv_bin = shutil.which("uv")
    if uv_bin:
        proc = _run_cmd(
            [uv_bin, "venv", "--python", python_spec, str(venv_dir)],
            cwd=worktree_dir,
            env=clean_env,
            timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"uv venv failed: {proc.stderr.strip()}")
        venv_python = venv_dir / "bin" / "python"
        inst = _run_cmd(
            [uv_bin, "pip", "install", "--python", str(venv_python), "-e", ".[dev]"],
            cwd=worktree_dir,
            env=clean_env,
            timeout=600,
        )
        if inst.returncode != 0:
            raise RuntimeError(f"uv pip install failed: {inst.stderr.strip()}")
        return venv_python

    proc = _run_cmd(
        [sys.executable, "-m", "venv", str(venv_dir)],
        cwd=worktree_dir,
        env=clean_env,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"python -m venv failed: {proc.stderr.strip()}")
    venv_python = venv_dir / "bin" / "python"
    inst = _run_cmd(
        [str(venv_python), "-m", "pip", "install", "-e", ".[dev]"],
        cwd=worktree_dir,
        env=clean_env,
        timeout=600,
    )
    if inst.returncode != 0:
        raise RuntimeError(f"pip install failed: {inst.stderr.strip()}")
    return venv_python


class EnvironmentNotReadyError(RuntimeError):
    """The smoke environment is broken and one rebuild did not fix it. Says nothing about a PR."""


class RunEnvironment:
    """A checkout + venv that is verified before every use and rebuilt when damaged."""

    def __init__(
        self,
        *,
        roots: Sequence[Path],
        build: Callable[[], None],
        probe: Callable[[], str | None],
    ) -> None:
        self._roots = tuple(roots)
        self._build = build
        self._probe = probe
        self._manifest: frozenset[Path] | None = None
        self._builds = 0

    @property
    def rebuilds(self) -> int:
        return max(0, self._builds - 1)

    def damaged(self) -> list[Path]:
        """Files from the last build that no longer exist."""
        return sorted((self._manifest or frozenset()) - self._files())

    def ensure(self) -> None:
        """Return with a working environment, or raise EnvironmentNotReadyError."""
        problem = self._make() if self._manifest is None else self._problem()
        if problem is not None:
            problem = self._make()
        if problem is not None:
            raise EnvironmentNotReadyError(problem)

    def _files(self) -> frozenset[Path]:
        return frozenset(
            Path(folder, name)
            for root in self._roots
            for folder, _dirs, names in os.walk(root)
            if not folder.endswith("__pycache__")
            for name in names
            if not name.endswith((".pyc", ".pyo"))
        )

    def _problem(self) -> str | None:
        lost = self.damaged()
        return f"{len(lost)} file(s) vanished, first {lost[0]}" if lost else self._probe()

    def _make(self) -> str | None:
        self._builds += 1
        try:
            self._build()
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            return f"build failed: {exc}"
        self._manifest = self._files()
        return self._probe()


def guard_runner(
    runner: Callable[[str], tuple[bool, float, str]], env: RunEnvironment
) -> Callable[[str], tuple[bool, float, str]]:
    """Check `env` before each attempt; redo an attempt whose environment broke under it."""

    def _run(harness: str) -> tuple[bool, float, str]:
        env.ensure()
        result = runner(harness)
        if result[0] or not env.damaged():
            return result
        env.ensure()
        result = runner(harness)
        lost = env.damaged()
        if not result[0] and lost:
            raise EnvironmentNotReadyError(f"files keep vanishing mid-run, first {lost[0]}")
        return result

    return _run


def _agent_cli_path(harness: str) -> str | None:
    """Same lookup order as afinar.harness.bins, so the check covers what the run will use."""
    names = AGENT_CLI_NAMES[harness]
    if harness == "codex" and os.environ.get("CODEX_BIN", "").strip():
        names = (os.environ["CODEX_BIN"].strip(), *names)
    found = next(filter(None, map(shutil.which, names)), None)
    if found or harness == "claude":
        return found
    home_bin = Path.home() / ".local" / "bin"
    return next(filter(None, (shutil.which(name, path=str(home_bin)) for name in names)), None)


def check_agent_clis(harnesses: Sequence[str]) -> dict[str, str]:
    """Return each agent CLI's version; raise when one is missing or cannot start."""
    versions: dict[str, str] = {}
    for harness in harnesses:
        path = _agent_cli_path(harness)
        if path is None:
            raise EnvironmentNotReadyError(f"{harness} CLI not found")
        try:
            proc = _run_cmd([path, "--version"], env=_sanitized_child_env(), timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise EnvironmentNotReadyError(f"{harness} --version: {type(exc).__name__}") from exc
        if proc.returncode != 0:
            raise EnvironmentNotReadyError(f"{harness} --version exited {proc.returncode}")
        versions[harness] = (proc.stdout.strip().splitlines() or ["unknown"])[0][:60]
    return versions


def make_run_environment(
    *,
    tmp_path: Path,
    worktree_dir: Path,
    export_checkout: Callable[[], None] | None,
    python_spec: str,
) -> RunEnvironment:
    """Environment for one run. `export_checkout` is None for a caller-owned checkout."""
    venv_dir = tmp_path / "venv"
    exported = False

    def build() -> None:
        nonlocal exported
        shutil.rmtree(venv_dir, ignore_errors=True)
        if export_checkout is not None and exported:
            shutil.rmtree(worktree_dir, ignore_errors=True)
            export_checkout()
        exported = True
        install_checkout_venv(worktree_dir, venv_dir, python_spec=python_spec)

    def probe() -> str | None:
        python = str(venv_dir / "bin" / "python")
        for args in (["-m", "pytest", "--version"], ["-c", "import afinar.cli"]):
            try:
                proc = _run_cmd(
                    [python, *args], cwd=worktree_dir, env=_sanitized_child_env(), timeout=120
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return f"venv python {' '.join(args)}: {type(exc).__name__}"
            if proc.returncode != 0:
                last_line = (proc.stderr.strip().splitlines() or ["no output"])[-1]
                return f"venv python {' '.join(args)}: {last_line}"
        return None

    roots = (venv_dir,) if export_checkout is None else (worktree_dir, venv_dir)
    return RunEnvironment(roots=roots, build=build, probe=probe)


def run_harness_with_retry(
    harness: str,
    *,
    runner: Callable[[str], tuple[bool, float, str]],
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> HarnessResult:
    """Run one harness, retrying up to `max_retries` times on failure."""
    total_duration = 0.0
    tails: list[str] = []
    tail_chars = COMMENT_TAIL_CHARS // (max_retries + 1) - ATTEMPT_LABEL_CHARS
    attempts = 0
    for attempt in range(1, max_retries + 2):
        attempts = attempt
        passed, duration_s, tail = runner(harness)
        total_duration += duration_s
        tails.append(f"[attempt {attempt}]\n{tail[-tail_chars:]}")
        if passed:
            return HarnessResult(
                harness=harness,
                passed=True,
                attempts=attempts,
                duration_s=total_duration,
                output_tail="",
            )
    return HarnessResult(
        harness=harness,
        passed=False,
        attempts=attempts,
        duration_s=total_duration,
        output_tail="\n".join(tails),
    )


def make_pytest_harness_runner(
    *,
    worktree_dir: Path,
    venv_python: Path,
    keyed_root: Path,
    timeout_sec: int = DEFAULT_HARNESS_TIMEOUT_SEC,
) -> Callable[[str], tuple[bool, float, str]]:
    """Return a callable that executes `test_live_smoke.py` for a single harness."""

    def _run(harness: str) -> tuple[bool, float, str]:
        env = _sanitized_child_env()
        env["AFINAR_LIVE_SMOKE"] = "1"
        env["AFINAR_LIVE_SMOKE_ROOT"] = str(keyed_root)
        env["AFINAR_LIVE_SMOKE_HARNESSES"] = harness
        t0 = time.monotonic()
        try:
            proc = _run_cmd(
                [
                    str(venv_python),
                    "-m",
                    "pytest",
                    "-q",
                    "-m",
                    "integration",
                    "tests/integration/test_live_smoke.py",
                    "-k",
                    f"test_live_harness_end_to_end[{harness}]",
                ],
                cwd=worktree_dir,
                env=env,
                timeout=timeout_sec,
            )
        except subprocess.TimeoutExpired:
            return False, time.monotonic() - t0, f"Timed out after {timeout_sec}s"
        duration = time.monotonic() - t0
        # Redact before any slicing: a cut through a key drops the prefix the patterns match on.
        combined = redact_output((proc.stdout + "\n" + proc.stderr).strip(), keyed_root=keyed_root)
        return proc.returncode == 0, duration, combined[-3000:]

    return _run


def _sweep_stale_runs(work_root: Path) -> None:
    """Delete run dirs left by killed workers; age-gated so a live run is never touched."""
    cutoff = time.time() - STALE_RUN_SEC
    for run_dir in work_root.glob("run-*"):
        with contextlib.suppress(FileNotFoundError):
            if run_dir.lstat().st_mtime < cutoff:
                shutil.rmtree(run_dir, ignore_errors=True)


def execute_target(
    target: CandidateTarget,
    *,
    repo: str,
    repo_url: str,
    state_dir: Path,
    keyed_root: Path,
    harnesses: Sequence[str],
    cache: SmokeCache,
    gh: GitHubClient | None,
    cache_ttl_hours: int = DEFAULT_CACHE_TTL_HOURS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    python_spec: str = "3.12",
    dry_run: bool = False,
    force: bool = False,
    local_checkout: Path | None = None,
    harness_runner_override: Callable[[str], tuple[bool, float, str]] | None = None,
) -> SmokeOutcome:
    """Checkout `target.sha`, consult cache, run 3-harness smoke if needed, and post status."""
    mirror_dir = state_dir / "repo.git"
    # Not $TMPDIR: macOS dirhelper deletes files there with atimes over 3 days old (03:35 daily),
    # and uv-cloned wheels keep the cache's old atimes, so a purge guts the venv mid-run.
    work_root = state_dir / WORK_DIR_NAME
    work_root.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="run-", dir=work_root) as tmp_root:
        tmp_path = Path(tmp_root)
        export_checkout: Callable[[], None] | None = None
        if local_checkout is not None:
            worktree_dir = local_checkout
        else:
            worktree_dir = tmp_path / "checkout"
            export_checkout = functools.partial(
                prepare_clean_checkout,
                mirror_dir=mirror_dir,
                repo_url=repo_url,
                sha=target.sha,
                dest_dir=worktree_dir,
            )
            export_checkout()

        content_hash = compute_content_hash(worktree_dir)
        cached_entry = (
            None if force else cache.lookup(content_hash, harnesses, ttl_hours=cache_ttl_hours)
        )

        if cached_entry is not None:
            results = [HarnessResult(**r) for r in cached_entry.results]
            desc = format_status_description(results, content_hash=content_hash, cached=True)
            outcome = SmokeOutcome(
                sha=target.sha,
                pr_number=target.pr_number,
                content_hash=content_hash,
                cached=True,
                passed=True,
                results=results,
                status_state="success",
                status_description=desc,
                target_url=target.pr_url,
            )
            if not dry_run and gh is not None:
                comment_url = (
                    gh.upsert_pr_comment(
                        repo,
                        target.pr_number,
                        format_pr_comment(outcome, source_sha=cached_entry.source_sha),
                    )
                    if target.pr_number is not None
                    else None
                )
                target_url = comment_url or target.pr_url
                gh.post_commit_status(
                    repo,
                    target.sha,
                    state="success",
                    description=desc,
                    target_url=target_url,
                )
                outcome = dataclasses.replace(outcome, target_url=target_url)
            return outcome

        if not dry_run and gh is not None:
            gh.post_commit_status(
                repo,
                target.sha,
                state="pending",
                description=f"Running live smoke ({', '.join(harnesses)}) on Mac mini…",
                target_url=target.pr_url,
            )

        cli_versions: dict[str, str] = {}
        run_env: RunEnvironment | None = None
        try:
            if harness_runner_override is not None:
                runner = harness_runner_override
            else:
                cli_versions = check_agent_clis(harnesses)
                run_env = make_run_environment(
                    tmp_path=tmp_path,
                    worktree_dir=worktree_dir,
                    export_checkout=export_checkout,
                    python_spec=python_spec,
                )
                runner = guard_runner(
                    make_pytest_harness_runner(
                        worktree_dir=worktree_dir,
                        venv_python=tmp_path / "venv" / "bin" / "python",
                        keyed_root=keyed_root,
                    ),
                    run_env,
                )

            results = []
            for h in harnesses:
                os.utime(tmp_path)  # mark the run live for _sweep_stale_runs
                results.append(run_harness_with_retry(h, runner=runner, max_retries=max_retries))
        # BLE001: catch install/harness error so status transitions to error instead of pending.
        except Exception as exc:  # noqa: BLE001
            kind = (
                "environment not ready"
                if isinstance(exc, EnvironmentNotReadyError)
                else type(exc).__name__
            )
            err_msg = redact_output(f"{kind}: {exc}", keyed_root=keyed_root)
            err_desc = _truncate(f"ERROR: {err_msg}")
            if not dry_run and gh is not None:
                with contextlib.suppress(urllib.error.URLError):
                    gh.post_commit_status(
                        repo,
                        target.sha,
                        state="error",
                        description=err_desc,
                        target_url=target.pr_url,
                    )
            return SmokeOutcome(
                sha=target.sha,
                pr_number=target.pr_number,
                content_hash=content_hash,
                cached=False,
                passed=False,
                results=[],
                status_state="error",
                status_description=err_desc,
                target_url=target.pr_url,
            )

        passed = all(r.passed for r in results)
        if passed:
            cache.record(
                content_hash=content_hash,
                harnesses=harnesses,
                source_sha=target.sha,
                results=results,
            )
        state = "success" if passed else "failure"
        desc = format_status_description(results, content_hash=content_hash, cached=False)
        outcome = SmokeOutcome(
            sha=target.sha,
            pr_number=target.pr_number,
            content_hash=content_hash,
            cached=False,
            passed=passed,
            results=results,
            status_state=state,
            status_description=desc,
            target_url=target.pr_url,
            cli_versions=cli_versions,
            env_rebuilds=run_env.rebuilds if run_env else 0,
        )
        if not dry_run and gh is not None:
            comment_url = (
                gh.upsert_pr_comment(
                    repo,
                    target.pr_number,
                    format_pr_comment(outcome, keyed_root=keyed_root),
                )
                if target.pr_number is not None
                else None
            )
            target_url = comment_url or target.pr_url
            gh.post_commit_status(
                repo,
                target.sha,
                state=state,
                description=desc,
                target_url=target_url,
            )
            outcome = dataclasses.replace(outcome, target_url=target_url)
        return outcome


def notify_webhook(
    *,
    status: str,
    summary: str,
    env: dict[str, str] | None = None,
) -> bool:
    """Optionally ping the configured afinar webhook (never prints keys)."""
    source = os.environ if env is None else env
    url = (
        source.get("AFINAR_SMOKE_WEBHOOK_URL") or source.get("GROK_BOT_WEBHOOK_URL_AFINAR") or ""
    ).strip()
    key = (
        source.get("AFINAR_SMOKE_WEBHOOK_KEY") or source.get("GROK_BOT_WEBHOOK_KEY_AFINAR") or ""
    ).strip()
    if not url or not key:
        return False
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        return False
    # S310: HTTPS scheme verified above.
    req = urllib.request.Request(  # noqa: S310
        url,
        data=json.dumps({"status": status, "summary": summary}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "afinar-live-smoke-worker",
        },
        method="POST",
    )
    try:
        # S310: HTTPS scheme verified above.
        with urllib.request.urlopen(req, timeout=15.0):  # noqa: S310
            return True
    except urllib.error.URLError:
        return False


def build_parser() -> argparse.ArgumentParser:
    default_state = Path.home() / ".local" / "state" / "afinar-live-smoke"
    default_token_file = Path.home() / ".config" / "afinar-live-smoke" / "github_token"
    parser = argparse.ArgumentParser(
        description="Mac mini launchd pull worker for live 3-harness afinar smoke."
    )
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/repo")
    parser.add_argument("--release-branch", default=DEFAULT_RELEASE_BRANCH)
    parser.add_argument("--label", default=None, help="Optional PR label that also triggers smoke")
    parser.add_argument(
        "--allowed-authors",
        default=",".join(DEFAULT_ALLOWED_AUTHORS),
        help="Comma-separated GitHub logins trusted to trigger smoke",
    )
    parser.add_argument(
        "--require-check",
        default=DEFAULT_REQUIRED_CHECK,
        help="GitHub check run name that must succeed before smoking (empty to disable)",
    )
    parser.add_argument("--no-require-check", action="store_true")
    parser.add_argument("--sha", default=None, help="Run directly against a specific commit SHA")
    parser.add_argument("--pr-number", type=int, default=None, help="Optional PR number with --sha")
    parser.add_argument(
        "--local-checkout",
        type=Path,
        default=None,
        help=(
            "Use an existing local checkout directory instead of fetching from GitHub "
            "(testing only)"
        ),
    )
    parser.add_argument(
        "--keyed-root",
        type=Path,
        required=True,
        help="Path to the keyed afinar workspace (AFINAR_LIVE_SMOKE_ROOT)",
    )
    parser.add_argument("--state-dir", type=Path, default=default_state)
    parser.add_argument("--lock-file", type=Path, default=None)
    parser.add_argument("--token-file", type=Path, default=default_token_file)
    parser.add_argument("--keychain-service", default=DEFAULT_KEYCHAIN_SERVICE)
    parser.add_argument("--harnesses", default=",".join(DEFAULT_HARNESSES))
    parser.add_argument("--cache-ttl-hours", type=int, default=DEFAULT_CACHE_TTL_HOURS)
    parser.add_argument(
        "--max-retries",
        type=int,
        choices=range(MAX_RETRIES_LIMIT + 1),
        default=DEFAULT_MAX_RETRIES,
    )
    parser.add_argument("--python", dest="python_spec", default="3.12")
    parser.add_argument("--force", action="store_true", help="Ignore existing status & cache")
    parser.add_argument(
        "--dry-run", action="store_true", help="Run checks without posting to GitHub"
    )
    parser.add_argument("--json", dest="as_json", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.keyed_root.is_dir():
        print(f"error: keyed workspace directory not found: {args.keyed_root}", file=sys.stderr)
        return 2

    harnesses = [h.strip() for h in args.harnesses.split(",") if h.strip()]
    allowed_authors = [a.strip() for a in args.allowed_authors.split(",") if a.strip()]
    lock_path = args.lock_file or (args.state_dir / "worker.lock")

    with WorkerLock(lock_path) as lock:
        if not lock.acquired:
            msg = {"skipped": True, "reason": f"lock busy: {lock_path}"}
            print(json.dumps(msg) if args.as_json else f"skip: {msg['reason']}")
            return 0

        work_root = args.state_dir / WORK_DIR_NAME
        if work_root.is_symlink():
            print(f"error: work directory must not be a symlink: {work_root}", file=sys.stderr)
            return 2
        _sweep_stale_runs(work_root)

        token = load_github_token(
            token_file=args.token_file,
            keychain_service=args.keychain_service,
        )
        if not token and not args.dry_run:
            print(
                "error: no GitHub token found (checked token file, AFINAR_SMOKE_GITHUB_TOKEN, "
                "and macOS Keychain); pass --dry-run to test without posting status",
                file=sys.stderr,
            )
            return 2

        gh = GitHubClient(token) if token else None
        cache = SmokeCache(args.state_dir / "cache.json")
        repo_url = f"https://github.com/{args.repo}.git"

        targets: list[CandidateTarget] = []
        if args.sha:
            if not _SHA_RE.match(args.sha):
                print(f"error: invalid commit SHA: {args.sha!r}", file=sys.stderr)
                return 2
            targets.append(
                CandidateTarget(
                    sha=args.sha,
                    pr_number=args.pr_number,
                    pr_url=(
                        f"https://github.com/{args.repo}/pull/{args.pr_number}"
                        if args.pr_number
                        else f"https://github.com/{args.repo}/commit/{args.sha}"
                    ),
                    branch=None,
                    author=None,
                )
            )
        else:
            if gh is None:
                gh = GitHubClient(None)
            prs = gh.list_open_prs(args.repo)
            candidates = select_candidate_prs(
                prs,
                repo=args.repo,
                release_branch=args.release_branch,
                trigger_label=args.label,
                allowed_authors=allowed_authors,
            )
            require_check = "" if args.no_require_check else args.require_check
            for cand in candidates:
                if not args.force:
                    combined = gh.get_combined_status(args.repo, cand.sha)
                    prior = existing_status_state(combined)
                    if prior in ("success", "failure", "error"):
                        continue
                if require_check and not candidate_gate_ready(
                    gh,
                    args.repo,
                    cand,
                    required_check=require_check,
                    release_branch=args.release_branch,
                ):
                    continue
                targets.append(cand)

        outcomes: list[SmokeOutcome] = []
        for target in targets:
            try:
                outcome = execute_target(
                    target,
                    repo=args.repo,
                    repo_url=repo_url,
                    state_dir=args.state_dir,
                    keyed_root=args.keyed_root,
                    harnesses=harnesses,
                    cache=cache,
                    gh=gh,
                    cache_ttl_hours=args.cache_ttl_hours,
                    max_retries=args.max_retries,
                    python_spec=args.python_spec,
                    dry_run=args.dry_run,
                    force=args.force,
                    local_checkout=args.local_checkout,
                )
            # BLE001: isolate per-target errors so remaining targets still run and update status.
            except Exception as exc:  # noqa: BLE001
                err_desc = _truncate(
                    "ERROR: "
                    + redact_output(f"{type(exc).__name__}: {exc}", keyed_root=args.keyed_root)
                )
                if not args.dry_run and gh is not None:
                    with contextlib.suppress(urllib.error.URLError):
                        gh.post_commit_status(
                            args.repo,
                            target.sha,
                            state="error",
                            description=err_desc,
                            target_url=target.pr_url,
                        )
                outcome = SmokeOutcome(
                    sha=target.sha,
                    pr_number=target.pr_number,
                    content_hash="",
                    cached=False,
                    passed=False,
                    results=[],
                    status_state="error",
                    status_description=err_desc,
                    target_url=target.pr_url,
                )
            outcomes.append(outcome)
            if not args.dry_run:
                notify_webhook(
                    status="done" if outcome.passed else "blocked",
                    summary=f"{STATUS_CONTEXT} {outcome.sha[:10]}: {outcome.status_description}",
                )

        if args.as_json:
            print(json.dumps([asdict(o) for o in outcomes], indent=2))
        elif not outcomes:
            print("idle: no eligible commits need live smoke")
        else:
            for o in outcomes:
                print(f"{o.sha[:12]} [{o.status_state}] {o.status_description}")

        return 0 if all(o.passed for o in outcomes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
