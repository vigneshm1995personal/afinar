"""Live smoke (opt-in): real agent runs and OTLP export for Kubit.

Set SKILLGATE_LIVE_SMOKE=1 and SKILLGATE_LIVE_SMOKE_ROOT to a workspace that already
has agent keys (`afinar keys set` / judge provider). These tests never run in CI.
See docs/otel.md for OTLP export env vars and Kubit upload notes.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _live import LIVE_ENV, LIVE_ROOT_ENV, require_afinar_cli, require_live_smoke_root
from _support import history_rows

from afinar.config import get_llm_config
from afinar.otlp_export import kubit_line_problems

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get(LIVE_ENV) != "1",
        reason=f"set {LIVE_ENV}=1 to run the live smoke",
    ),
]

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.timeout(960)
def test_live_check_pdf_single_case(tmp_path: Path) -> None:
    raw = os.environ.get(LIVE_ROOT_ENV, "")
    if not raw or not Path(raw).is_dir():
        pytest.skip(f"set {LIVE_ROOT_ENV} to a workspace with keys")
    from afinar.config import get_llm_config

    if not get_llm_config(Path(raw)).has_any_key:
        pytest.skip("no agent key in SKILLGATE_LIVE_SMOKE_ROOT")
    afinar = shutil.which("afinar", path=str(Path(sys.executable).parent))
    if afinar is None:
        pytest.skip("afinar not installed in venv")
    pack = tmp_path / "pdf"
    shutil.copytree(ROOT / "skills" / "pdf", pack)
    before = len(history_rows(pack))
    env = {k: v for k, v in os.environ.items() if v} | {"SKILLGATE_ROOT": raw}
    proc = subprocess.run(
        [afinar, "check", str(pack), "--case", "extract-hello", "--json"],
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    assert proc.returncode in (0, 1), proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert [t["id"] for t in payload["tasks"]] == ["extract-hello"]
    assert len(history_rows(pack)) == before + 1


@pytest.mark.timeout(300)
def test_live_traces_export_jsonl_kubit_clean(tmp_path: Path) -> None:
    root = require_live_smoke_root()
    if not get_llm_config(root).has_any_key:
        pytest.skip("no agent key in live smoke workspace")
    afinar = require_afinar_cli()
    pack = tmp_path / "pdf"
    shutil.copytree(ROOT / "skills" / "pdf", pack)
    env = {k: v for k, v in os.environ.items() if v} | {"SKILLGATE_ROOT": str(root)}
    hist = pack / "evals" / "history"
    had_history = hist.is_dir() and any(hist.glob("*.jsonl"))
    if not had_history:
        proc = subprocess.run(
            [afinar, "check", str(pack), "--case", "extract-hello"],
            env=env,
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
        assert proc.returncode in (0, 1), proc.stdout + proc.stderr

    out = tmp_path / "traces.jsonl"
    proc = subprocess.run(
        [
            afinar,
            "traces",
            "export",
            str(pack),
            "--out",
            str(out),
            "--allow-root",
            str(tmp_path),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out.is_file()
    for line in out.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        problems = kubit_line_problems(line)
        assert problems == [], problems
