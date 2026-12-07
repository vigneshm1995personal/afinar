"""Shrink run poll payloads for MCP (default); full report on request."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def compact_run_payload(record: Mapping[str, Any], *, include_report: bool) -> dict[str, Any]:
    out = dict(record)
    report = out.get("report")
    if not include_report and isinstance(report, dict):
        out["report_summary"] = {
            "skill": report.get("skill"),
            "harness": report.get("harness"),
            "passed": report.get("passed"),
            "task_count": report.get("task_count"),
            "tasks": [
                {
                    "task_id": row.get("task_id"),
                    "passed": row.get("passed"),
                    "failures": (row.get("failures") or [])[:3],
                }
                for row in (report.get("tasks") or [])
                if isinstance(row, dict)
            ],
        }
        out["report"] = None
        out["report_omitted"] = True
    elif include_report:
        out["report_omitted"] = False
    return out
