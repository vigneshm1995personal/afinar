"""Shape of the `afinar filing-ready --json` report."""

from __future__ import annotations

from typing import TypedDict


class _ExcludedDict(TypedDict):
    empty: int
    escaped: int
    error: int


class ArmCaseDict(TypedDict):
    counted: int
    passed: int
    failed: int
    excluded: _ExcludedDict


class _UnassignedDict(TypedDict):
    run_id: str
    case_id: str | None
    ts: str | None
    reason: str


class _GuardDict(TypedDict):
    cases: list[str]
    ok: bool


class _TrapDict(TypedDict):
    cases: list[str]
    before_passed: int
    after_passed: int
    already_passed_before: list[str]
    before_counted: int
    after_counted: int


class FilingReportDict(TypedDict):
    ready: bool
    reasons: list[str]
    arms: dict[str, dict[str, ArmCaseDict]]
    guard: _GuardDict
    trap: _TrapDict
    unassigned_runs: list[_UnassignedDict]
    human_verdicts_used: int
    warnings: list[str]
    min_runs: int
    ref: str | None
