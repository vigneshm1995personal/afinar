"""On-disk cache for default no-skill control runs."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

import afinar
from afinar.case_pack.store import load_case_pack
from afinar.case_pack.suites import pack_fingerprint
from afinar.errors import AfinarError
from afinar.pack.constants import FIXTURE_DIR, GOLDEN_DIR
from afinar.pack_io import read_pack_bytes, read_pack_text, write_pack_text
from afinar.path_traversal import PathTraversalError

if TYPE_CHECKING:
    from afinar.engine import SuiteReport

CACHE_SCHEMA = 1
CACHE_MAX_ENTRIES = 8
NO_SKILL_CACHE_REL = "evals/history/no-skill-baseline.json"
_SKIP_NAMES = frozenset({".ds_store", "thumbs.db"})


class NoSkillKeyParts(TypedDict):
    schema: int
    afinar_version: str
    harness: str
    model: str
    temperature: object
    reasoning_effort: object
    timeout_sec: int
    sandbox: str
    judge: dict[str, str]
    pack_fingerprint: str
    inputs_sha256: str


class NoSkillCacheEntry(TypedDict):
    cache_key: str
    key_parts: NoSkillKeyParts
    created_at: str
    source_run_id: str
    control_model: str | None
    passed: dict[str, bool | None]
    metrics: dict[str, object]


class NoSkillCacheFile(TypedDict):
    schema: int
    entries: dict[str, NoSkillCacheEntry]


def inputs_sha256(pack: Path) -> str:
    digest = hashlib.sha256()
    pack = pack.expanduser().resolve()
    for subdir in (FIXTURE_DIR, GOLDEN_DIR):
        base = pack / subdir
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_dir():
                continue
            name = path.name.lower()
            if name in _SKIP_NAMES:
                continue
            try:
                rel = path.relative_to(pack).as_posix()
            except ValueError:
                continue
            if path.is_symlink():
                try:
                    target = os.readlink(path)
                except OSError:
                    digest.update(f"{rel}\0unreadable\n".encode())
                    continue
                digest.update(f"{rel}\0L{target}\n".encode())
                continue
            try:
                data = read_pack_bytes(pack, rel)
                file_hash = hashlib.sha256(data).hexdigest()
                digest.update(f"{rel}\0{file_hash}\n".encode())
            except (PathTraversalError, OSError):
                digest.update(f"{rel}\0unreadable\n".encode())
    return digest.hexdigest()[:16]


def _judge_key_parts(config: dict[str, object] | None) -> dict[str, str]:
    judge_raw = (config or {}).get("judge")
    if not isinstance(judge_raw, dict):
        return {"provider": "", "backend": "", "model": ""}
    return {
        "provider": str(judge_raw.get("provider") or ""),
        "backend": str(judge_raw.get("backend") or ""),
        "model": str(judge_raw.get("model") or ""),
    }


def build_key_parts(
    pack: Path,
    skill_report: SuiteReport,
    *,
    sandbox: str,
) -> tuple[NoSkillKeyParts | None, str | None]:
    cfg = skill_report.config if isinstance(skill_report.config, dict) else {}
    model = cfg.get("model")
    if not model:
        return None, "model_unknown"
    if str(model).strip().lower() == "auto":
        return None, "model_auto"
    harness = str(cfg.get("harness") or "")
    timeout = cfg.get("timeout_effective")
    if timeout is None:
        timeout = cfg.get("timeout_sec")
    if timeout is None:
        timeout = 0
    try:
        timeout_sec = int(timeout)
    except (TypeError, ValueError):
        timeout_sec = 0
    try:
        case_pack = load_case_pack(pack)
    except (AfinarError, OSError, ValueError):
        return None, "no_case_pack"
    if case_pack is None:
        return None, "no_case_pack"
    try:
        fp = pack_fingerprint(case_pack)
    except (AfinarError, OSError, ValueError):
        return None, "no_case_pack"
    parts: NoSkillKeyParts = {
        "schema": CACHE_SCHEMA,
        "afinar_version": afinar.__version__,
        "harness": harness,
        "model": str(model),
        "temperature": cfg.get("temperature"),
        "reasoning_effort": cfg.get("reasoning_effort"),
        "timeout_sec": timeout_sec,
        "sandbox": sandbox,
        "judge": _judge_key_parts(cfg),
        "pack_fingerprint": fp,
        "inputs_sha256": inputs_sha256(pack),
    }
    return parts, None


def cache_key(parts: NoSkillKeyParts) -> str:
    blob = json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _valid_entry(entry: object, key: str) -> bool:
    if not isinstance(entry, dict):
        return False
    required = (
        "cache_key",
        "key_parts",
        "created_at",
        "source_run_id",
        "control_model",
        "passed",
        "metrics",
    )
    if not all(k in entry for k in required):
        return False
    if entry.get("cache_key") != key:
        return False
    key_parts = entry.get("key_parts")
    if not isinstance(key_parts, dict):
        return False
    try:
        typed = cast(NoSkillKeyParts, key_parts)
        if cache_key(typed) != key:
            return False
    except (TypeError, ValueError):
        return False
    passed = entry.get("passed")
    if not isinstance(passed, dict):
        return False
    for val in passed.values():
        if val is not None and not isinstance(val, bool):
            return False
    return isinstance(entry.get("metrics"), dict)


def _load_file(pack: Path) -> NoSkillCacheFile:
    try:
        text = read_pack_text(pack, NO_SKILL_CACHE_REL)
    except (OSError, PathTraversalError, UnicodeDecodeError):
        return {"schema": CACHE_SCHEMA, "entries": {}}
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {"schema": CACHE_SCHEMA, "entries": {}}
    if not isinstance(data, dict) or data.get("schema") != CACHE_SCHEMA:
        return {"schema": CACHE_SCHEMA, "entries": {}}
    entries = data.get("entries")
    if not isinstance(entries, dict):
        return {"schema": CACHE_SCHEMA, "entries": {}}
    return {"schema": CACHE_SCHEMA, "entries": cast(dict[str, NoSkillCacheEntry], entries)}


def read_entry(pack: Path, key: str) -> NoSkillCacheEntry | None:
    try:
        doc = _load_file(pack)
    except (OSError, PathTraversalError):
        return None
    entry = doc["entries"].get(key)
    if entry is None or not _valid_entry(entry, key):
        return None
    return entry


def write_entry(pack: Path, entry: NoSkillCacheEntry) -> bool:
    try:
        doc = _load_file(pack)
        entries = dict(doc["entries"])
        key = entry["cache_key"]
        entries[key] = entry
        while len(entries) > CACHE_MAX_ENTRIES:
            oldest_key = min(
                entries,
                key=lambda k: str(entries[k].get("created_at") or ""),
            )
            del entries[oldest_key]
        payload: NoSkillCacheFile = {"schema": CACHE_SCHEMA, "entries": entries}
        text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True)
        write_pack_text(pack, NO_SKILL_CACHE_REL, text)
    except (OSError, PathTraversalError):
        return False
    return True
