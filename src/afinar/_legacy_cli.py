"""Setuptools console-script shim (``skillgate`` / ``skillgate-ai`` → ``afinar.cli``)."""

from __future__ import annotations

import warnings

from afinar.cli import app as app

_SUNSET = "2027-03"
_warned = False


def _warn_entrypoint_once() -> None:
    global _warned
    if _warned:
        return
    _warned = True
    warnings.warn(
        "The skillgate and skillgate-ai console scripts are deprecated; "
        f"use afinar after the rename ships. Legacy scripts stop after {_SUNSET}.",
        DeprecationWarning,
        stacklevel=2,
    )


_warn_entrypoint_once()
