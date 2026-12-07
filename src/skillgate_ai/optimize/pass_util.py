"""Shared pass-bar helpers for optimize loops."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

from skillgate_ai.optimize.scoring import CaseRun


def all_pass(runs: Sequence[CaseRun], case_ids: list[str], n_runs: int) -> bool:
    by_case: dict[str, list[CaseRun]] = defaultdict(list)
    for run in runs:
        by_case[run.case_id].append(run)
    for cid in case_ids:
        batch = by_case.get(cid, [])
        if len(batch) != n_runs:
            return False
        for run in batch:
            if not run.passed or run.errored:
                return False
    return True


def failing_runs(runs: Sequence[CaseRun], case_ids: list[str]) -> list[CaseRun]:
    set(case_ids)
    latest: dict[str, CaseRun] = {}
    for run in runs:
        latest[run.case_id] = run
    return [
        latest[cid]
        for cid in case_ids
        if cid in latest and (not latest[cid].passed or latest[cid].errored)
    ]
