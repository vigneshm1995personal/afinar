"""Core data models for afinar optimize."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, TypedDict

from afinar.case_pack.models import PackCase

Role = Literal["guard", "trap", "case"]
Split = Literal["train", "held_out"]
OptimizeStatus = Literal["pass", "fail", "dry_run"]


@dataclass(frozen=True)
class CaseRecord:
    id: str
    skill: str
    role: Role
    split: Split
    case: PackCase
    files: Mapping[str, bytes]


@dataclass(frozen=True)
class SplitResult:
    train: tuple[CaseRecord, ...]
    held_out: tuple[CaseRecord, ...]
    per_role: Mapping[Role, tuple[int, int]]


@dataclass(frozen=True)
class OptimizeConfig:
    pack: Path
    out: Path
    root: Path
    harness: str | None = None
    model: str | None = None
    optimizer_harness: str | None = None
    optimizer_model: str | None = None
    max_rounds: int = 3
    verify_runs: int = 1
    holdout: float = 0.3
    seed: int = 0
    timeout: int | None = None
    no_judge: bool = False
    sandbox: str = "local"
    trap: tuple[str, ...] = ()
    guard: tuple[str, ...] = ()
    dry_run: bool = False
    resume: bool = False
    command: str = ""
    source: str = "cli"


@dataclass(frozen=True)
class CaseOutcome:
    case_id: str
    passed: bool
    errored: bool
    failures: tuple[str, ...] = ()
    judge_reasons: tuple[str, ...] = ()
    outputs: tuple[dict[str, str], ...] = ()
    model: str | None = None
    cost_usd: float | None = None
    tokens_total: int = 0
    run_id: str = ""


@dataclass(frozen=True)
class SuiteEvalRun:
    run_id: str
    passed: bool
    outcomes: tuple[CaseOutcome, ...]
    model: str | None = None
    harness: str | None = None
    judge_label: str | None = None
    cost_usd: float | None = None
    raw_report: Mapping[str, object] | None = None
    raw_config: Mapping[str, object] | None = None
    error: Mapping[str, str | None] | None = None


@dataclass(frozen=True)
class RoundRecord:
    round_no: int
    status: Literal["evaluated", "rejected", "proposer_error", "no_change"]
    reason: str
    hypothesis: str = ""
    general_rule: str = ""
    changed_files: tuple[str, ...] = ()
    train_passed: int = 0
    train_total: int = 0
    held_out_passed: int | None = None
    held_out_total: int | None = None
    optimizer_model: str | None = None


class ArmSummaryDict(TypedDict):
    runs: int
    cases_passed: int
    cases_total: int
    train_passed: int
    train_total: int
    held_out_passed: int
    held_out_total: int
    per_case: dict[str, dict[str, int]]


class OptimizeOutcomeDict(TypedDict, total=False):
    schema: str
    status: str
    stopped_reason: str
    command: str
    pack: str
    out_dir: str
    original_skill_path: str
    optimized_skill_path: str
    pack_path: str
    diff_path: str
    harness: str | None
    agent_model: str | None
    optimizer_harness: str | None
    optimizer_model: str | None
    judge: str | None
    edited: bool
    changed_files: list[str]
    split: dict[str, list[str]]
    before: ArmSummaryDict
    after: ArmSummaryDict
    before_run_ids: list[str]
    after_run_ids: list[str]
    rounds: list[dict[str, object]]
    delta_command: str
    filing_ready_command: str
    filing_ready: dict[str, object] | None
    warnings: list[str]
    regressions: list[str]
    safeguards: dict[str, object] | None
    resume: dict[str, object]


@dataclass(frozen=True)
class OptimizeOutcome:
    status: OptimizeStatus
    exit_code: int
    stopped_reason: str
    out_dir: Path
    report: dict[str, object] = field(default_factory=dict)
    plan: dict[str, object] | None = None
