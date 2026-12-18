"""case_import plan/apply_case_rows for OTLP rows (§4.7)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_otlp_export import _pack, _row, _stored_span, _task, _write_history

from afinar.case_import import CaseImportError, apply_case_rows, plan_case_import, plan_case_rows
from afinar.case_pack import load_case_pack
from afinar.otlp_export import collect_export, render_jsonl
from afinar.otlp_import import IMPORT_TAG, case_rows, select_traces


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


def test_plan_case_import_jsonl_matches_plan_case_rows(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    rows = _otlp_rows(pack)
    jsonl = "\n".join(json.dumps(r) for r in rows).encode("utf-8")
    via_import = plan_case_import(pack, jsonl, filename="rows.jsonl")
    via_rows = plan_case_rows(pack, rows, format_name="otlp", on_conflict="fail")
    assert via_import.format == "jsonl"
    assert via_rows.format == "otlp"
    assert [r.id for r in via_import.rows] == [r.id for r in via_rows.rows]
    assert via_import.checks[0]["tags"] == via_rows.checks[0]["tags"]
    assert via_import.checks[0]["pass_rubric"] == via_rows.checks[0]["pass_rubric"]


def test_apply_case_rows_skip_and_replace(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    rows = _otlp_rows(pack)
    apply_case_rows(pack, rows, format_name="otlp", on_conflict="skip")
    first_prompt = load_case_pack(pack).cases[-1].prompt
    changed = [{**rows[0], "prompt": "Updated prompt from OTLP"}]
    apply_case_rows(pack, changed, format_name="otlp", on_conflict="skip")
    assert load_case_pack(pack).cases[-1].prompt == first_prompt
    apply_case_rows(pack, changed, format_name="otlp", on_conflict="replace")
    assert load_case_pack(pack).cases[-1].prompt == "Updated prompt from OTLP"


def test_plan_case_import_csv_tags_unchanged(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    content = (
        b"id,prompt,expected,output,input\ncsv-otlp-smoke,List files,,,evals/fixtures/hello.pdf\n"
    )
    plan = plan_case_import(pack, content, filename="rows.csv")
    check = plan.checks[0]
    assert "tags" not in check or check.get("tags") is None
