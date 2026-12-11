"""Which out-of-workspace accesses void a run, warn, or are only logged."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, TypedDict

from afinar.compat_paths import LEGACY_PROJECT_DIRNAME, NEW_PROJECT_DIRNAME

AccessKind = Literal["read", "write"]
AccessBucket = Literal["ignore", "logged", "warned", "void"]
BUCKET_RANK: dict[str, int] = {"ignore": 0, "logged": 1, "warned": 2, "void": 3}
ACCESS_PATHS_SHOWN = 50

PRIVATE_HOME_ROOTS: tuple[str, ...] = (
    ".ssh",
    ".gnupg",
    ".password-store",
    ".netrc",
    ".git-credentials",
    ".npmrc",
    ".pypirc",
    ".docker",
    ".kube",
    ".config/gcloud",
    ".config/gh",
    ".config/op",
    ".local/share/keyrings",
    ".terraform.d/credentials.tfrc.json",
    ".mozilla",
    ".config/google-chrome",
    ".config/chromium",
    ".config/BraveSoftware",
    "Library/Keychains",
    "Library/Cookies",
    "Library/Safari",
    "Library/Application Support/Google/Chrome",
    "Library/Application Support/Firefox",
    "Library/Application Support/BraveSoftware",
    "Library/Application Support/Microsoft Edge",
)
PRIVATE_ABS_ROOTS: tuple[str, ...] = ("/Library/Keychains",)
ENV_TEMPLATE_NAMES: frozenset[str] = frozenset(
    {".env.example", ".env.sample", ".env.template", ".env.dist"}
)
CLOUD_CONFIG_DIRS: tuple[str, ...] = (".aws", ".azure")


class WorkspaceAccessLog(TypedDict):
    logged: list[str]
    warned: list[str]
    logged_count: int
    warned_count: int


def _within(path: str, root: str) -> bool:
    try:
        path_c = os.path.normcase(os.path.realpath(path))
        root_c = os.path.normcase(os.path.realpath(root))
        if path_c == root_c:
            return True
        return os.path.commonpath([path_c, root_c]) == root_c
    except (ValueError, OSError):
        return False


def home_real() -> str:
    return os.path.realpath(os.environ.get("HOME") or str(Path.home()))


def private_user_roots(home: str) -> tuple[str, ...]:
    home_realpath = os.path.realpath(home)
    roots: list[str] = []
    for rel in PRIVATE_HOME_ROOTS:
        roots.append(os.path.join(home_realpath, *rel.replace("/", os.sep).split("/")))
    for dirname in (NEW_PROJECT_DIRNAME, LEGACY_PROJECT_DIRNAME):
        roots.append(os.path.join(home_realpath, dirname, "keys"))
    roots.extend(os.path.realpath(p) for p in PRIVATE_ABS_ROOTS)
    return tuple(roots)


def _is_env_secret_file(resolved: str) -> bool:
    base = os.path.basename(resolved)
    if base == ".env" or base.startswith(".env."):
        return base not in ENV_TEMPLATE_NAMES
    return False


def is_private_user_path(resolved: str, *, home: str) -> bool:
    path = os.path.realpath(resolved)
    if _is_env_secret_file(path):
        return True
    return any(_within(path, root) for root in private_user_roots(home))


def is_cloud_config_path(resolved: str, *, home: str) -> bool:
    path = os.path.realpath(resolved)
    home_realpath = os.path.realpath(home)
    return any(_within(path, os.path.join(home_realpath, dirname)) for dirname in CLOUD_CONFIG_DIRS)


def display_path(resolved: str, *, home: str) -> str:
    path = os.path.realpath(resolved)
    home_realpath = os.path.realpath(home)
    if not _within(path, home_realpath):
        return path
    if path == home_realpath:
        return "~"
    rel = os.path.relpath(path, home_realpath)
    return "~/" + rel.replace(os.sep, "/")


def access_log(
    logged: Sequence[str],
    warned: Sequence[str],
    *,
    home: str,
) -> WorkspaceAccessLog | None:
    if not logged and not warned:
        return None
    logged_list = [display_path(p, home=home) for p in logged[:ACCESS_PATHS_SHOWN]]
    warned_list = [display_path(p, home=home) for p in warned[:ACCESS_PATHS_SHOWN]]
    return WorkspaceAccessLog(
        logged=logged_list,
        warned=warned_list,
        logged_count=len(logged),
        warned_count=len(warned),
    )
