"""Cases the original skill passed that the revised skill does worse on."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

_FINDINGS = Path("evals") / "optimize-regressions.json"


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


def record_regressions(pack: Path, lines: Sequence[str]) -> None:
    """Keep what `optimize` found inside its pack copy.

    The copy holds only the before and after runs, so `filing-ready` may not see it again.
    """
    path = pack / _FINDINGS
    path.unlink(missing_ok=True)  # the copied pack may carry an earlier result
    if lines:
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(list(lines), indent=2) + "\n", encoding="utf-8")


def optimize_findings(pack: Path) -> list[str]:
    """Regressions `optimize` recorded for this pack."""
    try:
        found = json.loads((pack / _FINDINGS).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        found = None
    if not isinstance(found, list):
        return [f"optimize found a regression: cannot read {_FINDINGS.as_posix()}"]
    return [f"optimize found a regression: {line}" for line in found]
