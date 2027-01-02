"""Cases the original skill passed that the revised skill does worse on."""

from __future__ import annotations

from collections.abc import Mapping

from afinar.safeguards import SafeguardVerdict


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


def against_original(
    before: Mapping[str, tuple[int, int]],
    after: Mapping[str, tuple[int, int]],
    safeguards: SafeguardVerdict | None,
) -> tuple[list[str], list[str]]:
    """Filing reasons and warnings for a revision compared with the original skill."""
    reasons = [f"regression {line}" for line in case_regressions(before, after)]
    warnings: list[str] = []
    if safeguards is not None and safeguards.status == "loosened":
        reasons.append(f"safeguards: {safeguards.summary()}")
    elif safeguards is not None and safeguards.status == "unchecked":
        warnings.append(safeguards.summary())
    return reasons, warnings
