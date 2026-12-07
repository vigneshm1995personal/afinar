"""Disk cache for baseline agent runs and held-out second-judge verdicts."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from skillgate_ai import __version__
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import OptimizeConfig, default_project_for_pack
from skillgate_ai.optimize.pack_prep import snapshot_source
from skillgate_ai.optimize.scoring import CaseRun

CACHE_SCHEMA = 1


def cache_path(pack: Path) -> Path:
    root = default_project_for_pack(pack)
    return root / ".skillgate" / "optimize" / "cache" / "runs-v1.jsonl"


def pack_content_sha(pack: Path) -> str:
    payload = json.dumps(snapshot_source(pack), sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def case_content_sha(rec: CaseRecord) -> str:
    h = hashlib.sha256()
    h.update(rec.case.model_dump_json().encode())
    for path in sorted(rec.files):
        h.update(path.encode())
        h.update(hashlib.sha256(rec.files[path]).hexdigest().encode())
    return h.hexdigest()


@dataclass(frozen=True)
class CacheContext:
    skillgate_version: str
    pack_sha: str
    editable_sha: str
    harness: str
    agent_model: str
    train_judge: str
    second_judge: str


def build_cache_context(
    cfg: OptimizeConfig,
    layout: Any,
    *,
    editable_sha: str,
    harness: str,
    agent_model: str,
) -> CacheContext:
    from skillgate_ai.optimize.layout import eval_train_judge_display

    return CacheContext(
        skillgate_version=__version__,
        pack_sha=pack_content_sha(cfg.pack),
        editable_sha=editable_sha,
        harness=harness,
        agent_model=agent_model or "",
        train_judge=eval_train_judge_display(layout),
        second_judge=cfg.second_judge.label,
    )


def _run_to_json(run: CaseRun) -> dict[str, object]:
    data: dict[str, object] = {}
    for f in fields(run):
        if f.name in {"from_cache", "trajectory"}:
            continue
        val = getattr(run, f.name)
        if isinstance(val, tuple):
            data[f.name] = list(val)
        else:
            data[f.name] = val
    return data


def _run_from_json(data: Mapping[str, Any], *, from_cache: bool) -> CaseRun:
    kwargs: dict[str, object] = {}
    tuple_str_fields = {"failures", "judge_reasons", "read_paths", "extra_failures"}
    for f in fields(CaseRun):
        if f.name == "from_cache":
            continue
        if f.name not in data:
            continue
        val = data[f.name]
        if f.name == "outputs" and isinstance(val, list):
            kwargs[f.name] = tuple(v for v in val if isinstance(v, dict))
        elif f.name in tuple_str_fields and isinstance(val, list):
            kwargs[f.name] = tuple(str(x) for x in val)
        elif f.name == "reasoning" and isinstance(val, list):
            kwargs[f.name] = tuple(x for x in val if isinstance(x, dict))
        else:
            kwargs[f.name] = val
    return CaseRun(**kwargs, from_cache=from_cache)  # type: ignore[arg-type]  # kwargs from CaseRun fields


class RunStore:
    def __init__(
        self,
        path: Path,
        ctx: CacheContext,
        *,
        ttl_days: float,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.path = path
        self.ctx = ctx
        self.ttl_days = ttl_days
        self._now = now
        self.hits = 0
        self.written = 0
        self._loaded: dict[str, dict[str, object]] | None = None
        self._pending: dict[str, tuple[CaseRecord, int, str | None, CaseRun]] = {}

    def key(self, rec: CaseRecord, run_index: int, model: str | None) -> str:
        parts = [
            str(CACHE_SCHEMA),
            self.ctx.skillgate_version,
            self.ctx.pack_sha,
            self.ctx.editable_sha,
            rec.id,
            case_content_sha(rec),
            model or self.ctx.agent_model,
            self.ctx.harness,
            str(run_index),
            self.ctx.train_judge,
            self.ctx.second_judge,
        ]
        return hashlib.sha256("|".join(parts).encode()).hexdigest()

    def _ensure_loaded(self) -> dict[str, dict[str, object]]:
        if self._loaded is not None:
            return self._loaded
        entries: dict[str, dict[str, object]] = {}
        if self.path.is_file():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, dict):
                    continue
                key = row.get("key")
                created = row.get("created_at")
                if not isinstance(key, str) or not isinstance(created, str):
                    continue
                try:
                    created_at = datetime.fromisoformat(created.replace("Z", "+00:00"))
                    if created_at.tzinfo is None:
                        created_at = created_at.replace(tzinfo=UTC)
                except ValueError:
                    continue
                if self._now() - created_at > timedelta(days=self.ttl_days):
                    continue
                entries[key] = row
        self._loaded = entries
        return entries

    def get(self, rec: CaseRecord, run_index: int, model: str | None) -> CaseRun | None:
        key = self.key(rec, run_index, model)
        pending = self._pending.get(key)
        if pending is not None:
            self.hits += 1
            return _run_from_json(_run_to_json(pending[3]), from_cache=True)

        row = self._ensure_loaded().get(key)
        if row is None:
            return None
        run_data = row.get("run")
        if not isinstance(run_data, dict):
            return None
        self.hits += 1
        return _run_from_json(run_data, from_cache=True)

    def put(self, rec: CaseRecord, run_index: int, model: str | None, run: CaseRun) -> None:
        self._pending[self.key(rec, run_index, model)] = (rec, run_index, model, run)

    def flush(self) -> int:
        merged = dict(self._ensure_loaded())
        now_iso = self._now().isoformat().replace("+00:00", "Z")
        for key, (rec, run_index, model, run) in self._pending.items():
            merged[key] = {
                "key": key,
                "created_at": now_iso,
                "fields": {
                    "skillgate_version": self.ctx.skillgate_version,
                    "pack_sha": self.ctx.pack_sha,
                    "editable_sha": self.ctx.editable_sha,
                    "harness": self.ctx.harness,
                    "agent_model": self.ctx.agent_model,
                    "train_judge": self.ctx.train_judge,
                    "second_judge": self.ctx.second_judge,
                    "case_id": rec.id,
                    "run_index": run_index,
                    "model": model or self.ctx.agent_model,
                },
                "run": _run_to_json(run),
            }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for row in merged.values():
                fh.write(json.dumps(row, sort_keys=True))
                fh.write("\n")
        os.replace(tmp, self.path)
        self.written = len(merged)
        self._loaded = merged
        self._pending.clear()
        return self.written


def cache_report_from_state(state: Any) -> dict[str, object]:
    cfg = state.cfg
    store = getattr(state, "run_store", None)
    return {
        "enabled": cfg.cache,
        "path": str(cache_path(cfg.pack).resolve()),
        "ttl_days": cfg.cache_ttl_days,
        "hits": store.hits if store is not None else 0,
        "written": store.written if store is not None else 0,
    }
