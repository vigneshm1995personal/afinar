"""case_import plan/apply_case_rows for OTLP rows (§4.7)."""

from __future__ import annotations

from pathlib import Path

import pytest

from afinar.case_import import CaseImportError, apply_case_rows, plan_case_rows
from afinar.case_pack import load_case_pack
from afinar.otlp_export import collect_export, render_jsonl
from afinar.otlp_import import IMPORT_TAG, case_rows, select_traces
from tests.test_otlp_export import _pack, _row, _stored_span, _task, _write_history


def _otlp_rows(pack) -> list[dict]:
    _write_history(
        pack,
        [
            _row(
                "run-rows",
                [
                    _task(
                        "extract-hello",
                        passed=False,
                        failures=("nope",),
                        spans=[_stored_span()],
                    )
                ],
            )
        ],
    )
    blob = render_jsonl(collect_export(pack)).encode("utf-8")
    selection = select_traces(blob, pack_skill="pdf")
    return case_rows(selection)


def test_plan_case_rows_otlp_format(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    plan = plan_case_rows(pack, _otlp_rows(pack), format_name="otlp", on_conflict="fail")
    assert plan.format == "otlp"
    assert plan.rows[0].action == "add"
    assert plan.checks[0]["id"]


def test_apply_case_rows_dry_run_no_write(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    before = (pack / "evals" / "cases.yaml").read_text(encoding="utf-8")
    apply_case_rows(
        pack,
        _otlp_rows(pack),
        format_name="otlp",
        dry_run=True,
    )
    assert (pack / "evals" / "cases.yaml").read_text(encoding="utf-8") == before


def test_apply_case_rows_writes_pass_rubric(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    rows = _otlp_rows(pack)
    apply_case_rows(pack, rows, format_name="otlp")
    loaded = load_case_pack(pack)
    imported = [c for c in loaded.cases if c.id == rows[0]["id"]]
    assert len(imported) == 1
    assert imported[0].pass_rubric
    assert IMPORT_TAG in (imported[0].tags or [])


def test_apply_case_rows_conflict_fail(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    rows = _otlp_rows(pack)
    apply_case_rows(pack, rows, format_name="otlp")
    with pytest.raises(CaseImportError, match="already exists"):
        apply_case_rows(pack, rows, format_name="otlp", on_conflict="fail")
