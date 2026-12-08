"""Deprecated alias: ``skillgate_ai`` is now ``afinar`` (CHOE-58).

Shipped only by the ``skillgate-ai`` compat dist; removed after the sunset.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import sys
import warnings
from collections.abc import Sequence
from types import CodeType, ModuleType

import afinar
from afinar.compat_env import LEGACY_SUNSET

_OLD = "skillgate_ai"
_NEW = "afinar"


class _AliasLoader(importlib.abc.Loader):
    def __init__(self, target: str) -> None:
        self._target = target
        self._real_spec: importlib.machinery.ModuleSpec | None = None

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> ModuleType:
        module = importlib.import_module(self._target)
        self._real_spec = module.__spec__
        return module

    def exec_module(self, module: ModuleType) -> None:
        # module_from_spec overwrote __spec__ with the alias spec; restore the real one.
        module.__spec__ = self._real_spec
        if self._real_spec is not None and self._real_spec.origin:
            module.__file__ = self._real_spec.origin

    def get_code(self, fullname: str) -> CodeType | None:
        # runpy (`python -m skillgate_ai.cli`) asks for code without creating the module.
        spec = importlib.util.find_spec(self._target)
        get_code = getattr(spec.loader, "get_code", None) if spec else None
        return get_code(self._target) if get_code else None


class _AliasFinder(importlib.abc.MetaPathFinder):
    afinar_alias = True

    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> importlib.machinery.ModuleSpec | None:
        if not fullname.startswith(_OLD + "."):
            return None
        new = _NEW + fullname[len(_OLD) :]
        real = importlib.util.find_spec(new)
        if real is None:
            return None
        is_pkg = real.submodule_search_locations is not None
        spec = importlib.machinery.ModuleSpec(fullname, _AliasLoader(new), is_package=is_pkg)
        spec.origin = real.origin
        spec.submodule_search_locations = real.submodule_search_locations
        return spec


if not any(getattr(f, "afinar_alias", False) for f in sys.meta_path):
    sys.meta_path.insert(0, _AliasFinder())
    warnings.warn(
        "`skillgate_ai` is deprecated; import `afinar` instead. "
        f"The `skillgate_ai` alias will be removed after {LEGACY_SUNSET}.",
        DeprecationWarning,
        stacklevel=2,
    )

sys.modules[__name__] = afinar
