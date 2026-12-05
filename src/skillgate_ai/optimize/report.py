"""Optimize report JSON and output files."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from skillgate_ai import __version__
from skillgate_ai.optimize.editable import EditableSet, changed_paths

Label = Literal["RECOMMENDED", "NOT RECOMMENDED (likely overfit)", "NO IMPROVEMENT"]


def build_report(state: Any) -> dict[str, object]:
    cfg = state.cfg
    return {
        "schema": 2,
        "tool": "skillgate optimize",
        "version": __version__,
        "status": state.status,
        "label": None,
        "exit_code": 1,
        "mode": "candidate" if cfg.candidate_path else "agent",
        "goal": cfg.goal,
        "skill": cfg.pack.name,
        "source_pack": str(cfg.pack.resolve()),
        "out_dir": str(cfg.out.resolve()),
        "out_is_default": cfg.out_is_default,
        "stopped_reason": state.stopped_reason,
        "runs": {
            "requested": state.runs.requested,
            "effective": state.runs.effective,
            "explicit": state.runs.explicit,
            "reduced_for_budget": state.runs.reduced_for_budget,
            "tried": list(state.runs.tried),
        },
        "settings": {
            "holdout": cfg.holdout,
            "seed": cfg.seed,
            "min_cases": cfg.min_cases,
            "max_diff_lines": cfg.max_diff_lines,
            "max_diff_ratio": cfg.max_diff_ratio,
            "min_effect": cfg.min_effect,
            "overfit_gap": cfg.overfit_gap,
            "patience": cfg.patience,
            "max_rounds": cfg.max_rounds,
            "turns_per_round": cfg.turns_per_round,
        },
        "weakened_gates": list(cfg.weakened_gates),
        "warnings": list(state.warnings),
        "normalization": {
            "notes": list(state.normalization.notes),
            "excluded_dirs": list(state.normalization.excluded_dirs),
        },
        "editable_set": {
            "files": list(state.editable.files.keys()),
            "total_lines": state.editable.total_lines,
            "not_editable": list(state.editable.not_editable),
        },
        "accepted": [],
        "rejected": [],
        "outputs": [],
        "spend": {"cap_usd": cfg.budget_usd, "spent_usd": state.ledger.spent_usd},
        "source_unchanged": True,
    }


def render_report_md(report: Mapping[str, Any]) -> str:
    lines = ["# skillgate optimize report", f"**Status:** {report.get('status')}", ""]
    for key in ("warnings", "weakened_gates"):
        vals = report.get(key) or []
        if vals:
            lines.append(f"## {key}")
            lines.extend(f"- {v}" for v in vals)
            lines.append("")
    return "\n".join(lines) + "\n"


def output_files(original: EditableSet, final: Mapping[str, str]) -> dict[str, str]:
    out = {"optimized/SKILL.md": final["SKILL.md"]}
    for rel in changed_paths(original.files, final):
        if rel != "SKILL.md":
            out[f"optimized/{rel}"] = final[rel]
    return out


def write_outputs(
    out: Path, *, files: Mapping[str, str], diff: str, report: Mapping[str, Any]
) -> None:
    tmp = out.parent / f"{out.name}.tmp-{uuid.uuid4().hex[:6]}"
    tmp.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        dest = tmp / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    (tmp / "optimized").mkdir(exist_ok=True)
    (tmp / "optimized/combined.diff").write_text(diff, encoding="utf-8")
    (tmp / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (tmp / "report.md").write_text(render_report_md(report), encoding="utf-8")
    if out.exists():
        import shutil

        shutil.rmtree(out)
    os.replace(tmp, out)
