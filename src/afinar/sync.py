"""Sync skills from a git repo into local agent skills directories.

Optional add-on for the OSS CLI (no Afinar AI account). Clones a repo, copies
its ``skills/<name>/`` folders into the Cursor / Codex / Claude skills roots
(only the skill dirs it manages — unmanaged skills are never deleted).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

from afinar.compat_env import env_override
from afinar.deploy import adapters, latest_check_passed
from afinar.errors import AfinarError
from afinar.ingest import ingest_skill
from afinar.launchd import (
    Runner,
    afinar_binary,
    launch_agents_dir,
    migrate_legacy_agent,
    write_launch_agent,
)
from afinar.pack import copy_skill_pack

DEFAULT_TARGETS = ("cursor", "codex", "claude")
SYNC_STATE_FILE = ".skillgate-sync.json"
LAUNCH_AGENT_LABEL = "com.afinar.sync"


def target_roots() -> dict[str, Path]:
    """Resolved skills root per target id."""
    return {adapter.id: adapter.skills_root() for adapter in adapters()}


def default_targets() -> list[str]:
    return list(DEFAULT_TARGETS)


def normalize_targets(targets: list[str] | tuple[str, ...]) -> list[str]:
    known = set(target_roots())
    out: list[str] = []
    for target in targets:
        key = (target or "").strip().lower()
        if key in known and key not in out:
            out.append(key)
    return out


def _validate_repo_url(repo_url: str) -> str:
    url = (repo_url or "").strip()
    if not url:
        raise AfinarError("A git repo URL is required.")
    if url.startswith("-"):
        raise AfinarError("Invalid git repo URL.")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme and parsed.scheme not in {"http", "https", "ssh", "git", "file"}:
        raise AfinarError("Invalid git repo URL.")
    if parsed.scheme == "ext" or url.lower().startswith("ext::"):
        raise AfinarError("Invalid git repo URL.")
    if re.match(r"^[a-z][a-z0-9+.-]*::", url, re.IGNORECASE):
        raise AfinarError("Invalid git repo URL.")
    if re.search(r"[\x00-\x1f\x7f]", url):
        raise AfinarError("Invalid git repo URL.")
    return url


def _redact_repo_url(repo_url: str) -> str:
    parsed = urllib.parse.urlparse(repo_url)
    if not parsed.username and not parsed.password:
        return repo_url
    host = parsed.hostname or ""
    netloc = host
    if parsed.port:
        netloc = f"{host}:{parsed.port}"
    return urllib.parse.urlunparse(
        (parsed.scheme, netloc, parsed.path or "", parsed.params, parsed.query, parsed.fragment)
    )


def _redact_credentials(text: str) -> str:
    """Remove user:pass@ fragments from git output."""
    return re.sub(r"://[^/@\s]+@", "://", text)


def _clone(repo_url: str, work: Path) -> None:
    validated = _validate_repo_url(repo_url)
    proc = subprocess.run(  # noqa: S603 - validated repo URL passed after --
        ["git", "clone", "--depth", "1", "--", validated, str(work)],  # noqa: S607 - git resolved from PATH by design
        capture_output=True,
        text=True,
        timeout=300,
    )
    if proc.returncode != 0:
        hint = _redact(_redact_credentials(proc.stderr))
        safe = _redact_repo_url(validated)
        raise AfinarError(f"Could not clone the skills repo: {safe}", hint=hint or None)


def _redact(stderr: str) -> str:
    lines = [line for line in stderr.splitlines() if line.strip() and "fatal:" not in line]
    return "\n".join(lines[-5:]).strip()


def _reject_symlinks(skill_dir: Path) -> None:
    """Refuse to sync a skill that contains symlinks (a cloned repo is untrusted)."""
    if skill_dir.is_symlink():
        raise AfinarError(
            f"Skill '{skill_dir.name}' is a symlink. Symlinks are not allowed in synced skills."
        )
    for root, dirs, files in os.walk(skill_dir, followlinks=False):
        for name in dirs + files:
            entry = Path(root) / name
            if entry.is_symlink():
                rel = entry.relative_to(skill_dir)
                raise AfinarError(
                    f"Skill '{skill_dir.name}' contains a symlink ({rel.as_posix()}). "
                    "Symlinks are not allowed in synced skills."
                )


def _skill_names(repo_root: Path, path_prefix: str) -> list[str]:
    prefix = (path_prefix or "skills").strip().strip("/") or "skills"
    skills_dir = repo_root / prefix
    if not skills_dir.is_dir():
        return []
    return sorted(
        child.name
        for child in skills_dir.iterdir()
        if child.is_dir() and (child / "SKILL.md").is_file()
    )


def _load_state(root: Path) -> list[str]:
    state = root / SYNC_STATE_FILE
    if not state.is_file():
        return []
    try:
        data = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, dict):
        managed = data.get("skills")
        if isinstance(managed, list):
            return [str(name) for name in managed]
    return []


def _save_state(root: Path, names: list[str]) -> None:
    state = root / SYNC_STATE_FILE
    state.write_text(json.dumps({"skills": names}, indent=2), encoding="utf-8")


def _sync_one_target(
    *,
    root: Path,
    repo_root: Path,
    path_prefix: str,
    names: list[str],
) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    managed_before = {name for name in _load_state(root) if name}
    managed_after = set(names)
    for name in sorted(managed_before - managed_after):
        entry = root / name
        if entry.is_symlink():
            entry.unlink(missing_ok=True)
            continue
        if entry.is_dir() and entry.resolve().parent == root.resolve():
            shutil.rmtree(entry, ignore_errors=True)
    installed = 0
    for name in names:
        source = repo_root / (path_prefix or "skills") / name
        if not source.is_dir() or not (source / "SKILL.md").is_file():
            continue
        if latest_check_passed(source) is False:
            continue
        copy_skill_pack(source, root / name)
        ingest_skill(root / name, strict=False)
        installed += 1
    _save_state(root, sorted(managed_after))
    return {
        "target_root": str(root),
        "installed": installed,
        "removed": len(managed_before - managed_after),
    }


def sync_once(
    repo_url: str,
    *,
    targets: list[str] | tuple[str, ...] | None = None,
    path_prefix: str = "skills",
) -> dict:
    """Clone the repo once and sync each managed skill into each target root."""
    selected = normalize_targets(list(targets) if targets else default_targets())
    if not selected:
        raise AfinarError("Pick at least one of cursor, codex, or claude.")
    with tempfile.TemporaryDirectory(prefix="sg-sync-") as td:
        work = Path(td)
        _clone(repo_url, work)
        skills_dir = work / (path_prefix or "skills")
        if not skills_dir.is_dir():
            raise AfinarError(
                f"That repo has no '{path_prefix or 'skills'}/' folder. Nothing was changed."
            )
        names = _skill_names(work, path_prefix)
        prefix = path_prefix or "skills"
        for name in names:
            _reject_symlinks(work / prefix / name)
        with env_override("ROOT", str(work)):
            skipped = [name for name in names if latest_check_passed(work / prefix / name) is False]
            skipped_set = set(skipped)
            roots = target_roots()
            per_target = {
                target: _sync_one_target(
                    root=roots[target], repo_root=work, path_prefix=path_prefix, names=names
                )
                for target in selected
            }
    return {
        "skills": names,
        "synced": [name for name in names if name not in skipped_set],
        "skipped": skipped,
        "targets": per_target,
    }


def run_sync_loop(
    repo_url: str,
    *,
    targets: list[str] | tuple[str, ...] | None = None,
    interval: int = 0,
) -> None:
    """Sync repeatedly; interval<=0 means once."""
    selected = normalize_targets(list(targets) if targets else default_targets())
    if not selected:
        raise AfinarError("Pick at least one of cursor, codex, or claude.")
    while True:
        sync_once(repo_url, targets=selected)
        if interval <= 0:
            return
        time.sleep(max(1, interval))


def install_launchd_plist(
    repo_url: str,
    *,
    targets: list[str] | tuple[str, ...] | None = None,
    interval: int = 0,
    runner: Runner | None = None,
) -> Path:
    """Write a macOS LaunchAgent that runs ``afinar sync`` hands-off."""
    if sys.platform != "darwin":
        raise AfinarError("LaunchAgent autostart is macOS-only.")
    selected = normalize_targets(list(targets) if targets else default_targets())
    if not repo_url or not repo_url.strip():
        raise AfinarError("A skills repo URL is required for sync autostart.")
    program = [afinar_binary(), "sync", "--repo", repo_url.strip()]
    if selected:
        program += ["--targets", ",".join(selected)]
    if interval > 0:
        program += ["--interval", str(interval)]
    launch_dir = launch_agents_dir()
    migrate_legacy_agent(launch_dir, LAUNCH_AGENT_LABEL, runner=runner)
    return write_launch_agent(
        launch_dir,
        label=LAUNCH_AGENT_LABEL,
        program_arguments=program,
    )
