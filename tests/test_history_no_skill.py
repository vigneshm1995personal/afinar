from __future__ import annotations

import json
from pathlib import Path

from afinar.cli.history_format import _print_history_rows
from afinar.deploy_gate import pack_gate_decision
from afinar.history import (
    NO_SKILL_BASELINE_KIND,
    append_eval,
    append_no_skill_baseline,
    load_history,
)
from afinar.no_skill_baseline import skipped_block
from tests.no_skill_test_helpers import make_pack


def test_history_row_carries_no_skill_block(tmp_path: Path) -> None:
    pack = make_pack(tmp_path)
    block = {
        "schema": 1,
        "status": "ok",
        "comparison_only": True,
        "cache": {"cached": False},
        "skill": None,
        "no_skill": None,
        "deltas": None,
        "matched_case_ids": [],
        "regressed_case_ids": [],
        "warning": None,
        "extra_cost_usd_this_run": None,
        "reason": None,
        "message": None,
    }
    append_eval(pack, run_id="run-a", passed=True, report={"skill": "test-pack"})
    append_no_skill_baseline(pack, run_id="run-a", block=block)
    rows = load_history(pack, limit=0)
    assert len(rows) == 1
    assert rows[0]["run_id"] == "run-a"
    assert rows[0]["no_skill_baseline"]["status"] == "ok"
    kinds = []
    hist_dir = pack / "evals" / "history"
    for path in hist_dir.glob("*.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                kinds.append(json.loads(line).get("kind"))
    assert NO_SKILL_BASELINE_KIND in kinds
    assert kinds.count("run") == 1 or any(k is None for k in kinds)


def test_old_rows_without_new_fields_load_and_render(tmp_path: Path, monkeypatch) -> None:
    pack = make_pack(tmp_path)
    hist = pack / "evals" / "history"
    hist.mkdir(parents=True, exist_ok=True)
    row = {
        "ts": "2020-01-01T00:00:00+00:00",
        "run_id": "legacy-1",
        "passed": True,
        "report": {
            "skill": "test-pack",
            "passed_count": 1,
            "task_count": 1,
            "gate": "green",
        },
    }
    (hist / "20200101.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    rows = load_history(pack, limit=0)
    assert rows[0]["run_id"] == "legacy-1"
    assert "no_skill_baseline" not in rows[0]

    printed: list[str] = []

    class FakeConsole:
        def print(self, text: str, **kwargs: object) -> None:
            printed.append(text)

    monkeypatch.setattr("afinar.cli.console", FakeConsole())
    _print_history_rows(rows)
    assert any("legacy-1" in line for line in printed)

    decision, _reason = pack_gate_decision(pack)
    assert decision in {"cleared", "pending", "blocked"}


def test_latest_no_skill_block_wins_per_run_id(tmp_path: Path) -> None:
    pack = make_pack(tmp_path)
    append_eval(pack, run_id="same", passed=True)
    old = skipped_block("skill_arm_error")
    new = {
        **old,
        "status": "ok",
        "reason": None,
        "skill": {"pass_rate_pct": 50.0, "passed": {}, "metrics": {}},
        "no_skill": {"pass_rate_pct": 40.0, "passed": {}, "metrics": {}},
        "deltas": {"quality_pts": 10.0},
    }
    hist = pack / "evals" / "history"
    hist.mkdir(parents=True, exist_ok=True)
    line_old = json.dumps(
        {
            "ts": "2020-01-01T00:00:00+00:00",
            "kind": NO_SKILL_BASELINE_KIND,
            "run_id": "same",
            "no_skill_baseline": old,
        }
    )
    line_new = json.dumps(
        {
            "ts": "2026-01-02T00:00:00+00:00",
            "kind": NO_SKILL_BASELINE_KIND,
            "run_id": "same",
            "no_skill_baseline": new,
        }
    )
    (hist / "20200101.jsonl").write_text(f"{line_old}\n{line_new}\n", encoding="utf-8")
    rows = load_history(pack, limit=0)
    merged = rows[0]["no_skill_baseline"]
    assert merged["status"] == "ok"
    assert merged["deltas"]["quality_pts"] == 10.0
