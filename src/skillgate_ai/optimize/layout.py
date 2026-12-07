"""Optimize run layout and workspace guards."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from skillgate_ai.judge_settings import save_judge_settings
from skillgate_ai.sandbox import safe_workspace_parent
from skillgate_ai.workspace_guard import WorkspaceEscapeError, raise_if_workspace_escaped


@dataclass(frozen=True)
class OptimizeLayout:
    run_root: Path
    agent_ws: Path
    vault: Path
    eval_root: Path
    judge_ws: Path
    results: Path
    mcp_slot: Path
    eval_slots: tuple[Path, ...]
    protected: tuple[Path, ...]


def create_layout(source_pack: Path, project: Path, out: Path, *, slots: int = 1) -> OptimizeLayout:
    source_pack = source_pack.resolve()
    project = project.resolve()
    out = out.resolve()
    protected: list[Path] = [source_pack, project, out, project / ".skillgate" / "optimize"]
    parent = source_pack.parent
    if parent.name == "skills":
        protected.append(parent)
    protected.extend([project / ".skillgate" / "optimize"])
    run_root = safe_workspace_parent(protected) / f"skillgate-opt-{uuid.uuid4().hex[:8]}"
    run_root.mkdir(mode=0o700, parents=True)
    agent_ws = run_root / "agent-ws"
    vault = run_root / "vault"
    eval_root = run_root / "eval"
    judge_ws = run_root / "judge-ws"
    results = run_root / "results"
    mcp_slot = eval_root / ".skillgate" / "optimize-mcp"
    n_slots = max(1, int(slots))
    extras = tuple(eval_root / f"eval-{k}" for k in range(2, n_slots + 1))
    eval_slots = (eval_root, *extras)
    for p in (agent_ws, vault, eval_root, judge_ws, results, mcp_slot, *eval_slots):
        p.mkdir(parents=True, exist_ok=True)
    prot = tuple(
        dict.fromkeys(
            p.resolve() for p in protected + [vault, eval_root, results, agent_ws, run_root]
        )
    )
    return OptimizeLayout(
        run_root=run_root,
        agent_ws=agent_ws,
        vault=vault,
        eval_root=eval_root,
        judge_ws=judge_ws,
        results=results,
        mcp_slot=mcp_slot,
        eval_slots=eval_slots,
        protected=prot,
    )


def guard_cli_turn(
    cli: str,
    stdout: str,
    workspace: Path,
    layout: OptimizeLayout,
    *,
    escape_role: str | None = None,
) -> None:
    try:
        raise_if_workspace_escaped(cli, stdout, workspace, protected_roots=layout.protected)
    except WorkspaceEscapeError as exc:
        if escape_role:
            exc.optimize_escape_role = escape_role  # type: ignore[attr-defined]  # escape metadata
        raise


@contextmanager
def eval_env(layout: OptimizeLayout, *, isolate_mcp: bool = True) -> Iterator[None]:
    from skillgate_ai.optimize.isolation import mcp_isolation_scope

    prev = os.environ.get("SKILLGATE_ROOT")
    os.environ["SKILLGATE_ROOT"] = str(layout.eval_root)
    with mcp_isolation_scope(layout.mcp_slot, enabled=isolate_mcp):
        try:
            yield
        finally:
            if prev is None:
                os.environ.pop("SKILLGATE_ROOT", None)
            else:
                os.environ["SKILLGATE_ROOT"] = prev


def eval_train_judge_display(layout: OptimizeLayout) -> str:
    """Train judge label from settings written under ``layout.eval_root``."""
    from skillgate_ai.judge_settings import load_project_judge_settings
    from skillgate_ai.optimize.models import resolve_judge_model

    settings = load_project_judge_settings(layout.eval_root)
    provider = (settings.provider or "jev").strip().lower() or "jev"
    if settings.model:
        return settings.model
    return resolve_judge_model(provider, None) or provider


def _write_eval_judge_root(root: Path, judge: str, *, source_project: Path | None = None) -> None:
    from skillgate_ai.judge_settings import load_project_judge_settings

    provider = (judge or "jev").strip().lower() or "jev"
    project_settings = None
    if source_project is not None:
        ps = load_project_judge_settings(source_project.resolve())
        ps_provider = (ps.provider or "").strip().lower()
        if ps.chosen and ps_provider == provider:
            project_settings = ps
    if project_settings is not None:
        save_judge_settings(
            root,
            provider=provider,
            region=project_settings.region,
            model=project_settings.model,
            base_url=project_settings.base_url,
            decisions_path=project_settings.decisions_path,
            key_env=list(project_settings.key_env),
            account_id=project_settings.account_id,
        )
        return
    save_judge_settings(root, provider=provider)


def write_eval_judge(
    layout: OptimizeLayout, judge: str, *, source_project: Path | None = None
) -> None:
    roots = layout.eval_slots or (layout.eval_root,)
    for root in roots:
        _write_eval_judge_root(root, judge, source_project=source_project)
