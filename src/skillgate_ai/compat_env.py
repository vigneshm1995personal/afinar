"""AFINAR_* / SKILLGATE_* environment variable compat (stdlib-only leaf)."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import threading
from collections.abc import Iterator

NEW_PREFIX = "AFINAR_"
LEGACY_PREFIX = "SKILLGATE_"
LEGACY_SUNSET = "2027-03"

_LOG = logging.getLogger(__name__)
_LOG.addHandler(logging.NullHandler())
_SUFFIX_RE = re.compile(r"^[A-Z0-9_]+$")
_warned: set[str] = set()
_warned_lock = threading.Lock()


def _check(suffix: str) -> None:
    if not suffix or not _SUFFIX_RE.match(suffix):
        raise ValueError(f"invalid env suffix: {suffix!r}")
    if suffix.startswith(NEW_PREFIX) or suffix.startswith(LEGACY_PREFIX):
        raise ValueError(f"env suffix must not include prefix: {suffix!r}")


def new_name(suffix: str) -> str:
    _check(suffix)
    return NEW_PREFIX + suffix


def legacy_name(suffix: str) -> str:
    _check(suffix)
    return LEGACY_PREFIX + suffix


def _warn_legacy_once(suffix: str) -> None:
    legacy = legacy_name(suffix)
    new = new_name(suffix)
    with _warned_lock:
        if legacy in _warned:
            return
        _warned.add(legacy)
    _LOG.warning(
        "%s is deprecated; set %s instead. %s will stop working after %s.",
        legacy,
        new,
        legacy,
        LEGACY_SUNSET,
    )


def env_raw(suffix: str) -> str | None:
    _check(suffix)
    new = os.environ.get(new_name(suffix))
    if new is not None and new.strip():
        return new
    old = os.environ.get(legacy_name(suffix))
    if old is not None and old.strip():
        _warn_legacy_once(suffix)
    return old


def env_get(suffix: str, default: str) -> str:
    raw = env_raw(suffix)
    return raw if raw is not None else default


def env_str(suffix: str) -> str:
    return (env_raw(suffix) or "").strip()


def env_opt(suffix: str) -> str | None:
    value = env_str(suffix)
    return value or None


def env_flag(suffix: str, default: bool) -> bool:
    raw = env_str(suffix).lower()
    if not raw:
        return default
    if raw in {"0", "false", "no", "off"}:
        return False
    if raw in {"1", "true", "yes", "on"}:
        return True
    return default


def env_is_set(suffix: str) -> bool:
    _check(suffix)
    return new_name(suffix) in os.environ or legacy_name(suffix) in os.environ


def child_env(suffix: str, value: str) -> dict[str, str]:
    _check(suffix)
    return {legacy_name(suffix): value, new_name(suffix): value}


def env_setdefault(suffix: str, value: str) -> None:
    _check(suffix)
    if new_name(suffix) in os.environ or legacy_name(suffix) in os.environ:
        return
    os.environ[legacy_name(suffix)] = value
    os.environ[new_name(suffix)] = value


@contextlib.contextmanager
def env_override(suffix: str, value: str) -> Iterator[None]:
    _check(suffix)
    leg = legacy_name(suffix)
    new = new_name(suffix)
    had_leg = leg in os.environ
    had_new = new in os.environ
    prev_leg = os.environ.get(leg)
    prev_new = os.environ.get(new)
    os.environ[leg] = value
    os.environ[new] = value
    try:
        yield
    finally:
        if had_leg:
            os.environ[leg] = prev_leg  # type: ignore[assignment]  # prev is str when had_* is True
        else:
            os.environ.pop(leg, None)
        if had_new:
            os.environ[new] = prev_new  # type: ignore[assignment]  # prev is str when had_* is True
        else:
            os.environ.pop(new, None)


def _reset_legacy_warnings() -> None:
    with _warned_lock:
        _warned.clear()
