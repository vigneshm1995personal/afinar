#!/usr/bin/env python3
"""Fail CI if the afinar wheel lacks the React UI, or a wheel ships the other dist's files."""

from __future__ import annotations

import configparser
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _newest(dist: Path, pattern: str) -> Path:
    wheels = sorted(dist.glob(pattern))
    assert wheels, f"no {pattern} in {dist}"
    return wheels[-1]


def _console_scripts(archive: zipfile.ZipFile) -> set[str]:
    entry = [n for n in archive.namelist() if n.endswith(".dist-info/entry_points.txt")]
    if not entry:
        return set()
    parser = configparser.ConfigParser()
    parser.read_string(archive.read(entry[0]).decode("utf-8"))
    return set(parser["console_scripts"]) if parser.has_section("console_scripts") else set()


def check_afinar(dist: Path) -> None:
    wheel = _newest(dist, "afinar-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        scripts = _console_scripts(archive)
    index = [name for name in names if name.endswith("afinar/web_static/index.html")]
    assets = [name for name in names if "/web_static/assets/" in name]
    pdf = [name for name in names if name.endswith("afinar/examples/pdf/SKILL.md")]
    sabotaged = [name for name in names if name.endswith("afinar/examples/pdf-sabotaged/SKILL.md")]
    assert index, f"{wheel.name} missing afinar/web_static/index.html\n{names[:40]}"
    assert assets, f"{wheel.name} missing web_static/assets"
    assert pdf, f"{wheel.name} missing afinar/examples/pdf/SKILL.md"
    assert sabotaged, f"{wheel.name} missing afinar/examples/pdf-sabotaged/SKILL.md"
    legacy = [
        n
        for n in names
        if n.startswith(("skillgate_ai/", "_skillgate_ai_cli"))
        or n.endswith("_legacy_cli.py")  # afinar: keep-legacy
    ]
    assert not legacy, f"{wheel.name} ships legacy files: {legacy}"
    assert scripts == {"afinar"}, f"{wheel.name} console scripts: {sorted(scripts)}"
    print(f"{wheel.name} ships {index[0]}, examples, and {len(assets)} asset files")


def check_shim(dist: Path) -> None:
    wheel = _newest(dist, "skillgate_ai-*.whl")  # afinar: keep-legacy
    with zipfile.ZipFile(wheel) as archive:
        names = sorted(n for n in archive.namelist() if ".dist-info/" not in n)
        scripts = _console_scripts(archive)
    assert names == ["_skillgate_ai_cli.py", "skillgate_ai/__init__.py"], (
        names
    )  # afinar: keep-legacy
    assert scripts == {"skillgate", "skillgate-ai"}, f"{wheel.name} console scripts: {scripts}"
    print(f"{wheel.name} ships only the compat shim")


def main(argv: list[str]) -> None:
    check_afinar(Path(argv[0]) if argv else ROOT / "dist" / "afinar")
    if len(argv) > 1:
        check_shim(Path(argv[1]))


if __name__ == "__main__":
    main(sys.argv[1:])
