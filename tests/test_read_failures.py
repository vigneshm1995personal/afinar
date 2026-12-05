"""Unit tests for read_failures structural truncation."""

from __future__ import annotations

import json

import pytest

from skillgate_ai.optimize.read_failures import fit_read_failures


def _failure(case_id: str, body: str) -> dict[str, object]:
    return {
        "case_id": case_id,
        "judge_reasons": ["judge"],
        "failures": ["det"],
        "outputs": [{"path": "sheet.txt", "body": body}],
        "reference_read": ["ref.md"],
    }


def _compact_size(failures: list[dict[str, object]]) -> int:
    return len(json.dumps(failures, separators=(",", ":")))


def test_fit_second_failure_when_first_near_cap_terminates() -> None:
    max_chars = 4000
    first_body = "a" * 3858
    failures = [
        _failure("train-a", first_body),
        _failure("train-b", "b" * 6000),
    ]
    assert _compact_size(failures) > max_chars
    fitted, truncated = fit_read_failures(failures, max_chars)
    json.dumps(fitted)
    assert truncated is True
    assert _compact_size(fitted) <= max_chars
    assert fitted[0]["case_id"] == "train-a"


@pytest.mark.parametrize("max_chars", [0, -1, -100])
def test_fit_non_positive_max_chars_terminates(max_chars: int) -> None:
    failures = [_failure("train-a", "x" * 100)]
    fitted, truncated = fit_read_failures(failures, max_chars)
    json.dumps(fitted)
    assert fitted == []
    assert truncated is True


def test_fit_many_large_failures_bounded() -> None:
    max_chars = 4000
    failures = [_failure(f"train-{i}", "z" * 3900) for i in range(8)]
    fitted, truncated = fit_read_failures(failures, max_chars)
    json.dumps(fitted)
    assert truncated is True
    assert _compact_size(fitted) <= max_chars
    assert len(fitted) >= 1
