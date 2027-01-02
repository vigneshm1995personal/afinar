"""Cases the original skill passed that the revised skill does worse on."""

from __future__ import annotations

from collections.abc import Mapping


def case_regressions(
    before: Mapping[str, tuple[int, int]], after: Mapping[str, tuple[int, int]]
) -> list[str]:
    """Compare (passed, counted) per case. A case with no counted run on a side is skipped."""
    out: list[str] = []
    for case_id in sorted(before):
        b_passed, b_total = before[case_id]
        a_passed, a_total = after.get(case_id, (0, 0))
        if b_passed and a_total and a_passed * b_total < b_passed * a_total:
            out.append(f"{case_id}: passed {a_passed}/{a_total}, original {b_passed}/{b_total}")
    return out
