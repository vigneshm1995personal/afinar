"""Legacy ``skillgate_ai`` import shim → ``afinar`` (sunset 2027-03)."""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import sys
import types
import warnings

_SUNSET = "2027-03"
_LEGACY_PKG = __name__
_CANONICAL = "afinar"

_warned_import = False


def _warn_import_once() -> None:
    global _warned_import
    if _warned_import:
        return
    _warned_import = True
    warnings.warn(
        f"import {_LEGACY_PKG} is deprecated; use {_CANONICAL} instead. "
        f"{_LEGACY_PKG} stops working after {_SUNSET}.",
        DeprecationWarning,
        stacklevel=3,
    )


class _ShimFinder(importlib.abc.MetaPathFinder):
    def find_spec(
        self, fullname: str, path: object | None, target: object | None = None
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname != _LEGACY_PKG and not fullname.startswith(f"{_LEGACY_PKG}."):
            return None
        target_name = (
            _CANONICAL
            if fullname == _LEGACY_PKG
            else _CANONICAL + fullname.removeprefix(_LEGACY_PKG)
        )
        spec = importlib.util.find_spec(target_name)
        if spec is None:
            return None
        return importlib.util.spec_from_loader(fullname, _ShimLoader(fullname, target_name))


class _ShimLoader(importlib.abc.Loader):
    def __init__(self, alias: str, target_name: str) -> None:
        self._alias = alias
        self._target_name = target_name

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> types.ModuleType | None:
        return None

    def exec_module(self, module: types.ModuleType) -> None:
        _warn_import_once()
        real = importlib.import_module(self._target_name)
        sys.modules[self._alias] = real
        module.__dict__.update(real.__dict__)


if not any(isinstance(finder, _ShimFinder) for finder in sys.meta_path):
    sys.meta_path.insert(0, _ShimFinder())

from afinar import *  # noqa: F403
from afinar import __version__  # noqa: F401
