"""Test helpers importable without treating ``tests`` as a package.

CI runs ``pytest -q`` with ``pythonpath = ["src", "tests"]``.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest


def trust_cleared_report(skill_path: Path) -> dict:
    """Build a live-green report that matches the skill's trust suite identity."""
    from skillgate_ai.case_pack import trust_suite_for_skill

    trust = trust_suite_for_skill(skill_path)
    if trust is None:
        raise AssertionError(f"no trust suite for {skill_path}")
    by_id = {task.id: task for task in trust.suite.tasks}
    tasks: list[dict] = []
    for case_id in trust.case_ids:
        spec = by_id.get(case_id)
        files = (
            [{"src": item.src, "dest": item.dest} for item in spec.files]
            if spec is not None
            else []
        )
        scores = [{"scorer": "skill_trigger", "passed": True}]
        if spec is not None and any(s.type == "task_completion" for s in spec.scorers):
            scores.append({"scorer": "task_completion", "passed": True})
        tasks.append(
            {
                "id": case_id,
                "passed": True,
                "files": files,
                "scores": scores,
            }
        )
    return {
        "passed": True,
        "pack_fingerprint": trust.fingerprint,
        "pack_case_ids": list(trust.case_ids),
        "tasks": tasks,
        "passed_count": len(tasks),
        "task_count": len(tasks),
    }


@pytest.fixture
def fake_ollama() -> Any:
    """Fake Ollama GET /api/tags on 127.0.0.1:0; yields (base_url, set_models, hits)."""
    models: list[dict[str, str]] = [
        {"name": "qwen3.5:9b", "model": "qwen3.5:9b"},
    ]
    hits: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            return

        def do_GET(self) -> None:
            hits.append({"path": self.path, "headers": dict(self.headers)})
            if self.path != "/api/tags":
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps({"models": models}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    base_url = f"http://{host}:{port}"

    def set_models(names: list[str]) -> None:
        models.clear()
        models.extend({"name": n, "model": n} for n in names)

    yield base_url, set_models, hits
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)
