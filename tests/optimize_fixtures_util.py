"""Shared helpers for optimize payroll expanded fixture."""

from __future__ import annotations


def _expanded_sidecar():
    from pathlib import Path

    from skillgate_ai.case_pack.store import load_case_pack
    from skillgate_ai.optimize.config import load_optimize_yaml, resolve_kinds, resolve_roles

    FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
    EXPANDED = FIXTURES / "expanded" / "payroll-prep"
    sidecar = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")
    pack = load_case_pack(EXPANDED)
    assert pack is not None
    pinned = [c.id for c in pack.cases if c.status == "pinned"]
    role_map, _ = resolve_roles(
        pinned,
        traps=sidecar["roles"]["trap"],
        guards=sidecar["roles"]["guard"],
        file_roles=sidecar["roles"],
    )
    kinds = resolve_kinds(pinned, sidecar.get("kinds"))
    return EXPANDED, pack, role_map, kinds
