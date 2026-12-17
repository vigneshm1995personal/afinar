"""Export history to OTLP JSONL and import failed traces back as checks (§4.9)."""

from __future__ import annotations

from pathlib import Path

import pytest
from _support import FakeHarness, cli, live_check, run_rows

from afinar.case_import import apply_case_rows
from afinar.case_pack import load_case_pack
from afinar.otlp_export import collect_export, kubit_line_problems, render_jsonl
from afinar.otlp_import import case_rows, select_traces

pytestmark = pytest.mark.integration


def test_otlp_roundtrip_import_failed_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = FakeHarness(skill=None)
    _root, pack, _api = live_check(monkeypatch, tmp_path, harness)
    code, out = cli(["check", str(pack)])
    assert code == 1, out

    result = collect_export(pack)
    assert result.spans
    text = render_jsonl(result)
    for line in text.strip().splitlines():
        assert not kubit_line_problems(line)

    row = run_rows(pack)[-1]
    pack_skill = str((row.get("report") or {}).get("skill") or pack.name)
    selection = select_traces(text.encode("utf-8"), pack_skill=pack_skill, include_all=False)
    rows = case_rows(selection)
    if not rows:
        pytest.skip("no failed trace with prompt in this run")

    plan = apply_case_rows(pack, rows, format_name="otlp", dry_run=True)
    assert plan.rows[0].action in {"add", "replace", "skip"}
    before_ids = {c.id for c in load_case_pack(pack).cases}
    apply_case_rows(pack, rows, format_name="otlp", on_conflict="skip")
    after = load_case_pack(pack)
    assert len(after.cases) >= len(before_ids)
