"""Detached check worker (outlives MCP stdio client)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from skillgate_ai.gate import run_check
from skillgate_ai.live import create_control, drop_control
from skillgate_ai.report import progress_to_dict, report_to_dict
from skillgate_ai.run_status import apply_queued_control, persist_run_status


def run_from_request(request: dict[str, Any]) -> int:
    run_id = str(request.get("run_id") or "")
    pack = Path(str(request.get("skill_path") or ""))
    root = Path(str(request.get("root") or pack.parent))
    raw_cfg = request.get("config")
    config: dict[str, Any] = dict(raw_cfg) if isinstance(raw_cfg, dict) else {}
    checks = request.get("checks")
    tryout = bool(request.get("tryout"))
    no_judge = bool(request.get("no_judge"))
    harness = str(request.get("harness") or "auto")
    meta = request.get("meta") if isinstance(request.get("meta"), dict) else {}
    record: dict[str, Any] = {
        "id": run_id,
        "status": "running",
        "passed": None,
        "skill": pack.name,
        "skill_path": str(pack),
        "harness": harness,
        "tryout": tryout,
        "config": config,
    }
    persist_run_status(pack, run_id, record, meta=meta)
    control = create_control(run_id)
    apply_queued_control(pack, run_id, control=control)

    def on_progress(progress) -> None:
        apply_queued_control(pack, run_id, control=control)
        payload = progress_to_dict(progress)
        record["report"] = payload
        record["completed_count"] = payload.get("completed_count")
        record["task_count"] = payload.get("task_count")
        persist_run_status(pack, run_id, record, meta=meta)

    try:
        result = run_check(
            pack,
            harness=harness,
            on_progress=on_progress,
            control=control,
            run_id=run_id,
            source=str(request.get("source") or "mcp"),
            root=root,
            checks=[dict(item) for item in checks] if isinstance(checks, list) else None,
            model=config.get("model"),
            timeout=config.get("timeout_sec"),
            temperature=config.get("temperature"),
            reasoning_effort=config.get("reasoning_effort"),
            tryout=tryout,
            no_judge=no_judge,
        )
        report = report_to_dict(result.report) if result.report is not None else None
        status = "error" if result.error else "done"
        passed = None if result.report is None else result.report.passed
        record.update(
            {
                "status": status,
                "passed": passed,
                "error": result.error,
                "report": report,
                "exit_code": result.exit_code,
            }
        )
        persist_run_status(pack, run_id, record, meta=meta)
        return int(result.exit_code)
    finally:
        drop_control(run_id)


def main(argv: list[str] | None = None) -> None:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1:
        raise SystemExit(2)
    request = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    code = run_from_request(request)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
