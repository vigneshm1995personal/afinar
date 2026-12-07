#!/usr/bin/env python3
"""Capture Typer CLI --help output for golden tests (CHOE-58 PR2)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from typer.main import get_command
from typer.testing import CliRunner

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def render_help(app: object, path: list[str], prog_name: str) -> str:
    runner = CliRunner()
    result = runner.invoke(
        app,
        [*path, "--help"],
        prog_name=prog_name,
        env={
            "COLUMNS": "100",
            "NO_COLOR": "1",
            "TERM": "dumb",
            "_TYPER_FORCE_DISABLE_TERMINAL": "1",
        },
        color=False,
    )
    assert result.exit_code == 0, result.output
    lines = _strip_ansi(result.output).splitlines()
    return "\n".join(line.rstrip() for line in lines) + (
        "\n" if lines and not _strip_ansi(result.output).endswith("\n") else ""
    )


def command_paths(app: object) -> list[list[str]]:
    cmd = get_command(app)
    paths: list[list[str]] = [[]]

    def walk(node: object, prefix: list[str]) -> None:
        commands = getattr(node, "commands", None)
        if not commands:
            return
        for name in sorted(commands):
            sub = commands[name]
            sub_path = [*prefix, name]
            paths.append(sub_path)
            walk(sub, sub_path)

    walk(cmd, [])
    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    from skillgate_ai.cli import app

    golden: dict[str, str] = {}
    for path in command_paths(app):
        key = " ".join(path)
        golden[key] = render_help(app, path, "skillgate")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    for key in sorted(golden):
        pass  # sort keys on write
    args.out.write_text(
        json.dumps(dict(sorted(golden.items())), indent=2) + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())