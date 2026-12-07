from __future__ import annotations

import importlib
import sys
import warnings


def test_legacy_cli_app_is_typer_app() -> None:
    from afinar._legacy_cli import app as legacy_app
    from afinar.cli import app as canonical_app

    assert legacy_app is canonical_app


def test_legacy_cli_import_warns_once() -> None:
    name = "afinar._legacy_cli"
    sys.modules.pop(name, None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        importlib.import_module(name)
        importlib.import_module(name)
    deprecation = [w for w in caught if issubclass(w.category, DeprecationWarning)]
    assert len(deprecation) == 1
