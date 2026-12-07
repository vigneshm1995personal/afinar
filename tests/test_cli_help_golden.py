from __future__ import annotations

import importlib.util
import json
from pathlib import Path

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
    cap = _load_capture()
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    from skillgate_ai.cli import app

    for key, expected in golden.items():
        path = key.split() if key else []
        assert cap.render_help(app, path, "skillgate") == expected, key


def test_golden_covers_every_command() -> None:
    cap = _load_capture()
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    from skillgate_ai.cli import app

    paths = {" ".join(p) for p in cap.command_paths(app)}
    assert set(golden) == paths