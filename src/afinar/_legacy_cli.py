"""TEMP: legacy `skillgate` / `skillgate-ai` console scripts (CHOE-58).

PR4 moves this into the skillgate-ai shim dist. One notice line on stderr, never stdout.
"""

from __future__ import annotations

import contextlib
import os
import sys

from afinar.compat_env import LEGACY_SUNSET

# MCP stdio owns stdout and clients/tests expect a silent stderr.
_SILENT_COMMANDS = frozenset({"mcp"})
_notified = False


def notice_text(legacy: str) -> str:
    return (
        f"Deprecated: the `{legacy}` command is now `afinar`. "
        f"`{legacy}` stops working after {LEGACY_SUNSET}; use `afinar` instead.\n"
    )


def legacy_name(argv0: str) -> str:
    base = os.path.basename(argv0.replace("\\", "/"))
    return "skillgate-ai" if base.startswith("skillgate-ai") else "skillgate"


def should_notify(args: list[str]) -> bool:
    first = next((a for a in args if not a.startswith("-")), None)
    return first not in _SILENT_COMMANDS


def notify_once(argv0: str) -> None:
    global _notified
    if _notified or sys.stderr is None:
        return
    _notified = True
    with contextlib.suppress(OSError, ValueError):
        sys.stderr.write(notice_text(legacy_name(argv0)))
        sys.stderr.flush()


def main() -> None:
    if should_notify(sys.argv[1:]):
        notify_once(sys.argv[0])
    from afinar.cli import app

    app()
