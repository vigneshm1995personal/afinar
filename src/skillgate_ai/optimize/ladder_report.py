"""Ladder-specific report fields and shared markdown helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def fmt_pct(rate: float) -> str:
    return f"{rate * 100:.0f}%"


def fmt_models(models: Mapping[str, Any] | None) -> list[str]:
    if not models:
        return ["(none)"]
    lines: list[str] = []
    for key, val in models.items():
        if isinstance(val, dict):
            parts = ", ".join(f"{k}={v}" for k, v in val.items())
            lines.append(f"- **{key}:** {parts}")
        else:
            lines.append(f"- **{key}:** {val}")
    return lines


def apply_ladder_report_json(report: dict[str, object], state: Any, *, goal: str) -> None:
    if goal != "ladder":
        return
    lad = getattr(state, "ladder", None)
    if isinstance(lad, dict):
        report["ladder"] = lad
        models = report.get("models")
        if isinstance(models, dict):
            models["recommended_model"] = lad.get("recommended")
    of = getattr(state, "overfitting", None)
    if isinstance(of, dict):
        report["overfitting"] = of


def ladder_report_md_lines(report: Mapping[str, Any]) -> list[str]:
    lad = report.get("ladder")
    if not isinstance(lad, dict):
        return []
    rec = lad.get("recommended", "")
    lines = ["## Fix then cheapen (ladder)", f"Recommended: {rec}", ""]
    if report.get("overfitting"):
        ov = report["overfitting"]
        if isinstance(ov, dict):
            lines.append(f"## Overfitting check: {ov.get('verdict', '')}")
            for r in ov.get("reasons") or []:
                lines.append(f"- {r}")
            lines.append("")
    return lines
