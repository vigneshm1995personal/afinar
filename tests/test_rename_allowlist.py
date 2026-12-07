from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = ROOT / "tests" / "rename_allowlist.txt"
CODEMOD = ROOT / "scripts" / "rename_codemod.py"


def _inventory_lines() -> list[str]:
    out = subprocess.check_output(
        [sys.executable, str(CODEMOD), "--inventory"],
        cwd=ROOT,
        text=True,
    )
    return [line for line in out.splitlines() if line]


def test_rename_allowlist_matches_inventory() -> None:
    assert ALLOWLIST.is_file(), "run: uv run python scripts/rename_codemod.py --inventory"
    on_disk = ALLOWLIST.read_text(encoding="utf-8").splitlines()
    assert on_disk == _inventory_lines()


def test_rename_allowlist_is_sorted_unique() -> None:
    lines = ALLOWLIST.read_text(encoding="utf-8").splitlines()
    assert lines == sorted(lines)
    assert len(lines) == len(set(lines))
