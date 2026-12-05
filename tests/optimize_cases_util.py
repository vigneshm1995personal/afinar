"""Synthetic CaseRecords for optimize split tests."""

from __future__ import annotations

from types import SimpleNamespace

from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import CaseKind, Role


def synthetic_record(record_id: str, role: Role, kind: CaseKind) -> CaseRecord:
    pc = SimpleNamespace(
        id=record_id,
        prompt="payroll",
        pass_rubric="rubric",
        golden=None,
        status="pinned",
    )
    return CaseRecord(
        record_id,
        "payroll-prep",
        role,
        "authored",
        record_id,
        "train",
        pc,
        {},
        kind=kind,
    )


def six_case_floor_pack() -> list[CaseRecord]:
    specs: list[tuple[Role, CaseKind]] = [
        ("trap", "normal"),
        ("guard", "normal"),
        ("trap", "edge"),
        ("guard", "edge"),
        ("guard", "failure"),
        ("guard", "failure"),
    ]
    return [synthetic_record(f"c{i}", role, kind) for i, (role, kind) in enumerate(specs)]


def six_case_phase_b_skip_pack() -> list[CaseRecord]:
    """Phase B must skip a trap that is the last train case of its kind (holdout 0.5, seed 0)."""
    specs: list[tuple[Role, CaseKind]] = [
        ("trap", "failure"),
        ("guard", "failure"),
        ("trap", "edge"),
        ("guard", "edge"),
        ("trap", "normal"),
        ("guard", "normal"),
    ]
    return [synthetic_record(f"c{i}", role, kind) for i, (role, kind) in enumerate(specs)]


def five_case_kind_train_miss_pack() -> list[CaseRecord]:
    """Only one normal kind case; split_cases refuses after assignment."""
    specs: list[tuple[Role, CaseKind]] = [
        ("trap", "failure"),
        ("guard", "failure"),
        ("trap", "edge"),
        ("guard", "edge"),
        ("trap", "normal"),
    ]
    return [synthetic_record(f"c{i}", role, kind) for i, (role, kind) in enumerate(specs)]


def six_case_uncoverable_pack() -> list[CaseRecord]:
    specs: list[tuple[Role, CaseKind]] = [
        ("guard", "normal"),
        ("trap", "normal"),
        ("trap", "edge"),
        ("guard", "edge"),
        ("guard", "failure"),
        ("guard", "failure"),
    ]
    return [synthetic_record(f"c{i}", role, kind) for i, (role, kind) in enumerate(specs)]


def half_up_trap_pack() -> list[CaseRecord]:
    """Six cases: three traps (holdout 0.5 → two trap held-out) plus three guards for kind cover."""
    return [
        synthetic_record("t0", "trap", "failure"),
        synthetic_record("t1", "trap", "failure"),
        synthetic_record("t2", "trap", "edge"),
        synthetic_record("g0", "guard", "edge"),
        synthetic_record("g1", "guard", "normal"),
        synthetic_record("g2", "guard", "normal"),
    ]
