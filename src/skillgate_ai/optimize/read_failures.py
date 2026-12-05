"""Structural truncation for read_failures tool responses."""

from __future__ import annotations

import copy
import json


def _failure_json_size(failures: list[dict[str, object]]) -> int:
    return len(json.dumps(failures, separators=(",", ":")))


def _slot_string(parent: dict[str, object] | list[object], key: int | str) -> str:
    if isinstance(parent, dict):
        return str(parent[str(key)])
    return str(parent[int(key)])


def _set_slot_string(parent: dict[str, object] | list[object], key: int | str, value: str) -> None:
    if isinstance(parent, dict):
        parent[str(key)] = value
    else:
        parent[int(key)] = value


def _collect_string_slots(
    obj: object,
    slots: list[tuple[dict[str, object] | list[object], int | str]],
) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str):
                slots.append((obj, k))
            else:
                _collect_string_slots(v, slots)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            if isinstance(v, str):
                slots.append((obj, i))
            else:
                _collect_string_slots(v, slots)


def _shrink_entry_to_budget(entry: dict[str, object], max_chars: int) -> dict[str, object] | None:
    if max_chars <= 0:
        return None
    out = copy.deepcopy(entry)
    if _failure_json_size([out]) <= max_chars:
        return out
    while _failure_json_size([out]) > max_chars:
        slots: list[tuple[dict[str, object] | list[object], int | str]] = []
        _collect_string_slots(out, slots)
        non_empty = [(parent, key) for parent, key in slots if _slot_string(parent, key)]
        if not non_empty:
            break
        non_empty.sort(key=lambda sk: len(_slot_string(sk[0], sk[1])), reverse=True)
        parent, key = non_empty[0]
        s = _slot_string(parent, key)
        if len(s) <= 1:
            _set_slot_string(parent, key, "")
            continue
        over = _failure_json_size([out]) - max_chars
        cut = max(1, min(len(s) - 1, over + 4))
        new_len = len(s) - cut
        new_s = s[:new_len] if new_len <= 3 else s[: new_len - 3] + "..."
        if new_s == s:
            break
        _set_slot_string(parent, key, new_s)
    if _failure_json_size([out]) > max_chars:
        return None
    return out


def fit_read_failures(
    failures: list[dict[str, object]], max_chars: int
) -> tuple[list[dict[str, object]], bool]:
    if not failures:
        return [], False
    if max_chars <= 0:
        return [], True
    if _failure_json_size(failures) <= max_chars:
        return failures, False
    kept: list[dict[str, object]] = []
    for entry in failures:
        trial = kept + [entry]
        if _failure_json_size(trial) <= max_chars:
            kept = trial
            continue
        if not kept:
            shrunk = _shrink_entry_to_budget(entry, max_chars)
            if shrunk is not None:
                kept = [shrunk]
        else:
            remaining = max_chars - _failure_json_size(kept)
            if remaining > 2:
                shrunk = _shrink_entry_to_budget(entry, remaining)
                if shrunk is not None:
                    trial2 = kept + [shrunk]
                    if _failure_json_size(trial2) <= max_chars:
                        kept = trial2
        break
    return kept, True
