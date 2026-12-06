"""Headless run table: start a check on a worker thread, poll it, skip/kill it.

Shared by the local UI (api_runs) and the MCP server. No FastAPI.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import subprocess
import sys
import tempfile
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from skillgate_ai.compat_env import env_raw
from skillgate_ai.deploy_gate import local_gate
from skillgate_ai.errors import SkillGateError, error_payload, timeout_harness_error
from skillgate_ai.gate import run_check
from skillgate_ai.live import create_control, drop_control, get_control
from skillgate_ai.report import progress_to_dict, report_to_dict
from skillgate_ai.run_status import persist_run_status, read_run_status, runs_dir, start_heartbeat

RunRecord = dict[str, Any]

HARNESS_PREFS = frozenset({"auto", "cursor-agent", "codex", "claude"})
BUSY_MESSAGE = "A check or compare is already running."


class RunBusyError(SkillGateError):
    """Another check/compare is running in this process. Cannot run, not a fail."""

    exit_code = 2


@dataclass(frozen=True)
class RunRequest:
    skill_path: Path
    harness: str = "auto"
    checks: Sequence[Mapping[str, Any]] | None = None
    config: dict[str, Any] = field(default_factory=dict)
    tryout: bool = False
    no_judge: bool = False
    source: str = "ui"


def attach_stamped_config(record: RunRecord, report: Mapping[str, Any] | None) -> None:
    """Replace the request config with the resolved stamp so UI Result/Metrics match the run."""
    from skillgate_ai.eval_config import EvalRunConfig, customer_run_details

    stamped = report.get("config") if isinstance(report, dict) else None
    if isinstance(stamped, dict):
        merged = dict(stamped)
        cfg = EvalRunConfig.from_dict(merged)
        if cfg is not None:
            merged["label"] = customer_run_details(cfg)
        record["config"] = merged


def resolve_harness(config: Mapping[str, Any], requested: str | None) -> str:
    """config.harness_pref wins if it's a known pref, else requested, else 'auto'."""
    pref = str(config.get("harness_pref") or "").strip().lower()
    req = str(requested or "").strip().lower()
    if pref in HARNESS_PREFS:
        return pref
    return req or "auto"


class RunRegistry:
    def __init__(
        self,
        root: Path,
        *,
        runs: dict[str, RunRecord] | None = None,
        lock: threading.Lock | None = None,
        busy: Callable[[], bool] | None = None,
    ) -> None:
        self.root = root
        self.runs = runs if runs is not None else {}
        self.lock = lock if lock is not None else threading.Lock()
        self._busy_pred = busy
        self._threads: dict[str, threading.Thread] = {}
        self._procs: dict[str, subprocess.Popen[str]] = {}
        self._worker_specs: dict[str, Path] = {}
        self._heartbeat_stop: dict[str, threading.Event] = {}
        self._run_meta: dict[str, Mapping[str, Any]] = {}

    def busy(self) -> bool:
        if self._busy_pred is not None:
            return self._busy_pred()
        with self.lock:
            detached = list(self._procs)
        for run_id in detached:
            with self.lock:
                record = self.runs.get(run_id)
            self._merge_disk_status(run_id, record)
        with self.lock:
            return any(record.get("status") == "running" for record in self.runs.values())

    def set_run_meta(self, run_id: str, meta: Mapping[str, Any]) -> None:
        self._run_meta[run_id] = dict(meta)
        record = self.runs.get(run_id)
        if record is not None:
            persist_run_status(record["skill_path"], run_id, record, meta=meta)

    def start(self, request: RunRequest) -> dict[str, str]:
        if self.busy():
            raise RunBusyError(BUSY_MESSAGE)
        run_id = uuid.uuid4().hex[:12]
        checks = request.checks
        config = request.config
        tryout = request.tryout
        seed: RunRecord = {
            "id": run_id,
            "status": "running",
            "passed": None,
            "gate": None,
            "gate_decision": "pending",
            "skill": request.skill_path.name,
            "skill_path": str(request.skill_path),
            "harness": request.harness,
            "tryout": tryout,
            "completed_count": 0,
            "task_count": len(checks) if checks else None,
            "current_task_id": None,
            "error": None,
            "report": None,
            "config": config,
            "model": config.get("model"),
            "timeout_sec": config.get("timeout_sec"),
            "temperature": config.get("temperature"),
            "reasoning_effort": config.get("reasoning_effort"),
        }
        with self.lock:
            self.runs[run_id] = seed
        persist_run_status(request.skill_path, run_id, seed)
        if request.source == "mcp" and env_raw("MCP_INPROC") != "1":
            self._start_detached(run_id, request, seed)
            return {"id": run_id, "status": "running"}
        stop = threading.Event()
        self._heartbeat_stop[run_id] = stop
        start_heartbeat(request.skill_path, run_id, stop=stop)
        create_control(run_id)
        thread = threading.Thread(
            target=self._work,
            args=(run_id, request),
            name=f"skillgate-run-{run_id}",
            daemon=True,
        )
        self._threads[run_id] = thread
        thread.start()
        return {"id": run_id, "status": "running"}

    def _start_detached(self, run_id: str, request: RunRequest, seed: RunRecord) -> None:
        meta = self._run_meta.get(run_id)
        payload = {
            "run_id": run_id,
            "skill_path": str(request.skill_path),
            "root": str(self.root),
            "harness": request.harness,
            "checks": [dict(item) for item in request.checks] if request.checks else None,
            "config": dict(request.config),
            "tryout": request.tryout,
            "no_judge": request.no_judge,
            "source": request.source,
            "meta": dict(meta) if meta else {},
        }
        fd, tmp = tempfile.mkstemp(
            prefix=f"skillgate-run-{run_id}-",
            suffix=".json",
            dir=runs_dir(request.skill_path),
        )
        import os

        os.close(fd)
        spec_path = Path(tmp)
        spec_path.write_text(json.dumps(payload, ensure_ascii=True), encoding="utf-8")
        self._worker_specs[run_id] = spec_path
        # S603: spawn fixed interpreter + run_worker with pack-local spec path
        proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "skillgate_ai.run_worker", str(spec_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            text=True,
        )
        self._procs[run_id] = proc
        with self.lock:
            next_seed = dict(seed)
            next_seed["worker_pid"] = proc.pid
            self.runs[run_id] = next_seed
        persist_run_status(request.skill_path, run_id, next_seed, meta=meta)

    def _skill_path_for_run(self, run_id: str, record: RunRecord | None) -> Path | None:
        if record is not None:
            raw = record.get("skill_path")
            if raw:
                return Path(str(raw))
        spec = self._worker_specs.get(run_id)
        if spec is not None and spec.is_file():
            try:
                data = json.loads(spec.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return None
            raw = data.get("skill_path")
            if raw:
                return Path(str(raw))
        return None

    def _merge_disk_status(self, run_id: str, record: RunRecord | None) -> RunRecord | None:
        from skillgate_ai.run_status import record_from_status, status_path

        pack = self._skill_path_for_run(run_id, record)
        if pack is None:
            return record
        snapshot = read_run_status(status_path(pack, run_id))
        if snapshot is None:
            return record
        disk = record_from_status(snapshot)
        if disk is None:
            return record
        merged = {**(record or {}), **disk}
        with self.lock:
            self.runs[run_id] = merged
            proc = self._procs.get(run_id)
            if proc is not None and proc.poll() is not None:
                self._procs.pop(run_id, None)
                spec = self._worker_specs.pop(run_id, None)
                if spec is not None:
                    spec.unlink(missing_ok=True)
        return merged

    def get(self, run_id: str) -> RunRecord | None:
        with self.lock:
            record = self.runs.get(run_id)
            detached = run_id in self._procs or bool((record or {}).get("worker_pid"))
        if detached:
            record = self._merge_disk_status(run_id, record)
        elif record is None:
            pack = self._skill_path_for_run(run_id, None)
            if pack is not None:
                from skillgate_ai.run_status import record_from_status, status_path

                snapshot = read_run_status(status_path(pack, run_id))
                if snapshot is not None:
                    record = record_from_status(snapshot)
        if record is None:
            return None
        return copy.deepcopy(record)

    def _signal_detached(self, run_id: str, mode: str) -> bool:
        record = self.get(run_id)
        if record is None:
            return False
        if str(record.get("status") or "") not in ("running", "started"):
            return False
        pack = self._skill_path_for_run(run_id, record)
        if pack is None:
            return False
        from skillgate_ai.run_status import queue_control_request

        if not queue_control_request(pack, run_id, mode):
            return False
        pid = int(record.get("worker_pid") or 0)
        proc = self._procs.get(run_id)
        if proc is not None and mode == "kill":
            with contextlib.suppress(OSError):
                if proc.poll() is None:
                    proc.terminate()
            return True
        if mode == "kill" and pid > 0:
            import signal

            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGTERM)
        return True

    def skip(self, run_id: str) -> bool:
        control = get_control(run_id)
        if control is not None:
            control.request_skip()
            return True
        return self._signal_detached(run_id, "skip")

    def kill(self, run_id: str) -> bool:
        control = get_control(run_id)
        if control is not None:
            control.request_kill()
            return True
        return self._signal_detached(run_id, "kill")

    def join(self, run_id: str, timeout: float | None = None) -> bool:
        proc = self._procs.get(run_id)
        if proc is not None:
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                return False
            return proc.poll() is not None
        thread = self._threads.get(run_id)
        if thread is None:
            return True
        thread.join(timeout=timeout)
        return not thread.is_alive()

    def _work(self, run_id: str, request: RunRequest) -> None:
        record = self.runs[run_id]
        control = get_control(run_id)
        config = request.config
        tryout = request.tryout
        checks = request.checks
        try:

            def on_progress(progress) -> None:
                payload = progress_to_dict(progress)
                record["report"] = payload
                record["completed_count"] = payload.get("completed_count")
                record["task_count"] = payload.get("task_count")
                record["current_task_id"] = payload.get("current_task_id")
                record["harness"] = payload.get("harness") or record.get("harness")
                persist_run_status(
                    request.skill_path,
                    run_id,
                    record,
                    meta=self._run_meta.get(run_id),
                )

            harness = resolve_harness(config, request.harness)
            result = run_check(
                request.skill_path,
                harness=harness,
                on_progress=on_progress,
                control=control,
                run_id=run_id,
                source=request.source,
                root=self.root,
                checks=[dict(item) for item in checks] if checks else None,
                model=config.get("model"),
                timeout=config.get("timeout_sec"),
                temperature=config.get("temperature"),
                reasoning_effort=config.get("reasoning_effort"),
                tryout=tryout,
                no_judge=request.no_judge,
            )
            report = report_to_dict(result.report) if result.report is not None else None
            if report is not None and tryout:
                report["tryout"] = True
            status = "error" if result.error else "done"
            passed = None if result.report is None else result.report.passed
            final_harness = (report or {}).get("harness") or record.get("harness")
            decision, reason = local_gate(passed, status=status, tryout=tryout, report=report)
            record.update(
                {
                    "status": status,
                    "passed": passed,
                    "gate": (report or {}).get("gate"),
                    "gate_decision": decision,
                    "gate_reason": reason,
                    "error": result.error,
                    "report": report,
                    "harness": final_harness,
                    "demo_notice": result.demo_notice,
                    "tryout": tryout,
                    "exit_code": result.exit_code,
                    "completed_count": (report or {}).get("task_count"),
                    "task_count": (report or {}).get("task_count"),
                }
            )
            attach_stamped_config(record, report)
            persist_run_status(
                request.skill_path,
                run_id,
                record,
                meta=self._run_meta.get(run_id),
            )
        except Exception as exc:  # noqa: BLE001 — surface to the poller
            exit_code: int | None
            blocked = timeout_harness_error(exc)
            if blocked is not None:
                message = blocked.message
                hint = blocked.hint
                exit_code = blocked.exit_code
            else:
                message = exc.message if isinstance(exc, SkillGateError) else str(exc)
                hint = getattr(exc, "hint", None)
                exit_code = getattr(exc, "exit_code", None)
            decision, reason = local_gate(None, status="error", tryout=tryout, gate_moved=False)
            record.update(
                {
                    "status": "error",
                    "passed": None,
                    "gate": None,
                    "gate_decision": decision,
                    "gate_reason": reason,
                    "error": error_payload(exc)
                    if isinstance(exc, SkillGateError)
                    else {"message": message, "hint": hint},
                    "tryout": tryout,
                    "exit_code": exit_code,
                }
            )
            persist_run_status(
                request.skill_path,
                run_id,
                record,
                meta=self._run_meta.get(run_id),
            )
        finally:
            stop = self._heartbeat_stop.pop(run_id, None)
            if stop is not None:
                stop.set()
            self._run_meta.pop(run_id, None)
            drop_control(run_id)
