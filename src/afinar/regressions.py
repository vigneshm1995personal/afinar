"""Cases the original skill passed that the revised skill does worse on."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path


def case_regressions(
    before: Mapping[str, tuple[int, int]], after: Mapping[str, tuple[int, int]]
) -> list[str]:
    """Compare (passed, counted) per case.

    A case the original passed that has no counted run afterwards is a regression too:
    otherwise empty output or a dropped case would hide it.
    """
    out: list[str] = []
    for case_id in sorted(before):
        b_passed, b_total = before[case_id]
        a_passed, a_total = after.get(case_id, (0, 0))
        if b_passed and (not a_total or a_passed * b_total < b_passed * a_total):
            out.append(f"{case_id}: passed {a_passed}/{a_total}, original {b_passed}/{b_total}")
    return out


def optimize_findings(pack: Path) -> list[str]:
    """What `optimize` already found, when the pack is its `<out>/pack/<name>` copy.

    The copy keeps only the before and after runs, so it may not show it again.
    """
    if pack.parent.name != "pack":
        return []
    try:
        report = json.loads((pack.parent.parent / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(report, dict):
        return []
    if not str(report.get("schema")).startswith("afinar.optimize/"):
        return []
    found = report.get("regressions")
    lines = found if isinstance(found, list) else []
    return [f"optimize found a regression: {line}" for line in lines]
