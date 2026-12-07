from __future__ import annotations

import importlib
import os
import subprocess
import sys
import textwrap
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_skillgate_ai_version_matches_afinar() -> None:
    import afinar
    import skillgate_ai

    assert skillgate_ai.__version__ == afinar.__version__


def test_skillgate_ai_submodule_aliases_afinar() -> None:
    legacy = importlib.import_module("skillgate_ai.paths")
    canonical = importlib.import_module("afinar.paths")
    assert legacy is canonical


def test_skillgate_ai_nested_submodule_aliases_afinar() -> None:
    legacy = importlib.import_module("skillgate_ai.cli")
    canonical = importlib.import_module("afinar.cli")
    assert legacy is canonical


def test_skillgate_ai_import_warns_once() -> None:
    script = textwrap.dedent(
        """\
        import importlib
        import warnings

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            importlib.import_module("skillgate_ai.paths")
            importlib.import_module("skillgate_ai.compat_paths")
        dep = [w for w in caught if issubclass(w.category, DeprecationWarning)]
        assert len(dep) == 1
        assert "skillgate_ai" in str(dep[0].message)
        """
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    subprocess.run([sys.executable, "-c", script], check=True, cwd=ROOT, env=env)