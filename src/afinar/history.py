"""Append-only pack-local eval history and deploy log."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypedDict, cast

from afinar.pack_io import (
    append_pack_line,
    glob_pack_files,
    is_pack_file,
    read_pack_text,
)
from afinar.paths import pack_file_at

HISTORY_DIR = "evals/history"
DEPLOY_REL = "evals/deploys.jsonl"
HUMAN_VERDICT_KIND = "human_verdict"
NO_SKILL_BASELINE_KIND = "no_skill_baseline"
HUMAN_NOTE_MAX = 500
_HUMAN_CHOICES = frozenset({"pass", "fail"})
_ARMS = frozenset({"before", "after"})


class HumanVerdict(TypedDict):
    verdict: Literal["pass", "fail"] | None
    by: str | None
    at: str
    note: str | None
    case_id: str | None
    arm: Literal["before", "after"] | None


def _local_now() -> datetime:
    return datetime.now().astimezone()


def history_dir(pack_root: str | Path) -> Path:
    return pack_file_at(pack_root, HISTORY_DIR)


def _read_jsonl_rel(pack_root: str | Path, rel: str) -> list[dict[str, Any]]:
    if not is_pack_file(pack_root, rel):
        return []
    try:
        text = read_pack_text(pack_root, rel)
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def make_human_verdict(
    verdict: str | None,
    *,
    by: str | None = None,
    note: str | None = None,
    case_id: str | None = None,
    arm: str | None = None,
    at: str | None = None,
) -> HumanVerdict:
    """Validated human_verdict dict. Raises ValueError on bad input."""
    if verdict is not None and verdict not in _HUMAN_CHOICES:
        raise ValueError("verdict must be pass, fail, or None")
    verdict_norm: Literal["pass", "fail"] | None
    if verdict is None:
        verdict_norm = None
    elif verdict == "pass":
        verdict_norm = "pass"
    else:
        verdict_norm = "fail"
    arm_stripped = str(arm).strip() if arm is not None else ""
    arm_norm: Literal["before", "after"] | None = None
    if arm_stripped == "before":
        arm_norm = "before"
    elif arm_stripped == "after":
        arm_norm = "after"
    elif arm_stripped:
        raise ValueError("arm must be before or after")
    note_stripped = (note or "").strip() or None
    if note_stripped is not None and len(note_stripped) > HUMAN_NOTE_MAX:
        raise ValueError("note is longer than 500 characters")
    by_stripped = (by or "").strip() or None
    case_stripped = (case_id or "").strip() or None
    return HumanVerdict(
        verdict=verdict_norm,
        by=by_stripped,
        at=at or _local_now().isoformat(),
        note=note_stripped,
        case_id=case_stripped,
        arm=arm_norm,
    )


def latest_eval(pack_root: str | Path) -> dict[str, Any] | None:
    """Newest history row, or None when this pack has never been checked."""
    rows = load_history(pack_root, limit=1)
    return rows[-1] if rows else None


def append_eval(
    pack_root: str | Path,
    *,
    run_id: str,
    passed: bool | None,
    report: Mapping[str, Any] | None = None,
    error: Mapping[str, Any] | None = None,
    config: Mapping[str, Any] | None = None,
    tryout: bool = False,
    gate_moved: bool | None = None,
    human_verdict: Mapping[str, Any] | None = None,
) -> Path | None:
    """Append one JSONL row. Returns the file path, or None on EACCES/EROFS."""
    now = _local_now()
    rel = f"{HISTORY_DIR}/{now.strftime('%Y%m%d')}.jsonl"
    from afinar.deploy_gate import infer_gate_moved

    is_tryout = tryout or bool((report or {}).get("tryout"))
    moved = infer_gate_moved(
        tryout=is_tryout,
        error=error if isinstance(error, dict) else None,
        passed=passed,
        explicit=gate_moved,
    )
    gate: str | None
    if not moved:
        gate = None
    elif passed is True:
        report_gate = str((report or {}).get("gate") or "")
        gate = "needs review" if report_gate == "needs review" else "green"
    elif passed is False:
        gate = "red"
    else:
        gate = None
    row_cost: float | None = None
    row_cost_unknown = True
    usage = (report or {}).get("usage") if isinstance(report, Mapping) else None
    if isinstance(usage, Mapping):
        raw_cost = usage.get("cost_usd")
        if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool):
            row_cost = float(raw_cost)
            row_cost_unknown = False
        elif usage.get("cost_unknown"):
            row_cost_unknown = True
    row: dict[str, object] = {
        "ts": now.isoformat(),
        "kind": "run",
        "run_id": run_id,
        "passed": passed,
        "gate": gate,
        "report": report,
        "error": error,
        "config": config,
        "tryout": is_tryout,
        "gate_moved": moved,
        "cost_usd": row_cost,
        "cost_unknown": row_cost_unknown,
    }
    if human_verdict is not None:
        row["human_verdict"] = dict(human_verdict)
    payload = json.dumps(row, ensure_ascii=True)
    return append_pack_line(pack_root, rel, f"{payload}\n")


def _row_ts(item: Mapping[str, Any]) -> datetime:
    raw = item.get("ts")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            pass
        else:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed
    return datetime.min.replace(tzinfo=UTC)


def append_no_skill_baseline(
    pack_root: str | Path,
    *,
    run_id: str,
    block: Mapping[str, object],
) -> Path | None:
    """Append a no-skill baseline block for an existing skill run_id."""
    rid = run_id.strip()
    if not rid:
        raise ValueError("run_id must not be empty")
    now = _local_now()
    rel = f"{HISTORY_DIR}/{now.strftime('%Y%m%d')}.jsonl"
    row = {
        "ts": now.isoformat(),
        "kind": NO_SKILL_BASELINE_KIND,
        "run_id": rid,
        "no_skill_baseline": dict(block),
    }
    payload = json.dumps(row, ensure_ascii=True)
    return append_pack_line(pack_root, rel, f"{payload}\n")


def require_readable_history(pack_root: str | Path) -> None:
    from afinar.errors import AfinarError
    from afinar.path_traversal import PathTraversalError
    from afinar.trusted_roots import pack_access_root

    try:
        pack_access_root(pack_root)
    except PathTraversalError as exc:
        raise AfinarError(
            str(exc),
            hint="Pass --allow-root <dir> that contains this pack.",
            exit_code=2,
        ) from exc


def load_history(
    pack_root: str | Path, *, limit: int = 50, require_readable: bool = False
) -> list[dict[str, Any]]:
    """Newest-last eval rows by ``ts``. Missing dir → empty list. Never reads the deploy log."""
    if require_readable:
        require_readable_history(pack_root)
    rows: list[dict[str, Any]] = []
    baseline_by_run: dict[str, tuple[datetime, dict[str, object]]] = {}
    for path in glob_pack_files(pack_root, HISTORY_DIR, "*.jsonl"):
        rel = f"{HISTORY_DIR}/{path.name}"
        for item in _read_jsonl_rel(pack_root, rel):
            kind = item.get("kind")
            if kind == NO_SKILL_BASELINE_KIND:
                rid = item.get("run_id")
                blob = item.get("no_skill_baseline")
                if isinstance(rid, str) and rid.strip() and isinstance(blob, dict):
                    ts = _row_ts(item)
                    prev = baseline_by_run.get(rid)
                    if prev is None or ts >= prev[0]:
                        baseline_by_run[rid] = (ts, blob)
                continue
            if kind in {"deploy", "compare", HUMAN_VERDICT_KIND}:
                continue
            if not item.get("run_id"):
                continue
            rows.append(_scrub_history_row(item))
    for row in rows:
        rid = row.get("run_id")
        if isinstance(rid, str) and rid in baseline_by_run:
            row["no_skill_baseline"] = baseline_by_run[rid][1]
    rows.sort(key=_row_ts)
    if limit > 0:
        return rows[-limit:]
    return rows


def load_all_history(pack_root: str | Path, *, require_readable: bool = False):
    """Every eval row (newest-last). Same filtering and scrubbing as ``load_history``."""
    return load_history(pack_root, limit=0, require_readable=require_readable)


def _scrub_compare_row(row: dict[str, Any]) -> dict[str, Any]:
    from afinar.compare import scrub_customer_compare_payload

    cleaned = scrub_customer_compare_payload(row)
    if row.get("ts"):
        cleaned["ts"] = row["ts"]
    cleaned.setdefault("kind", "compare")
    return cleaned


def append_compare(pack_root: str | Path, *, row: dict[str, Any]) -> Path | None:
    """Append one compare job row to pack history JSONL."""
    now = _local_now()
    rel = f"{HISTORY_DIR}/{now.strftime('%Y%m%d')}.jsonl"
    payload = dict(row)
    payload.setdefault("ts", now.isoformat())
    payload.setdefault("kind", "compare")
    line = json.dumps(_scrub_compare_row(payload), ensure_ascii=True)
    return append_pack_line(pack_root, rel, f"{line}\n")


def load_compares(pack_root: str | Path, *, limit: int = 50) -> list[dict[str, Any]]:
    """Newest-last compare rows. Does not include eval runs or deploy log."""
    rows: list[dict[str, Any]] = []
    for path in glob_pack_files(pack_root, HISTORY_DIR, "*.jsonl"):
        rel = f"{HISTORY_DIR}/{path.name}"
        for item in _read_jsonl_rel(pack_root, rel):
            if item.get("kind") != "compare" or not item.get("compare_id"):
                continue
            rows.append(_scrub_compare_row(item))
    rows.sort(key=_row_ts)
    if limit > 0:
        return rows[-limit:]
    return rows


def append_human_verdict(
    pack_root: str | Path,
    run_id: str,
    human_verdict: Mapping[str, Any],
) -> Path | None:
    """Append {"kind": "human_verdict", "run_id", "human_verdict"} to today's history file."""
    rid = run_id.strip()
    if not rid:
        raise ValueError("run_id must not be empty")
    now = _local_now()
    rel = f"{HISTORY_DIR}/{now.strftime('%Y%m%d')}.jsonl"
    row = {
        "ts": now.isoformat(),
        "kind": HUMAN_VERDICT_KIND,
        "run_id": rid,
        "human_verdict": dict(human_verdict),
    }
    payload = json.dumps(row, ensure_ascii=True)
    return append_pack_line(pack_root, rel, f"{payload}\n")


def latest_human_verdicts(
    pack_root: str | Path,
) -> dict[tuple[str, str | None], Mapping[str, Any]]:
    """Latest human_verdict per (run_id, case_id). Cleared entries keep verdict None."""
    candidates: list[tuple[datetime, int, int, Mapping[str, Any]]] = []
    paths = sorted(
        glob_pack_files(pack_root, HISTORY_DIR, "*.jsonl"),
        key=lambda p: p.name,
    )
    skip_kinds = {"deploy", "compare", HUMAN_VERDICT_KIND, NO_SKILL_BASELINE_KIND}
    for file_idx, path in enumerate(paths):
        rel = f"{HISTORY_DIR}/{path.name}"
        for line_idx, item in enumerate(_read_jsonl_rel(pack_root, rel)):
            kind = item.get("kind")
            run_id = item.get("run_id")
            if not isinstance(run_id, str) or not run_id.strip():
                continue
            hv = item.get("human_verdict")
            if kind == HUMAN_VERDICT_KIND:
                if isinstance(hv, dict):
                    candidates.append((_row_ts(item), file_idx, line_idx, item))
            elif kind not in skip_kinds and isinstance(hv, dict):
                candidates.append((_row_ts(item), file_idx, line_idx, item))
    candidates.sort(key=lambda row: (row[0], row[1], row[2]))
    latest: dict[tuple[str, str | None], Mapping[str, Any]] = {}
    for _, _, _, raw_item in candidates:
        item = cast(dict[str, Any], raw_item)
        rid = str(item["run_id"]).strip()
        raw_hv = item["human_verdict"]
        if not isinstance(raw_hv, dict):
            continue
        case_key = raw_hv.get("case_id") or None
        if isinstance(case_key, str):
            case_key = case_key.strip() or None
        value = dict(raw_hv)
        value["run_id"] = rid
        value["ts"] = item.get("ts")
        latest[(rid, case_key)] = value
    return latest


def _scrub_history_row(row: dict[str, Any]) -> dict[str, Any]:
    from afinar.scrub import scrub_browser_payload

    return scrub_browser_payload(row)


def append_deploy(
    pack_root: str | Path,
    *,
    target: str,
    status: str,
    file_count: int | None = None,
    mode: str = "local",
) -> Path | None:
    payload = json.dumps(
        {
            "ts": _local_now().isoformat(),
            "kind": "deploy",
            "target": (target or "").strip().lower(),
            "status": status,
            "file_count": file_count,
            "mode": mode,
        },
        ensure_ascii=True,
    )
    return append_pack_line(pack_root, DEPLOY_REL, f"{payload}\n")


def load_deploys(pack_root: str | Path, *, limit: int = 50) -> list[dict[str, Any]]:
    rows = _read_jsonl_rel(pack_root, DEPLOY_REL)
    rows.sort(key=_row_ts)
    if limit > 0:
        return rows[-limit:]
    return rows
