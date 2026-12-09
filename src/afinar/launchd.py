"""Per-user macOS LaunchAgent plists for `afinar helper` and `afinar sync`."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

# 0.7.x wrote these labels (running `skillgate`). Only these two are ever migrated.
LEGACY_LABELS: dict[str, str] = {
    "com.afinar.helper": "com.skillgate-ai.helper",
    "com.afinar.sync": "com.skillgate-ai.sync",
}

Runner = Callable[[list[str]], int]


def launch_agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def afinar_binary() -> str:
    return shutil.which("afinar") or "afinar"


def run_launchctl(argv: list[str]) -> int:
    """Run ``launchctl <argv>`` and return its exit code; never raises."""
    launchctl = shutil.which("launchctl") or "/bin/launchctl"
    try:
        completed = subprocess.run(  # noqa: S603 - fixed launchctl argv from constant labels
            [launchctl, *argv], check=False, capture_output=True
        )
    except OSError:
        return 127
    return completed.returncode


def legacy_notice(legacy: str, label: str) -> str:
    return f"Removed the old LaunchAgent {legacy}; {label} replaces it and starts at next login.\n"


def migrate_legacy_agent(
    launch_dir: Path, label: str, *, runner: Runner | None = None
) -> Path | None:
    """Stop and delete the 0.7.x agent that ``label`` replaces. Returns the removed plist."""
    legacy = LEGACY_LABELS.get(label)
    if legacy is None or sys.platform != "darwin":
        return None
    old = launch_dir / f"{legacy}.plist"
    if not old.is_file():
        return None
    (runner or run_launchctl)(["bootout", f"gui/{os.getuid()}/{legacy}"])
    old.unlink(missing_ok=True)
    sys.stderr.write(legacy_notice(legacy, label))
    sys.stderr.flush()
    return old


def write_launch_agent(
    launch_dir: Path,
    *,
    label: str,
    program_arguments: list[str],
    keep_alive: bool | None = None,
) -> Path:
    """Write ``<launch_dir>/<label>.plist`` (0600) with RunAtLoad."""
    plist: dict[str, object] = {
        "Label": label,
        "RunAtLoad": True,
        "ProgramArguments": program_arguments,
    }
    if keep_alive is not None:
        plist["KeepAlive"] = keep_alive
    launch_dir.mkdir(parents=True, exist_ok=True, mode=0o755)
    dest = launch_dir / f"{label}.plist"
    with open(dest, "wb") as handle:
        plistlib.dump(plist, handle)
    os.chmod(dest, 0o600)
    return dest
