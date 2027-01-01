"""MCP optimize_skill tool implementation."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from typing_extensions import TypedDict

from afinar.compat_paths import state_dir_under
from afinar.errors import AfinarError
from afinar.mcp.context import McpContext, resolve_pack, resolve_workspace_path
from afinar.optimize.models import OptimizeConfig
from afinar.optimize.run import run_optimize
from afinar.path_traversal import PathTraversalError
from afinar.paths import is_skill_pack, require_under


class OptimizeSkillResult(TypedDict):
    ok: bool
    status: str
    exit_code: int
    stopped_reason: str
    out_dir: str
    optimized_skill_path: str | None
    pack_path: str | None
    diff_path: str | None
    report_path: str | None
    command: str
    agent_model: str | None
    optimizer_model: str | None
    before_run_ids: list[str]
    after_run_ids: list[str]
    delta_command: str | None
    filing_ready_command: str | None
    report: dict[str, object] | None
    plan: dict[str, object] | None


def _inside_any_skill_pack(target: Path, *, root: Path, current_pack: Path) -> bool:
    resolved_target = target.resolve()
    if resolved_target.is_relative_to(current_pack.resolve()):
        return True
    resolved_root = root.resolve()
    for ancestor in (resolved_target, *resolved_target.parents):
        if (ancestor / "SKILL.md").is_file() or is_skill_pack(ancestor):
            return True
        if ancestor == resolved_root:
            break
    return False


def optimize_skill(
    ctx: McpContext,
    *,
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
    pack = resolve_pack(ctx, skill)
    if out_dir is not None:
        resolved_out = resolve_workspace_path(ctx, out_dir, label="out_dir")
    else:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        resolved_out = state_dir_under(ctx.root) / "optimize" / f"{pack.name}-{stamp}"
    try:
        resolved_out = require_under(ctx.root, resolved_out)
    except PathTraversalError as exc:
        raise AfinarError(
            f"out_dir must stay inside the project root ({ctx.root}).", exit_code=2
        ) from exc
    if _inside_any_skill_pack(resolved_out, root=ctx.root, current_pack=pack):
        raise AfinarError(
            "out_dir must be outside any skill pack (writing inside changes its fingerprint).",
            exit_code=2,
        )

    cmd_parts = [f"mcp:optimize_skill(skill={skill!r}"]
    if harness != "auto":
        cmd_parts.append(f"harness={harness!r}")
    if model:
        cmd_parts.append(f"model={model!r}")
    if optimizer_harness:
        cmd_parts.append(f"optimizer_harness={optimizer_harness!r}")
    if optimizer_model:
        cmd_parts.append(f"optimizer_model={optimizer_model!r}")
    cmd_parts.append(f"max_rounds={max_rounds}")
    cmd_parts.append(f"verify_runs={verify_runs}")
    cmd_parts.append(f"holdout={holdout}")
    cmd_parts.append(f"seed={seed}")
    if trap:
        cmd_parts.append(f"trap={trap!r}")
    if guard:
        cmd_parts.append(f"guard={guard!r}")
    if dry_run:
        cmd_parts.append("dry_run=True")
    command = ", ".join(cmd_parts) + ")"

    cfg = OptimizeConfig(
        pack=pack,
        out=resolved_out,
        root=ctx.root,
        harness=None if harness == "auto" else harness,
        model=model,
        optimizer_harness=None if optimizer_harness in (None, "auto") else optimizer_harness,
        optimizer_model=optimizer_model,
        max_rounds=max_rounds,
        verify_runs=verify_runs,
        holdout=holdout,
        seed=seed,
        timeout=timeout_sec,
        no_judge=no_judge,
        trap=tuple(trap or ()),
        guard=tuple(guard or ()),
        dry_run=dry_run,
        command=command,
        source="mcp",
    )
    outcome = run_optimize(cfg)
    report = outcome.report or None
    plan = outcome.plan
    raw_before = report.get("before_run_ids") if report else None
    raw_after = report.get("after_run_ids") if report else None
    before_ids = [str(x) for x in raw_before] if isinstance(raw_before, list) else []
    after_ids = [str(x) for x in raw_after] if isinstance(raw_after, list) else []
    return {
        "ok": outcome.exit_code == 0,
        "status": outcome.status,
        "exit_code": outcome.exit_code,
        "stopped_reason": outcome.stopped_reason,
        "out_dir": str(outcome.out_dir),
        "optimized_skill_path": (
            str(report["optimized_skill_path"])
            if report and report.get("optimized_skill_path")
            else None
        ),
        "pack_path": str(report["pack_path"]) if report and report.get("pack_path") else None,
        "diff_path": str(report["diff_path"]) if report and report.get("diff_path") else None,
        "report_path": str(outcome.out_dir / "report.json") if report else None,
        "command": command,
        "agent_model": (
            str(report["agent_model"]) if report and report.get("agent_model") else model
        ),
        "optimizer_model": (
            str(report["optimizer_model"])
            if report and report.get("optimizer_model")
            else optimizer_model
        ),
        "before_run_ids": before_ids,
        "after_run_ids": after_ids,
        "delta_command": (
            str(report["delta_command"]) if report and report.get("delta_command") else None
        ),
        "filing_ready_command": (
            str(report["filing_ready_command"])
            if report and report.get("filing_ready_command")
            else None
        ),
        "report": report,
        "plan": plan,
    }
