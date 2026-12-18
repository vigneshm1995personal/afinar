"""Unit tests for MCP trace_import and trace_export tools."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from test_otlp_export import _row, _stored_span, _task, _write_history

from afinar.case_import import CaseImportError
from afinar.case_pack import load_case_pack
from afinar.demo_files import ensure_demo_pdfs
from afinar.errors import AfinarError
from afinar.mcp import tools as mcp_tools
from afinar.mcp.context import McpContext
from afinar.otlp_import import OtlpImportError

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def trace_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[McpContext, Path]:
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    dest = tmp_path / "skills" / "pdf"
    shutil.copytree(ROOT / "skills" / "pdf", dest)
    ensure_demo_pdfs(dest / "evals" / "fixtures")
    ctx = McpContext.for_root(tmp_path)
    return ctx, dest


def _seed_two_runs(pack: Path) -> None:
    _write_history(
        pack,
        [
            _row(
                "run-fail-1",
                [_task("extract-hello", passed=False, spans=[_stored_span()])],
            ),
            _row(
                "run-pass-2",
                [_task("extract-hello", passed=True, spans=[_stored_span()])],
            ),
        ],
    )


def _custom_label_span(*, trace_id: str, label_value: str, skill: str = "pdf") -> dict:
    return {
        "traceId": trace_id,
        "spanId": "1111111111111111",
        "name": "eval.check",
        "kind": 1,
        "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000001000000000",
        "status": {"code": 1},
        "attributes": [
            {"key": "afinar.skill.name", "value": {"stringValue": skill}},
            {"key": "afinar.case.prompt", "value": {"stringValue": "Extract totals from PDF"}},
            {"key": "polaris.task_resolution", "value": {"stringValue": label_value}},
        ],
    }


def test_trace_export_all_runs_jsonl(trace_env: tuple[McpContext, Path]) -> None:
    ctx, dest = trace_env
    _seed_two_runs(dest)

    out = mcp_tools.trace_export(ctx, skill="pdf", out_path="exports/pdf-traces.jsonl")
    assert out["ok"] is True
    assert out["format"] == "otlp-jsonl"
    assert out["runs"] == ["run-fail-1", "run-pass-2"]
    assert out["traces"] == 2
    assert out["spans"] >= 2
    assert out["labels"] is True
    assert out["out"] == out["out_path"]
    exported_file = Path(out["out_path"])
    assert exported_file.is_file()
    assert exported_file == (ctx.root / "exports" / "pdf-traces.jsonl").resolve()
    lines = [ln for ln in exported_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == out["spans"]
    first = json.loads(lines[0])
    assert first.get("traceId")
    assert "events" in first


def test_trace_export_latest_only_and_specific_run_ids(
    trace_env: tuple[McpContext, Path],
) -> None:
    ctx, dest = trace_env
    _seed_two_runs(dest)

    latest = mcp_tools.trace_export(
        ctx,
        skill="pdf",
        out_path="exports/latest.jsonl",
        latest_only=True,
    )
    assert latest["runs"] == ["run-pass-2"]
    assert latest["traces"] == 1

    single = mcp_tools.trace_export(
        ctx,
        skill="pdf",
        out_path="exports/single.jsonl",
        run_id="run-fail-1",
    )
    assert single["runs"] == ["run-fail-1"]
    assert single["traces"] == 1

    multi = mcp_tools.trace_export(
        ctx,
        skill="pdf",
        out_path="exports/multi.jsonl",
        run_ids=["run-fail-1", "run-pass-2"],
    )
    assert multi["runs"] == ["run-fail-1", "run-pass-2"]
    assert multi["traces"] == 2


def test_trace_export_no_labels_and_otlp_json_envelope(
    trace_env: tuple[McpContext, Path],
) -> None:
    ctx, dest = trace_env
    _seed_two_runs(dest)

    out = mcp_tools.trace_export(
        ctx,
        skill="pdf",
        out_path="exports/envelope.json",
        format="otlp-json",
        run_id="run-fail-1",
        no_labels=True,
    )
    assert out["ok"] is True
    assert out["format"] == "otlp-json"
    assert out["labels"] is False
    doc = json.loads(Path(out["out_path"]).read_text(encoding="utf-8"))
    assert "resourceSpans" in doc
    spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans
    assert all("events" not in s for s in spans)


def test_trace_export_validation_and_error_cases(trace_env: tuple[McpContext, Path]) -> None:
    ctx, dest = trace_env

    with pytest.raises(AfinarError, match="No check runs to export"):
        mcp_tools.trace_export(ctx, skill="pdf", out_path="exports/empty.jsonl")

    _seed_two_runs(dest)

    with pytest.raises(AfinarError, match="format must be"):
        mcp_tools.trace_export(
            ctx,
            skill="pdf",
            out_path="exports/bad.yaml",
            format="yaml",  # type: ignore[arg-type]
        )

    with pytest.raises(AfinarError, match="not both"):
        mcp_tools.trace_export(
            ctx,
            skill="pdf",
            out_path="exports/both.jsonl",
            run_id="run-fail-1",
            run_ids=["run-pass-2"],
        )

    with pytest.raises(AfinarError, match="not both"):
        mcp_tools.trace_export(
            ctx,
            skill="pdf",
            out_path="exports/latest-and-id.jsonl",
            latest_only=True,
            run_id="run-fail-1",
        )

    with pytest.raises(AfinarError, match="No run missing-run"):
        mcp_tools.trace_export(
            ctx,
            skill="pdf",
            out_path="exports/missing.jsonl",
            run_ids=["missing-run"],
        )


def test_trace_export_workspace_path_safety(trace_env: tuple[McpContext, Path]) -> None:
    ctx, dest = trace_env
    _seed_two_runs(dest)

    # Traversal outside workspace
    with pytest.raises(AfinarError, match="project root"):
        mcp_tools.trace_export(ctx, skill="pdf", out_path="../escape.jsonl")

    # Absolute path outside workspace
    outside = ctx.root.parent / "outside-export.jsonl"
    with pytest.raises(AfinarError, match="project root"):
        mcp_tools.trace_export(ctx, skill="pdf", out_path=str(outside))

    # Inside skill pack (would alter pack fingerprint)
    with pytest.raises(AfinarError, match="outside any skill pack"):
        mcp_tools.trace_export(ctx, skill="pdf", out_path="skills/pdf/evals/exported.jsonl")

    # Inside another skill pack
    other_pack = ctx.root / "skills" / "other"
    other_pack.mkdir(parents=True)
    (other_pack / "SKILL.md").write_text("---\nname: other\n---\n", encoding="utf-8")
    with pytest.raises(AfinarError, match="outside any skill pack"):
        mcp_tools.trace_export(ctx, skill="pdf", out_path="skills/other/exported.jsonl")

    # Non-JSON/JSONL suffix (e.g., .env)
    with pytest.raises(AfinarError, match=r"\.jsonl"):
        mcp_tools.trace_export(ctx, skill="pdf", out_path=".env")

    # Directory path
    (ctx.root / "exports_dir").mkdir()
    with pytest.raises(AfinarError, match="directory"):
        mcp_tools.trace_export(ctx, skill="pdf", out_path="exports_dir")

    # Parent path is a regular file -> friendly AfinarError
    (ctx.root / "not_a_dir").write_text("file", encoding="utf-8")
    with pytest.raises(AfinarError, match="Could not write"):
        mcp_tools.trace_export(ctx, skill="pdf", out_path="not_a_dir/out.jsonl")

    # NUL byte in path -> friendly AfinarError
    with pytest.raises(AfinarError, match="NUL"):
        mcp_tools.trace_export(ctx, skill="pdf", out_path="exports/bad\x00.jsonl")

    # Symlink escaping workspace (parent dir) AND pre-existing predictable temp symlink
    if sys.platform != "win32":
        outside_dir = ctx.root.parent / f"outside-dir-{os.getpid()}"
        outside_dir.mkdir(exist_ok=True)
        link = ctx.root / "escape-link"
        link.symlink_to(outside_dir)
        with pytest.raises(AfinarError, match="project root"):
            mcp_tools.trace_export(ctx, skill="pdf", out_path="escape-link/traces.jsonl")

        outside_target = outside_dir / "victim.txt"
        outside_target.write_text("do-not-overwrite", encoding="utf-8")
        trapped_tmp = ctx.root / ".safe.jsonl.tmp"
        trapped_tmp.symlink_to(outside_target)
        res = mcp_tools.trace_export(ctx, skill="pdf", out_path="safe.jsonl")
        assert res["ok"] is True
        assert outside_target.read_text(encoding="utf-8") == "do-not-overwrite"
        assert not (ctx.root / "safe.jsonl").is_symlink()


def test_trace_export_latest_only_skips_unexportable_newest_run(
    trace_env: tuple[McpContext, Path],
) -> None:
    ctx, dest = trace_env
    _write_history(
        dest,
        [
            _row("run-good", [_task("extract-hello", passed=True, spans=[_stored_span()])]),
            {"kind": "run", "run_id": "run-errored", "ts": "2026-01-01T00:00:00Z", "report": None},
        ],
    )
    out = mcp_tools.trace_export(
        ctx,
        skill="pdf",
        out_path="exports/latest-exportable.jsonl",
        latest_only=True,
    )
    assert out["runs"] == ["run-good"]
    assert out["traces"] == 1


def test_trace_export_strips_whitespace_on_run_id(trace_env: tuple[McpContext, Path]) -> None:
    ctx, dest = trace_env
    _seed_two_runs(dest)
    out = mcp_tools.trace_export(
        ctx,
        skill="pdf",
        out_path="exports/trimmed.jsonl",
        run_id="  run-fail-1  ",
    )
    assert out["runs"] == ["run-fail-1"]


def test_trace_import_dry_run_and_apply_from_path(trace_env: tuple[McpContext, Path]) -> None:
    ctx, dest = trace_env
    _seed_two_runs(dest)
    mcp_tools.trace_export(ctx, skill="pdf", out_path="traces/runs.jsonl")

    before = (dest / "evals" / "cases.yaml").read_text(encoding="utf-8")
    dry = mcp_tools.trace_import(ctx, skill="pdf", path="traces/runs.jsonl", dry_run=True)
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["traces_total"] == 2
    assert dry["traces_failed"] == 1
    assert dry["planned"] == 1
    assert dry["imported"] == 0
    assert len(dry["rows"]) == 1
    assert dry["rows"][0]["action"] == "add"
    assert (dest / "evals" / "cases.yaml").read_text(encoding="utf-8") == before

    applied = mcp_tools.trace_import(ctx, skill="pdf", path="traces/runs.jsonl", dry_run=False)
    assert applied["ok"] is True
    assert applied["dry_run"] is False
    assert applied["planned"] == 1
    assert applied["imported"] == 1
    loaded = load_case_pack(dest)
    assert loaded is not None
    assert any(c.id == applied["rows"][0]["id"] for c in loaded.cases)


def test_trace_import_conflict_modes(trace_env: tuple[McpContext, Path]) -> None:
    ctx, dest = trace_env
    _seed_two_runs(dest)
    mcp_tools.trace_export(ctx, skill="pdf", out_path="traces/runs.jsonl")
    mcp_tools.trace_import(ctx, skill="pdf", path="traces/runs.jsonl")

    with pytest.raises(CaseImportError, match="already exists"):
        mcp_tools.trace_import(ctx, skill="pdf", path="traces/runs.jsonl", on_conflict="fail")

    skipped_dry = mcp_tools.trace_import(
        ctx,
        skill="pdf",
        path="traces/runs.jsonl",
        on_conflict="skip",
        dry_run=True,
    )
    assert skipped_dry["planned"] == 0
    assert skipped_dry["imported"] == 0
    assert skipped_dry["rows"][0]["action"] == "skip"

    replaced = mcp_tools.trace_import(
        ctx,
        skill="pdf",
        path="traces/runs.jsonl",
        on_conflict="replace",
    )
    assert replaced["planned"] == 1
    assert replaced["imported"] == 1
    assert replaced["rows"][0]["action"] == "replace"


def test_trace_import_inline_content_custom_labels_and_any_skill(
    trace_env: tuple[McpContext, Path],
) -> None:
    ctx, _dest = trace_env
    span = _custom_label_span(trace_id="a" * 32, label_value="needs_rework", skill="pdf")
    envelope = json.dumps(
        {
            "resourceSpans": [
                {"resource": {"attributes": []}, "scopeSpans": [{"scope": {}, "spans": [span]}]}
            ]
        }
    )

    # Without custom fail_labels, trace is not treated as failed
    none_failed = mcp_tools.trace_import(ctx, skill="pdf", content=envelope, dry_run=True)
    assert none_failed["traces_total"] == 1
    assert none_failed["traces_failed"] == 0
    assert none_failed["planned"] == 0
    assert none_failed["imported"] == 0

    # With custom fail_labels, trace is selected and planned
    matched = mcp_tools.trace_import(
        ctx,
        skill="pdf",
        content=envelope,
        fail_labels=["needs_rework"],
        dry_run=True,
    )
    assert matched["traces_failed"] == 1
    assert matched["planned"] == 1
    assert matched["imported"] == 0
    assert matched["source"] == "inline"

    # Different skill skipped unless any_skill=True
    other_span = _custom_label_span(trace_id="b" * 32, label_value="failed", skill="other-skill")
    other_jsonl = json.dumps(other_span) + "\n"
    skipped_other = mcp_tools.trace_import(ctx, skill="pdf", content=other_jsonl, dry_run=True)
    assert skipped_other["planned"] == 0
    assert len(skipped_other["skipped"]) == 1
    assert "other-skill" in skipped_other["skipped"][0]["reason"]

    included_other = mcp_tools.trace_import(
        ctx,
        skill="pdf",
        content=other_jsonl,
        any_skill=True,
        dry_run=True,
    )
    assert included_other["planned"] == 1


def test_trace_import_validation_and_workspace_path_safety(
    trace_env: tuple[McpContext, Path],
) -> None:
    ctx, _dest = trace_env

    with pytest.raises(AfinarError, match="Pass one of path or content"):
        mcp_tools.trace_import(ctx, skill="pdf")

    with pytest.raises(AfinarError, match="not both"):
        mcp_tools.trace_import(ctx, skill="pdf", path="a.jsonl", content="{}")

    with pytest.raises(AfinarError, match="project root"):
        mcp_tools.trace_import(ctx, skill="pdf", path="../outside.jsonl")

    with pytest.raises(AfinarError, match="project root"):
        mcp_tools.trace_import(ctx, skill="pdf", path="/etc/passwd")

    with pytest.raises(AfinarError, match="No such file"):
        mcp_tools.trace_import(ctx, skill="pdf", path="missing.jsonl")

    with pytest.raises(OtlpImportError):
        mcp_tools.trace_import(ctx, skill="pdf", content="not-json-at-all")

    with pytest.raises(AfinarError, match="UTF-8"):
        mcp_tools.trace_import(ctx, skill="pdf", content="\ud800")

    if sys.platform != "win32":
        outside_file = ctx.root.parent / f"outside-import-{os.getpid()}.jsonl"
        outside_file.write_text("{}\n", encoding="utf-8")
        link = ctx.root / "escape-import.jsonl"
        link.symlink_to(outside_file)
        with pytest.raises(AfinarError, match="project root"):
            mcp_tools.trace_import(ctx, skill="pdf", path="escape-import.jsonl")


def test_trace_import_mixed_new_and_conflicting_rows_with_skip(
    trace_env: tuple[McpContext, Path],
) -> None:
    ctx, _dest = trace_env
    span_a = _custom_label_span(trace_id="1" * 32, label_value="failed", skill="pdf")
    span_b = _custom_label_span(trace_id="2" * 32, label_value="failed", skill="pdf")
    mcp_tools.trace_import(ctx, skill="pdf", content=json.dumps(span_a) + "\n")

    both = json.dumps(span_a) + "\n" + json.dumps(span_b) + "\n"
    dry = mcp_tools.trace_import(
        ctx,
        skill="pdf",
        content=both,
        on_conflict="skip",
        dry_run=True,
    )
    assert dry["planned"] == 1
    assert dry["imported"] == 0
    assert [r["action"] for r in dry["rows"]] == ["skip", "add"]


def test_fastmcp_server_calls_trace_export_and_import(
    trace_env: tuple[McpContext, Path],
) -> None:
    pytest.importorskip("mcp")
    from mcp.server.fastmcp.exceptions import ToolError

    from afinar.mcp.server import build_server

    ctx, dest = trace_env
    _seed_two_runs(dest)
    server = build_server(ctx)

    async def _run() -> None:
        _exp_blocks, exp_data = await server.call_tool(
            "trace_export",
            {"skill": "pdf", "out_path": "traces/server-out.jsonl", "latest_only": False},
        )
        assert exp_data["ok"] is True
        assert exp_data["traces"] == 2
        assert exp_data["spans"] >= 2

        _imp_blocks, imp_data = await server.call_tool(
            "trace_import",
            {"skill": "pdf", "path": "traces/server-out.jsonl", "dry_run": True},
        )
        assert imp_data["ok"] is True
        assert imp_data["dry_run"] is True
        assert imp_data["planned"] == 1
        assert imp_data["imported"] == 0

        with pytest.raises(ToolError, match="project root"):
            await server.call_tool(
                "trace_export",
                {"skill": "pdf", "out_path": "../escape.jsonl"},
            )

    asyncio.run(_run())
