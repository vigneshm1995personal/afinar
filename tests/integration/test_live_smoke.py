"""Live smoke (pre-release gate). AFINAR_LIVE_SMOKE=1 (or SKILLGATE_LIVE_SMOKE=1) and
AFINAR_LIVE_SMOKE_ROOT (or SKILLGATE_LIVE_SMOKE_ROOT) = keyed workspace. Optional
AFINAR_LIVE_SMOKE_HARNESSES=cursor-agent,claude,codex (default: all three)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from _live import (
    LIVE_HARNESS_NAMES,
    SMOKE_CASE_ID,
    harness_binary,
    live_child_env,
    live_smoke_enabled,
    live_smoke_root,
    parse_live_harnesses,
    write_smoke_pack,
)
from _support import history_rows, run_rows

_REAL_ENV: dict[str, str] = dict(os.environ)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not live_smoke_enabled(_REAL_ENV),
        reason="set AFINAR_LIVE_SMOKE=1 (or SKILLGATE_LIVE_SMOKE=1) to run the live smoke",
    ),
]

ROOT = Path(__file__).resolve().parents[2]
CHECK_TIMEOUT_SEC = 300
PROC_TIMEOUT_SEC = 900


@pytest.mark.timeout(960)
def test_live_check_pdf_single_case(tmp_path: Path) -> None:
    raw = os.environ.get("SKILLGATE_LIVE_SMOKE_ROOT", "")
    if not raw or not Path(raw).is_dir():
        pytest.skip("set SKILLGATE_LIVE_SMOKE_ROOT to a workspace with keys")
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


def test_live_smoke_harness_filter_is_valid() -> None:
    parse_live_harnesses(_REAL_ENV.get("AFINAR_LIVE_SMOKE_HARNESSES"))


@pytest.mark.timeout(3600)
@pytest.mark.parametrize("harness", LIVE_HARNESS_NAMES)
def test_live_harness_end_to_end(harness: str, tmp_path: Path) -> None:
    from afinar.errors import AGENT_TIMEOUT_MESSAGE
    from afinar.otlp_export import kubit_line_problems
    from afinar.spans import attr_map

    selected = parse_live_harnesses(_REAL_ENV.get("AFINAR_LIVE_SMOKE_HARNESSES"))
    if harness not in selected:
        pytest.skip(f"{harness} not in AFINAR_LIVE_SMOKE_HARNESSES")

    root = live_smoke_root(_REAL_ENV)
    if root is None:
        pytest.fail("set AFINAR_LIVE_SMOKE_ROOT to a keyed workspace")
    afinar = shutil.which("afinar", path=str(Path(sys.executable).parent))
    if afinar is None:
        pytest.fail("afinar is not installed in this venv: pip install -e '.[dev]'")
    binary = harness_binary(harness, _REAL_ENV)
    if binary is None:
        pytest.fail(f"{harness} CLI not found; install or drop from AFINAR_LIVE_SMOKE_HARNESSES")

    pack = write_smoke_pack(tmp_path / "smoke-echo")
    baseline = write_smoke_pack(tmp_path / "baseline" / "smoke-echo", with_instructions=False)
    env = live_child_env(_REAL_ENV, root=root)
    allow = ["--allow-root", str(tmp_path)]

    def run(args: list[str], timeout: int = PROC_TIMEOUT_SEC) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                [afinar, *args],
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            pytest.fail(
                f"{harness}: afinar {args[0]} hung for {timeout}s (cursor HOME regression?)"
            )

    before = len(run_rows(pack))
    t0 = time.monotonic()
    proc = run(
        [
            "check",
            str(pack),
            "--harness",
            harness,
            "--json",
            "--no-baseline",
            "--timeout",
            str(CHECK_TIMEOUT_SEC),
            *allow,
        ]
    )
    out = proc.stdout + proc.stderr
    assert proc.returncode in (0, 1), out
    assert AGENT_TIMEOUT_MESSAGE not in out
    assert proc.stdout.strip(), out
    payload = json.loads(proc.stdout)
    assert [t["id"] for t in payload["tasks"]] == [SMOKE_CASE_ID]
    if harness == "claude":
        assert payload["harness"] in {harness, "claude-code"}
    else:
        assert payload["harness"] == harness
    assert len(run_rows(pack)) == before + 1
    spans = payload["tasks"][0]["spans"]
    assert spans
    for s in spans:
        assert re.fullmatch(r"[0-9a-f]{32}", s["traceId"])
        assert re.fullmatch(r"[0-9a-f]{16}", s["spanId"])
        assert s["startTimeUnixNano"].isdigit()
        assert s["endTimeUnixNano"].isdigit()
    assert time.monotonic() - t0 < PROC_TIMEOUT_SEC
    run_id = run_rows(pack)[-1]["run_id"]

    proc = run(
        [
            "delta",
            str(baseline),
            str(pack),
            "--harness",
            harness,
            "--json",
            "--timeout",
            str(CHECK_TIMEOUT_SEC),
            *allow,
        ]
    )
    assert proc.returncode in (0, 1), proc.stdout + proc.stderr
    d = json.loads(proc.stdout)
    assert d["exit_code"] == proc.returncode
    assert [c["id"] for c in d["cases"]] == [SMOKE_CASE_ID]
    assert len(d["arms"]) == 3

    proc = run(["filing-ready", str(pack), "--json", *allow], timeout=120)
    assert proc.returncode in (0, 1), proc.stdout + proc.stderr
    assert isinstance(json.loads(proc.stdout)["ready"], bool)

    out_file = tmp_path / "traces.jsonl"
    proc = run(
        [
            "traces",
            "export",
            str(pack),
            "--out",
            str(out_file),
            "--run-id",
            run_id,
            "--json",
            *allow,
        ],
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = json.loads(proc.stdout)
    assert summary["spans"] >= 1 and summary["runs"] == [run_id]
    lines = out_file.read_text(encoding="utf-8").splitlines()
    assert lines
    for line in lines:
        assert kubit_line_problems(line) == []
    roots = [json.loads(ln) for ln in lines if "parentSpanId" not in json.loads(ln)]
    assert len(roots) == 1
    root_span = roots[0]
    am = attr_map(root_span)
    assert am.get("afinar.run.id") == run_id
    assert am.get("afinar.case.id") == SMOKE_CASE_ID
    assert am.get("gen_ai.operation.name") == "invoke_agent"

    proc = run(
        [
            "traces",
            "import",
            str(pack),
            str(out_file),
            "--dry-run",
            "--include-all",
            "--json",
            *allow,
        ],
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    imp = json.loads(proc.stdout)
    assert imp["dry_run"] is True and imp["traces_total"] >= 1
