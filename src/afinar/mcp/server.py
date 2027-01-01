"""FastMCP stdio server (only module that imports the MCP SDK)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, TypeVar

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from afinar.errors import AfinarError
from afinar.mcp import tools as mcp_tools
from afinar.mcp.context import McpContext
from afinar.mcp.optimize import OptimizeSkillResult
from afinar.mcp.stdio_guard import ProtocolStreams
from afinar.mcp.traces import TraceExportResult, TraceImportResult

SERVER_INSTRUCTIONS = (
    "Local Afinar AI. Tools act on skill packs under the project root. "
    "dataset_get is compact; use case_get for one case in full. "
    "Start a check with check_start, then poll check_poll until status is not 'running'. "
    "Then use report_get for the full report. One check at a time. "
    "Partial case_ids run as tryouts and never move the Deploy gate. "
    "Use trace_import to turn failed OTLP traces into checks and "
    "trace_export to export runs as OTLP."
)

_F = TypeVar("_F", bound=Callable[..., dict[str, Any]])
_R = TypeVar("_R")


def _render(exc: AfinarError) -> str:
    if exc.hint:
        return f"{exc.message}\nHint: {exc.hint}"
    return exc.message


def _call(ctx: McpContext, fn: Callable[..., dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
    try:
        return fn(ctx, **kwargs)
    except AfinarError as exc:
        raise ToolError(_render(exc)) from exc


def _call_typed(ctx: McpContext, fn: Callable[..., _R], **kwargs: object) -> _R:
    try:
        return fn(ctx, **kwargs)
    except AfinarError as exc:
        raise ToolError(_render(exc)) from exc


def build_server(ctx: McpContext) -> FastMCP:
    server = FastMCP("afinar", instructions=SERVER_INSTRUCTIONS)

    @server.tool()
    def validate_skill(skill: str) -> dict[str, Any]:
        """Validate a skill pack (strict SKILL.md + cases)."""
        return _call(ctx, mcp_tools.validate_skill, skill=skill)

    @server.tool()
    def dataset_scaffold(
        skill: str | None = None,
        name: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Create starter cases for a skill or scaffold a new skill under skills/."""
        return _call(ctx, mcp_tools.dataset_scaffold, skill=skill, name=name, force=force)

    @server.tool()
    def dataset_get(skill: str, include_files: bool = False) -> dict[str, Any]:
        """Return the eval dataset for a skill (compact by default).

        Pass include_files=true for file text, or use case_get for one case.
        """
        return _call(ctx, mcp_tools.dataset_get, skill=skill, include_files=include_files)

    @server.tool()
    def case_get(skill: str, case_id: str) -> dict[str, Any]:
        """Return one check case in full (prompt, fixtures, golden, tool_checks)."""
        return _call(ctx, mcp_tools.case_get, skill=skill, case_id=case_id)

    @server.tool()
    def case_add(
        skill: str,
        prompt: str,
        case_id: str | None = None,
        expected: str | None = None,
        output_path: str | None = None,
        should_trigger: bool = True,
        inputs: list[str] | None = None,
        output_optional: bool = False,
        force: bool = False,
        tool_checks: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Add one check case. Optional tool_checks (must_call needs should_trigger)."""
        return _call(
            ctx,
            mcp_tools.case_add,
            skill=skill,
            prompt=prompt,
            case_id=case_id,
            expected=expected,
            output_path=output_path,
            should_trigger=should_trigger,
            inputs=inputs,
            output_optional=output_optional,
            force=force,
            tool_checks=tool_checks,
        )

    @server.tool()
    def case_edit(
        skill: str,
        case_id: str,
        prompt: str | None = None,
        expected: str | None = None,
        output_path: str | None = None,
        output_optional: bool | None = None,
        tool_checks: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Edit a check. tool_checks: omit/null unchanged, {} clears, object replaces block."""
        return _call(
            ctx,
            mcp_tools.case_edit,
            skill=skill,
            case_id=case_id,
            prompt=prompt,
            expected=expected,
            output_path=output_path,
            output_optional=output_optional,
            tool_checks=tool_checks,
        )

    @server.tool()
    def pack_tool_checks_set(
        skill: str,
        tool_checks: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Replace pack-level tool_checks. Pass null or {} to clear."""
        return _call(ctx, mcp_tools.pack_tool_checks_set, skill=skill, tool_checks=tool_checks)

    @server.tool()
    def case_remove(skill: str, case_id: str) -> dict[str, Any]:
        """Remove a check case from a skill pack."""
        return _call(ctx, mcp_tools.case_remove, skill=skill, case_id=case_id)

    @server.tool()
    def case_import(
        skill: str,
        content: str,
        format: Literal["csv", "jsonl", "yaml"] | None = None,
        filename: str | None = None,
        on_conflict: Literal["fail", "skip", "replace"] = "fail",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Bulk-import check cases from CSV, JSONL, or YAML."""
        return _call(
            ctx,
            mcp_tools.case_import,
            skill=skill,
            content=content,
            format=format,
            filename=filename,
            on_conflict=on_conflict,
            dry_run=dry_run,
        )

    @server.tool()
    def check_start(
        skill: str,
        harness: Literal["auto", "cursor-agent", "codex", "claude"] = "auto",
        case_ids: list[str] | None = None,
        tryout: bool = False,
        no_judge: bool = False,
        model: str | None = None,
        timeout_sec: int | None = None,
    ) -> dict[str, Any]:
        """Start a check (one at a time). Official vs tryout semantics; see docs/mcp.md."""
        return _call(
            ctx,
            mcp_tools.check_start,
            skill=skill,
            harness=harness,
            case_ids=case_ids,
            tryout=tryout,
            no_judge=no_judge,
            model=model,
            timeout_sec=timeout_sec,
        )

    @server.tool()
    def check_poll(
        run_id: str,
        include_report: bool = False,
        wait_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Poll an in-flight or finished check run. Optional wait_seconds (max 120)."""
        return _call(
            ctx,
            mcp_tools.check_poll,
            run_id=run_id,
            include_report=include_report,
            wait_seconds=wait_seconds,
        )

    @server.tool()
    def check_cancel(
        run_id: str,
        mode: Literal["kill", "skip"] = "kill",
    ) -> dict[str, Any]:
        """Request kill or skip on a running check."""
        return _call(ctx, mcp_tools.check_cancel, run_id=run_id, mode=mode)

    @server.tool()
    def report_latest(skill: str) -> dict[str, Any]:
        """Return the latest saved eval run for a skill, if any."""
        return _call(ctx, mcp_tools.report_latest, skill=skill)

    @server.tool()
    def report_get(
        run_id: str,
        skill: str | None = None,
        include_report: bool = False,
    ) -> dict[str, Any]:
        """Return one run. Compact summary by default; include_report for full payload."""
        return _call(
            ctx,
            mcp_tools.report_get,
            run_id=run_id,
            skill=skill,
            include_report=include_report,
        )

    @server.tool()
    def baseline_compare(
        skill: str,
        baseline_skill: str | None = None,
        no_judge: bool = False,
    ) -> dict[str, Any]:
        """With/without skill baseline table (same as afinar check --baseline)."""
        return _call(
            ctx,
            mcp_tools.baseline_compare,
            skill=skill,
            baseline_skill=baseline_skill,
            no_judge=no_judge,
        )

    @server.tool()
    def version_compare(
        skill: str,
        baseline_skill: str,
        skill_version: str | None = None,
        no_judge: bool = False,
    ) -> dict[str, Any]:
        """Compare baseline skill, current skill, and no-skill arms (delta)."""
        return _call(
            ctx,
            mcp_tools.version_compare,
            skill=skill,
            baseline_skill=baseline_skill,
            skill_version=skill_version,
            no_judge=no_judge,
        )

    @server.tool()
    def trace_import(
        skill: str,
        path: str | None = None,
        content: str | None = None,
        include_all: bool = False,
        on_conflict: Literal["fail", "skip", "replace"] = "fail",
        fail_labels: list[str] | None = None,
        any_skill: bool = False,
        dry_run: bool = False,
    ) -> TraceImportResult:
        """Import failed OTLP traces (JSON/JSONL path or content) into regression checks."""
        return _call_typed(
            ctx,
            mcp_tools.trace_import,
            skill=skill,
            path=path,
            content=content,
            include_all=include_all,
            on_conflict=on_conflict,
            fail_labels=fail_labels,
            any_skill=any_skill,
            dry_run=dry_run,
        )

    @server.tool()
    def trace_export(
        skill: str,
        out_path: str,
        format: Literal["otlp-jsonl", "otlp-json"] = "otlp-jsonl",
        run_id: str | None = None,
        run_ids: list[str] | None = None,
        latest_only: bool = False,
        no_labels: bool = False,
    ) -> TraceExportResult:
        """Export check runs for a skill as OTLP JSONL/JSON to a workspace file outside the pack."""
        return _call_typed(
            ctx,
            mcp_tools.trace_export,
            skill=skill,
            out_path=out_path,
            format=format,
            run_id=run_id,
            run_ids=run_ids,
            latest_only=latest_only,
            no_labels=no_labels,
        )

    @server.tool()
    def optimize_skill(
        skill: str,
        out_dir: str | None = None,
        harness: Literal["auto", "cursor-agent", "codex", "claude"] = "auto",
        model: str | None = None,
        optimizer_harness: Literal["auto", "cursor-agent", "codex", "claude"] | None = None,
        optimizer_model: str | None = None,
        max_rounds: int = 3,
        verify_runs: int = 1,
        holdout: float = 0.3,
        seed: int = 0,
        trap: list[str] | None = None,
        guard: list[str] | None = None,
        timeout_sec: int | None = None,
        no_judge: bool = False,
        dry_run: bool = False,
    ) -> OptimizeSkillResult:
        """Propose a fixed SKILL.md from failing cases and verify before/after with held-out."""
        return _call_typed(
            ctx,
            mcp_tools.optimize_skill,
            skill=skill,
            out_dir=out_dir,
            harness=harness,
            model=model,
            optimizer_harness=optimizer_harness,
            optimizer_model=optimizer_model,
            max_rounds=max_rounds,
            verify_runs=verify_runs,
            holdout=holdout,
            seed=seed,
            trap=trap,
            guard=guard,
            timeout_sec=timeout_sec,
            no_judge=no_judge,
            dry_run=dry_run,
        )

    @server.tool()
    def doctor() -> dict[str, Any]:
        """Report agents, keys (booleans only), and whether checks can start."""
        return _call(ctx, mcp_tools.doctor)

    return server


def serve(root: Path) -> None:
    import anyio

    from afinar.mcp.stdio_guard import install

    streams = install()
    server = build_server(McpContext.for_root(root))
    anyio.run(_run_stdio, server, streams)


async def _run_stdio(server: FastMCP, streams: ProtocolStreams) -> None:
    import anyio
    from mcp.server.stdio import stdio_server

    # FastMCP.run(transport="stdio") delegates to _mcp_server; pin checked in tests.
    low = server._mcp_server  # noqa: SLF001 - intentional mirror of FastMCP.run_stdio_async
    async with stdio_server(
        stdin=anyio.wrap_file(streams.stdin),
        stdout=anyio.wrap_file(streams.stdout),
    ) as (read_stream, write_stream):
        await low.run(read_stream, write_stream, low.create_initialization_options())
