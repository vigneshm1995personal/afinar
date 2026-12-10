from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from afinar.compat_env import LEGACY_PREFIX
from afinar.compat_paths import LEGACY_PROJECT_DIRNAME

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden" / "cli_help.json"


def _load_capture() -> object:
    spec = importlib.util.spec_from_file_location(
        "capture_cli_help", ROOT / "scripts" / "capture_cli_help.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_help_matches_golden() -> None:
    fresh = GOLDEN.with_name(".cli_help_fresh.json")
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "capture_cli_help.py"), "--out", str(fresh)],
        cwd=ROOT,
        env=env,
        check=True,
    )
    try:
        assert json.loads(fresh.read_text(encoding="utf-8")) == json.loads(
            GOLDEN.read_text(encoding="utf-8")
        )
    finally:
        fresh.unlink(missing_ok=True)


_LEGACY_BRAND = re.compile(r"(?i)skill ?gate")


def test_help_has_no_legacy_brand() -> None:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert len(golden) == 63
    for key, text in golden.items():
        assert text.lstrip().startswith("Usage: afinar"), key
        assert not _LEGACY_BRAND.search(text), key
        assert LEGACY_PROJECT_DIRNAME not in text, key
        assert LEGACY_PREFIX not in text, key


def test_golden_covers_every_command() -> None:
    cap = _load_capture()
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    from afinar.cli import app

    paths = {" ".join(p) for p in cap.command_paths(app)}
    assert set(golden) == paths
