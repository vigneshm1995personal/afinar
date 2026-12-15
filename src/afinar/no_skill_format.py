"""CLI formatting for no-skill baseline blocks."""

from __future__ import annotations

from typing import cast

from afinar.no_skill_types import ArmMetricsDict, NoSkillBaselineDict


def _fmt_cell(value: object | None, *, kind: str) -> str:
    if value is None:
        return "n/a"
    if kind == "quality":
        return f"{cast(float, value):.0f}%"
    if kind == "quality_delta":
        return f"{cast(float, value):+.1f}"
    if kind == "wall":
        return f"{cast(float, value):.1f}s"
    if kind == "wall_delta":
        return f"{cast(float, value):+.1f}s"
    if kind == "tokens":
        return f"{cast(int, value):,}"
    if kind == "tokens_delta":
        return f"{cast(int, value):+,}"
    if kind == "cost":
        return f"${cast(float, value):.4f}"
    if kind == "cost_delta":
        v = cast(float, value)
        return f"+${v:.4f}" if v >= 0 else f"-${abs(v):.4f}"
    return str(value)


def _cost_cell(metrics: ArmMetricsDict) -> str:
    note = metrics.get("cost_note")
    if note and note != "unknown":
        return str(note)
    if metrics.get("cost_usd") is None:
        return "n/a"
    return _fmt_cell(metrics.get("cost_usd"), kind="cost")


def format_metrics_line(label: str, metrics: ArmMetricsDict) -> str:
    wall = metrics.get("wall_sec")
    wall_s = "n/a" if wall is None else f"{wall:.1f}s"
    tin = metrics.get("tokens_in")
    tout = metrics.get("tokens_out")
    tin_s = "n/a" if tin is None else f"{tin:,}"
    tout_s = "n/a" if tout is None else f"{tout:,}"
    return f"{label}: wall {wall_s} · tokens in {tin_s} · out {tout_s} · cost {_cost_cell(metrics)}"


def format_no_skill_block(block: NoSkillBaselineDict) -> str:
    status = block["status"]
    if status == "skipped":
        if block.get("reason") == "skill_arm_error":
            return "No-skill baseline skipped: the skill run did not finish."
        return "No-skill baseline skipped."
    if status == "unavailable":
        lines = ["No-skill baseline (comparison only — does not change the gate)"]
        msg = block.get("message") or "unavailable"
        lines.append(f"No-skill baseline unavailable: {msg}")
        return "\n".join(lines)
    if status != "ok":
        return ""
    skill = block.get("skill")
    none = block.get("no_skill")
    deltas = block.get("deltas")
    if not skill or not none or not deltas:
        return ""
    header = "No-skill baseline (comparison only — does not change the gate)"
    table_head = (
        "arm        | quality | wall     | tokens in | tokens out | cost (agent+judge)\n"
        "---        | ---     | ---      | ---       | ---        | ---"
    )
    rows = [
        "skill      | "
        + " | ".join(
            [
                _fmt_cell(skill["pass_rate_pct"], kind="quality"),
                _fmt_cell(skill["metrics"].get("wall_sec"), kind="wall"),
                _fmt_cell(skill["metrics"].get("tokens_in"), kind="tokens"),
                _fmt_cell(skill["metrics"].get("tokens_out"), kind="tokens"),
                _cost_cell(skill["metrics"]),
            ]
        ),
        "no skill   | "
        + " | ".join(
            [
                _fmt_cell(none["pass_rate_pct"], kind="quality"),
                _fmt_cell(none["metrics"].get("wall_sec"), kind="wall"),
                _fmt_cell(none["metrics"].get("tokens_in"), kind="tokens"),
                _fmt_cell(none["metrics"].get("tokens_out"), kind="tokens"),
                _cost_cell(none["metrics"]),
            ]
        ),
        "delta      | "
        + " | ".join(
            [
                _fmt_cell(deltas.get("quality_pts"), kind="quality_delta"),
                _fmt_cell(deltas.get("wall_sec"), kind="wall_delta"),
                _fmt_cell(deltas.get("tokens_in"), kind="tokens_delta"),
                _fmt_cell(deltas.get("tokens_out"), kind="tokens_delta"),
                (
                    "n/a"
                    if deltas.get("cost_usd") is None
                    else _fmt_cell(deltas.get("cost_usd"), kind="cost_delta")
                ),
            ]
        ),
    ]
    lines = [header, table_head, *rows]
    cache = block["cache"]
    if cache.get("cached") and cache.get("note"):
        lines.append(str(cache["note"]))
    extra = block.get("extra_cost_usd_this_run")
    if not cache.get("cached") and extra is not None:
        lines.append(f"No-skill run cost ${extra:.4f} this run.")
    warning = block.get("warning")
    if warning:
        lines.append(warning)
    return "\n".join(lines)
