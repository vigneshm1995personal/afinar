#!/usr/bin/env python3
"""Fail CI if the built wheel is missing the React UI."""

from __future__ import annotations

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"


def main() -> None:
    wheels = sorted(DIST.glob("skillgate_ai-*.whl"))  # afinar: keep-legacy
    assert wheels, f"no wheel in {DIST}"
    wheel = wheels[-1]
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
    index = [name for name in names if name.endswith("afinar/web_static/index.html")]
    assets = [name for name in names if "/web_static/assets/" in name]
    pdf = [name for name in names if name.endswith("afinar/examples/pdf/SKILL.md")]
    sabotaged = [name for name in names if name.endswith("afinar/examples/pdf-sabotaged/SKILL.md")]
    assert index, f"{wheel.name} missing afinar/web_static/index.html\n{names[:40]}"
    assert assets, f"{wheel.name} missing web_static/assets"
    assert pdf, f"{wheel.name} missing afinar/examples/pdf/SKILL.md"
    assert sabotaged, f"{wheel.name} missing afinar/examples/pdf-sabotaged/SKILL.md"
    legacy_cli = [n for n in names if n.endswith("afinar/_legacy_cli.py")]
    shim = [n for n in names if n.endswith("skillgate_ai/__init__.py")]  # afinar: keep-legacy
    assert legacy_cli, f"{wheel.name} missing afinar/_legacy_cli.py"
    assert shim, f"{wheel.name} missing skillgate_ai/__init__.py shim"
    print(f"{wheel.name} ships {index[0]}, examples, and {len(assets)} asset files")


if __name__ == "__main__":
    main()
