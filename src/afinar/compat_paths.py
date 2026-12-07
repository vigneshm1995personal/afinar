"""AFINAR / SKILLGATE path compat (stdlib-only leaf)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

LEGACY_PROJECT_DIRNAME = ".skillgate"
NEW_PROJECT_DIRNAME = ".afinar"
PROJECT_DIRNAMES: tuple[str, str] = (LEGACY_PROJECT_DIRNAME, NEW_PROJECT_DIRNAME)
LEGACY_PROJECT_CONFIG = "skillgate.yaml"
NEW_PROJECT_CONFIG = "afinar.yaml"
LEGACY_CACHE_DIRNAME = "skillgate"
NEW_CACHE_DIRNAME = "afinar"
# Agent-facing sandbox dir: prompts.py, selection.py:15,145,266, scorers.py:384 and seed skills
# hard-code ".skillgate/". Flips in the sunset PR with SKILLGATE_TASK, not in the rename.
WORKSPACE_STATE_DIRNAME = ".skillgate"
# PR2: True (neither exists -> prefer .afinar / afinar.yaml). PR1 was False for parity.
PREFER_NEW_WHEN_NEITHER_EXISTS = True


def pick_dir(new: Path, old: Path) -> Path:
    if new.is_dir():
        return new
    if old.is_dir():
        return old
    return new if PREFER_NEW_WHEN_NEITHER_EXISTS else old


def pick_file(new: Path, old: Path) -> Path:
    if new.is_file():
        return new
    if old.is_file():
        return old
    return new if PREFER_NEW_WHEN_NEITHER_EXISTS else old


def state_dir_under(base: Path) -> Path:
    return pick_dir(base / NEW_PROJECT_DIRNAME, base / LEGACY_PROJECT_DIRNAME)


def user_state_dir() -> Path:
    return state_dir_under(Path.home())


def project_config_file(root: Path) -> Path:
    return pick_file(root / NEW_PROJECT_CONFIG, root / LEGACY_PROJECT_CONFIG)


def cache_dir_under(base: Path) -> Path:
    return pick_dir(base / NEW_CACHE_DIRNAME, base / LEGACY_CACHE_DIRNAME)


def migrate_legacy_dir(old: Path, new: Path) -> bool:
    if os.path.lexists(new):
        return False
    if not old.is_dir():
        return False
    tmp = new.with_name(f"{new.name}.migrating-{os.getpid()}")
    try:
        new.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(old, tmp, symlinks=True)
        if os.path.lexists(new):
            shutil.rmtree(tmp)
            return False
        os.rename(tmp, new)
        return True
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
