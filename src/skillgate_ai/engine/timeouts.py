"""Task timeout resolution for eval runs."""

from __future__ import annotations

import os

from skillgate_ai.suite import SuiteSpec, TaskSpec


def task_timeout_sec(
    task: TaskSpec,
    spec: SuiteSpec,
    timeout_override: int | None = None,
    *,
    harness_floor: int | None = None,
) -> int:
    if timeout_override is not None:
        return timeout_override
    env_override = env_task_timeout_sec()
    if env_override is not None:
        return env_override
    return max(task.timeout_sec or spec.timeout_sec, harness_floor or 0)


def env_task_timeout_sec() -> int | None:
    raw = os.environ.get("SKILLGATE_TASK_TIMEOUT_SEC", "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    if value <= 0:
        return None
    return value
