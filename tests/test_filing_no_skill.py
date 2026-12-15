from __future__ import annotations

import json
from pathlib import Path

from afinar.filing_gate import evaluate_filing_readiness
from tests.no_skill_test_helpers import make_pack


def test_filing_ignores_no_skill_control_rows(tmp_path: Path) -> None:
    pack = make_pack(
        tmp_path,
        cases_yaml=(
            "schema: 1\nskill: test-pack\ncases:\n"
            "  - id: g1\n    status: pinned\n    prompt: guard\n    tags: [guard]\n"
            "  - id: t1\n    status: pinned\n    prompt: trap\n    tags: [trap]\n"
        ),
    )
    hist = pack / "evals" / "history"
    hist.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "ts": "2026-01-01T00:00:00+00:00",
            "run_id": "skill-run",
            "passed": True,
            "report": {
                "comparison_arm": "no_skill",
                "tasks": [{"id": "g1", "passed": True}, {"id": "t1", "passed": False}],
            },
        },
        {
            "ts": "2026-01-02T00:00:00+00:00",
            "run_id": "real-run",
            "passed": True,
            "report": {
                "tasks": [
                    {"id": "g1", "passed": True, "human_verdict": "before"},
                    {"id": "t1", "passed": True, "human_verdict": "after"},
                ],
            },
        },
    ]
    (hist / "20260101.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )
    report = evaluate_filing_readiness(
        pack,
        guard_cases=["g1"],
        trap_cases=["t1"],
        min_runs=1,
        before_runs=["real-run"],
        after_runs=[],
    )
    unassigned_ids = {u.run_id for u in report.unassigned_runs}
    assert "skill-run" not in unassigned_ids
    assert report.arms["before"]["g1"].counted >= 0
