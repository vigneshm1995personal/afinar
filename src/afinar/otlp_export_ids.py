"""Deterministic OTLP trace and span ids."""

from __future__ import annotations

import hashlib


def trace_id_for(run_id: str, case_id: str) -> str:
    tid = hashlib.sha256(f"afinar:{run_id}:{case_id}".encode()).hexdigest()[:32]
    if tid == "0" * 32:
        tid = tid[:-1] + "1"
    return tid


def span_id_for(run_id: str, case_id: str, index: int) -> str:
    sid = hashlib.sha256(f"afinar:{run_id}:{case_id}:{index}".encode()).hexdigest()[:16]
    if sid == "0" * 16:
        sid = sid[:-1] + "1"
    return sid
