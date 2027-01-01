from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from afinar.demo_files import ensure_demo_pdfs
from afinar.engine import SuiteReport, TaskReport
from afinar.errors import SkillGateError
from afinar.live import reset_controls
from afinar.run_registry import RunBusyError, RunRegistry, RunRequest, resolve_harness
from afinar.scorers import Score

ROOT = Path(__file__).resolve().parents[1]

UI_SEED_KEYS = [
    "id",
    "status",
    "passed",
    "gate",
    "gate_decision",
    "skill",
    "skill_path",
    "harness",
    "tryout",
    "completed_count",
    "task_count",
    "current_task_id",
    "error",
    "report",
    "config",
    "model",
    "timeout_sec",
    "temperature",
    "reasoning_effort",
]


@pytest.fixture(autouse=True)
def _reset_live() -> None:
    reset_controls()


def _pdf_pack(tmp_path: Path) -> Path:
    dest = tmp_path / "skills" / "pdf"
    shutil.copytree(ROOT / "skills" / "pdf", dest)
    ensure_demo_pdfs(dest / "evals" / "fixtures")
    return dest


def _fake_suite(dest: Path) -> SuiteReport:
    task = TaskReport(
        task_id="should-trigger-1",
        prompt="demo",
        expect_skill="pdf",
        passed=True,
        scores=[
            Score(
                scorer="skill_trigger",
                passed=True,
                detail="Triggered `pdf`",
                expected="pdf",
                actual="pdf",
            )
        ],
        selected_skill="pdf",
        judge={"status": "skip", "provider": "skip", "passed": None},
    )
    return SuiteReport(
        suite="pdf-pack",
        title="Dataset",
        skill="pdf",
        harness="cursor-agent",
        sandbox="local",
        passed=True,
        tasks=[task],
        skill_path=str(dest),
        config={"judge": {"provider": "skip", "display_name": "Checks"}},
    )


def test_start_returns_id_and_running_seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from conftest import enable_cursor_agent

    enable_cursor_agent(monkeypatch, tmp_path)
    pack = _pdf_pack(tmp_path)
    monkeypatch.setattr("afinar.gate.live_harness_or_error", lambda *_a, **_k: object())
    monkeypatch.setattr(
        "afinar.gate.run_eval",
        lambda *_a, **_k: _fake_suite(pack),
    )
    reg = RunRegistry(tmp_path)
    out = reg.start(
        RunRequest(skill_path=pack, source="test", no_judge=True),
    )
    assert out["status"] == "running"
    assert len(out["id"]) == 12
    reg.join(out["id"], timeout=30.0)


@contextmanager
def _running_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[RunRegistry, str, Path]]:
    """Keep the worker from publishing its final record until the seed has been read."""
    from conftest import enable_cursor_agent

    enable_cursor_agent(monkeypatch, tmp_path)
    pack = _pdf_pack(tmp_path)
    release = threading.Event()

    def paused_eval(*_a, **_k):
        release.wait()
        return _fake_suite(pack)

    monkeypatch.setattr("afinar.gate.run_eval", paused_eval)
    reg = RunRegistry(tmp_path)
    run_id = reg.start(RunRequest(skill_path=pack, no_judge=True))["id"]
    try:
        yield reg, run_id, pack
    finally:
        release.set()
        assert reg.join(run_id, timeout=30.0)


def test_seed_record_keys_match_ui_seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _running_check(tmp_path, monkeypatch) as (reg, run_id, _pack):
        record = reg.get(run_id)
        assert record is not None
        assert list(record.keys()) == UI_SEED_KEYS


def test_worker_finishes_done_with_mocked_run_eval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conftest import enable_cursor_agent

    enable_cursor_agent(monkeypatch, tmp_path)
    pack = _pdf_pack(tmp_path)
    monkeypatch.setattr("afinar.gate.run_eval", lambda *_a, **_k: _fake_suite(pack))
    reg = RunRegistry(tmp_path)
    run_id = reg.start(RunRequest(skill_path=pack, no_judge=True))["id"]
    assert reg.join(run_id, timeout=30.0)
    done = reg.get(run_id)
    assert done is not None
    assert done["status"] == "done"
    assert done["passed"] is True


def test_worker_records_error_on_exception(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from conftest import enable_cursor_agent

    enable_cursor_agent(monkeypatch, tmp_path)
    pack = _pdf_pack(tmp_path)

    def boom(*_a, **_k):
        raise SkillGateError("worker boom")

    monkeypatch.setattr("afinar.run_registry.run_check", boom)
    reg = RunRegistry(tmp_path)
    run_id = reg.start(RunRequest(skill_path=pack))["id"]
    assert reg.join(run_id, timeout=30.0)
    record = reg.get(run_id)
    assert record is not None
    assert record["status"] == "error"
    assert record["error"]["message"] == "worker boom"


def test_busy_raises_run_busy_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from conftest import enable_cursor_agent

    enable_cursor_agent(monkeypatch, tmp_path)
    pack = _pdf_pack(tmp_path)
    reg = RunRegistry(tmp_path)
    reg.runs["stuck"] = {"id": "stuck", "status": "running"}
    with pytest.raises(RunBusyError):
        reg.start(RunRequest(skill_path=pack))


def test_injected_busy_predicate_is_used(tmp_path: Path) -> None:
    pack = _pdf_pack(tmp_path)
    flag = {"busy": True}

    def busy() -> bool:
        return flag["busy"]

    reg = RunRegistry(tmp_path, busy=busy)
    with pytest.raises(RunBusyError):
        reg.start(RunRequest(skill_path=pack))
    flag["busy"] = False


def test_injected_shared_lock_does_not_deadlock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conftest import enable_cursor_agent

    enable_cursor_agent(monkeypatch, tmp_path)
    pack = _pdf_pack(tmp_path)
    lock = threading.Lock()
    monkeypatch.setattr(
        "afinar.gate.run_eval",
        lambda *_a, **_k: _fake_suite(pack),
    )

    def busy() -> bool:
        with lock:
            return False

    reg = RunRegistry(tmp_path, lock=lock, busy=busy)
    run_id = reg.start(RunRequest(skill_path=pack, no_judge=True))["id"]
    assert reg.join(run_id, timeout=30.0)


def test_kill_and_skip_return_false_for_unknown_run() -> None:
    reg = RunRegistry(Path("/tmp"))
    assert reg.kill("nope") is False
    assert reg.skip("nope") is False


def test_kill_requests_control_on_live_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from conftest import enable_cursor_agent

    from afinar.live import get_control

    enable_cursor_agent(monkeypatch, tmp_path)
    pack = _pdf_pack(tmp_path)
    event = threading.Event()

    def slow_eval(*_a, **_k):
        event.wait(timeout=30.0)
        return _fake_suite(pack)

    monkeypatch.setattr("afinar.gate.run_eval", slow_eval)
    reg = RunRegistry(tmp_path)
    run_id = reg.start(RunRequest(skill_path=pack, no_judge=True))["id"]
    assert reg.kill(run_id) is True
    control = get_control(run_id)
    assert control is not None
    event.set()
    reg.join(run_id, timeout=30.0)


def test_skill_path_resolves_from_worker_spec(tmp_path: Path) -> None:
    pack = _pdf_pack(tmp_path)
    reg = RunRegistry(tmp_path)
    run_id = "specpath001"
    spec = tmp_path / "worker.json"
    spec.write_text(json.dumps({"skill_path": str(pack)}), encoding="utf-8")
    reg._worker_specs[run_id] = spec
    assert reg._skill_path_for_run(run_id, None) == pack.resolve()


def test_busy_clears_finished_detached_run(tmp_path: Path) -> None:
    from afinar.run_status import persist_run_status

    pack = _pdf_pack(tmp_path)
    run_id = "busydone0001"
    reg = RunRegistry(tmp_path)
    proc = subprocess.Popen([sys.executable, "-c", "pass"], stdout=subprocess.PIPE, text=True)
    proc.wait(timeout=10)
    with reg.lock:
        reg.runs[run_id] = {
            "id": run_id,
            "status": "running",
            "skill_path": str(pack),
        }
        reg._procs[run_id] = proc
    persist_run_status(
        pack,
        run_id,
        {"id": run_id, "status": "done", "passed": True, "skill_path": str(pack)},
    )
    assert reg.busy() is False


def test_get_merges_disk_status_for_detached_run(tmp_path: Path) -> None:
    from afinar.run_status import persist_run_status, status_path

    pack = tmp_path / "skills" / "pdf"
    pack.mkdir(parents=True)
    run_id = "abc123def456"
    reg = RunRegistry(tmp_path)
    with reg.lock:
        reg.runs[run_id] = {
            "id": run_id,
            "status": "running",
            "passed": None,
            "skill_path": str(pack),
            "worker_pid": 999999,
        }
        reg._procs[run_id] = __import__("subprocess").Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=__import__("subprocess").PIPE,
            text=True,
        )
    persist_run_status(
        pack,
        run_id,
        {
            "id": run_id,
            "status": "done",
            "passed": True,
            "skill_path": str(pack),
        },
    )
    got = reg.get(run_id)
    assert got is not None
    assert got["status"] == "done"
    assert got["passed"] is True
    assert status_path(pack, run_id).is_file()
    proc = reg._procs.get(run_id)
    if proc is not None:
        proc.terminate()
        proc.wait(timeout=5)


def test_get_returns_deep_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _running_check(tmp_path, monkeypatch) as (reg, run_id, _pack):
        a = reg.get(run_id)
        b = reg.get(run_id)
        assert a is not None and b is not None
        assert a == b
        a["status"] = "mutated"
        a["config"]["model"] = "mutated"
        c = reg.get(run_id)
        assert c is not None
        assert c["status"] == "running"
        assert "model" not in c["config"]


def test_resolve_harness_pref_wins_over_requested() -> None:
    assert resolve_harness({"harness_pref": "codex"}, "claude") == "codex"
    assert resolve_harness({}, "claude") == "claude"
    assert resolve_harness({}, "") == "auto"


def test_registry_kill_queues_detached_control(tmp_path: Path) -> None:
    from afinar.run_status import persist_run_status, read_run_status, status_path

    pack = _pdf_pack(tmp_path)
    run_id = "detkill0001"
    reg = RunRegistry(tmp_path)
    with reg.lock:
        reg.runs[run_id] = {
            "id": run_id,
            "status": "running",
            "skill_path": str(pack),
            "worker_pid": 12345,
        }
    persist_run_status(
        pack,
        run_id,
        reg.runs[run_id],
    )
    assert reg.kill(run_id) is True
    snap = read_run_status(status_path(pack, run_id))
    record = (snap or {}).get("record") if isinstance(snap, dict) else None
    assert isinstance(record, dict)
    assert record.get("control_request") == "kill"


def test_registry_imports_without_fastapi(tmp_path: Path) -> None:
    import subprocess

    code = (
        "import sys\n"
        "class B:\n"
        "    def find_spec(self, n, p=None, t=None):\n"
        "        if n == 'fastapi' or n.startswith('fastapi.'):\n"
        "            raise ModuleNotFoundError('blocked')\n"
        "        return None\n"
        "sys.meta_path.insert(0, B())\n"
        "import afinar.run_registry as rr\n"
        "print('ok' if hasattr(rr, 'RunRegistry') else 'no')\n"
    )
    import os
    import site

    py_path = os.pathsep.join([str(ROOT / "src"), site.getusersitepackages()])
    env = {**os.environ, "PYTHONPATH": py_path}
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert "ok" in proc.stdout
