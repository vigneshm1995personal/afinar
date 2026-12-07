from __future__ import annotations

import importlib
import os
import subprocess
import sys
import warnings
from pathlib import Path

import pytest
from conftest import plain_text

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _ignore_deprecation():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        yield


def test_import_skillgate_ai_is_afinar() -> None:
    import afinar
    import skillgate_ai

    assert skillgate_ai is afinar
    assert skillgate_ai.__version__ == afinar.__version__


def test_submodule_is_same_object() -> None:
    import afinar

    importlib.import_module("skillgate_ai.config")
    assert sys.modules["skillgate_ai.config"] is afinar.config


def test_from_legacy_cli_import_app_is_afinar_app() -> None:
    from skillgate_ai.cli import app as old

    from afinar.cli import app as canonical

    assert old is canonical


def test_class_identity_shared() -> None:
    import skillgate_ai.errors

    import afinar.errors

    assert skillgate_ai.errors.SkillGateError is afinar.errors.SkillGateError
    assert isinstance(skillgate_ai.errors.SkillGateError("x"), afinar.errors.SkillGateError)


def test_monkeypatch_via_legacy_path_hits_afinar(monkeypatch: pytest.MonkeyPatch) -> None:
    import skillgate_ai.compat_paths

    import afinar.compat_paths

    monkeypatch.setattr("skillgate_ai.compat_paths.PREFER_NEW_WHEN_NEITHER_EXISTS", False)
    assert afinar.compat_paths.PREFER_NEW_WHEN_NEITHER_EXISTS is False
    assert skillgate_ai.compat_paths.PREFER_NEW_WHEN_NEITHER_EXISTS is False


def test_real_spec_not_clobbered() -> None:
    import skillgate_ai.config

    import afinar.config

    assert skillgate_ai.config is afinar.config
    assert afinar.config.__spec__ is not None
    assert afinar.config.__spec__.name == "afinar.config"


def test_unknown_legacy_submodule_raises() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("skillgate_ai.does_not_exist")


def test_deprecation_warning_once_per_process() -> None:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    proc = subprocess.run(
        [
            sys.executable,
            "-W",
            "always::DeprecationWarning",
            "-c",
            "import skillgate_ai; import skillgate_ai; import skillgate_ai.config",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert proc.stderr.count("DeprecationWarning") == 1
    assert "afinar" in proc.stderr
    assert "2027-03" in proc.stderr


def test_afinar_import_never_warns() -> None:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    proc = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::DeprecationWarning",
            "-c",
            "import afinar, afinar.cli, afinar.compat_env",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert proc.stderr == ""


def test_python_m_legacy_module_help() -> None:
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT / "src"),
        "COLUMNS": "100",
        "NO_COLOR": "1",
        "TERM": "dumb",
        "_TYPER_FORCE_DISABLE_TERMINAL": "1",
    }
    proc = subprocess.run(
        [sys.executable, "-m", "skillgate_ai.cli", "--help"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert plain_text(proc.stdout).lstrip().startswith("Usage:")
    assert proc.stderr == ""


def test_shim_package_has_only_init() -> None:
    proc = subprocess.run(
        ["git", "ls-files", "src/skillgate_ai"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip().splitlines() == ["src/skillgate_ai/__init__.py"]
