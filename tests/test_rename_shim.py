from __future__ import annotations

import configparser
import importlib
import os
import shutil
import subprocess
import sys
import sysconfig
import tomllib
import warnings
import zipfile
from pathlib import Path

import pytest
from conftest import plain_text

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "shim" / "skillgate-ai"
SHIM_SRC = SHIM / "src"


def _pythonpath() -> str:
    return os.pathsep.join([str(ROOT / "src"), str(SHIM_SRC)])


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
    env = {**os.environ, "PYTHONPATH": _pythonpath()}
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
    env = {**os.environ, "PYTHONPATH": _pythonpath()}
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
        "PYTHONPATH": _pythonpath(),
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
        ["git", "ls-files", "shim/skillgate-ai/src/skillgate_ai"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip().splitlines() == ["shim/skillgate-ai/src/skillgate_ai/__init__.py"]


def test_shim_tree_is_exact() -> None:
    expected = sorted(
        [
            "shim/skillgate-ai/LICENSE",
            "shim/skillgate-ai/README.md",
            "shim/skillgate-ai/pyproject.toml",
            "shim/skillgate-ai/src/_skillgate_ai_cli.py",
            "shim/skillgate-ai/src/skillgate_ai/__init__.py",
        ]
    )
    proc = subprocess.run(
        ["git", "ls-files", "shim/skillgate-ai"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert sorted(proc.stdout.strip().splitlines()) == expected


def test_main_src_has_no_legacy_package() -> None:
    assert not (ROOT / "src" / "skillgate_ai").exists()
    assert not (ROOT / "src" / "afinar" / "_legacy_cli.py").exists()


def test_shim_scripts_target_cli_module() -> None:
    data = tomllib.loads((SHIM / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["scripts"] == {
        "skillgate": "_skillgate_ai_cli:main",
        "skillgate-ai": "_skillgate_ai_cli:main",
    }
    assert data["tool"]["setuptools"]["packages"] == ["skillgate_ai"]


@pytest.mark.slow
@pytest.mark.timeout(600)
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX venv layout")
def test_wheels_install_side_by_side(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv not on PATH")
    pytest.importorskip("mcp")

    dist_afinar = tmp_path / "dist" / "afinar"
    dist_shim = tmp_path / "dist" / "skillgate-ai"
    dist_afinar.mkdir(parents=True)
    dist_shim.mkdir(parents=True)

    subprocess.run(
        [uv, "build", "--wheel", str(ROOT), "--out-dir", str(dist_afinar)],
        cwd=ROOT,
        check=True,
    )
    subprocess.run(
        [uv, "build", "--wheel", str(SHIM), "--out-dir", str(dist_shim)],
        cwd=ROOT,
        check=True,
    )

    def _payload_names(dist: Path, pattern: str) -> list[str]:
        wheel = sorted(dist.glob(pattern))[-1]
        with zipfile.ZipFile(wheel) as archive:
            return [n for n in archive.namelist() if ".dist-info/" not in n]

    def _console_scripts(dist: Path, pattern: str) -> set[str]:
        wheel = sorted(dist.glob(pattern))[-1]
        with zipfile.ZipFile(wheel) as archive:
            entry = [n for n in archive.namelist() if n.endswith(".dist-info/entry_points.txt")]
            if not entry:
                return set()
            parser = configparser.ConfigParser()
            parser.read_string(archive.read(entry[0]).decode("utf-8"))
            return (
                set(parser["console_scripts"]) if parser.has_section("console_scripts") else set()
            )

    afinar_names = _payload_names(dist_afinar, "afinar-*.whl")
    shim_names = _payload_names(dist_shim, "skillgate_ai-*.whl")
    assert not set(afinar_names) & set(shim_names)
    assert not any(n.startswith(("skillgate_ai/", "_skillgate_ai_cli")) for n in afinar_names)
    assert not any(n.startswith("afinar/") for n in shim_names)
    assert _console_scripts(dist_afinar, "afinar-*.whl") == {"afinar"}
    assert _console_scripts(dist_shim, "skillgate_ai-*.whl") == {"skillgate", "skillgate-ai"}

    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    afinar_whl = sorted(dist_afinar.glob("afinar-*.whl"))[-1]
    shim_whl = sorted(dist_shim.glob("skillgate_ai-*.whl"))[-1]
    subprocess.run(
        [
            uv,
            "pip",
            "install",
            "--python",
            str(venv / "bin" / "python"),
            "--no-deps",
            str(afinar_whl),
            str(shim_whl),
        ],
        check=True,
    )

    paths = sysconfig.get_paths()
    purelib = Path(
        subprocess.check_output(
            [
                str(venv / "bin" / "python"),
                "-c",
                "import sysconfig; print(sysconfig.get_paths()['purelib'])",
            ],
            text=True,
        ).strip()
    )
    dep_lines = list(dict.fromkeys([paths["purelib"], paths.get("platlib", paths["purelib"])]))
    (purelib / "_test_deps.pth").write_text("\n".join(dep_lines) + "\n", encoding="utf-8")

    env = {k: v for k, v in os.environ.items() if not k.startswith(("AFINAR_", "PYTHON"))}
    py = str(venv / "bin" / "python")

    out = subprocess.check_output(
        [py, "-c", "import afinar; print(afinar.__file__)"], env=env, text=True
    )
    assert str(venv) in out

    proc = subprocess.run(
        [str(venv / "bin" / "afinar"), "--help"], env=env, capture_output=True, text=True
    )
    assert proc.returncode == 0 and proc.stderr == ""

    from _skillgate_ai_cli import notice_text

    for cmd in ("skillgate", "skillgate-ai"):
        proc = subprocess.run(
            [str(venv / "bin" / cmd), "--help"], env=env, capture_output=True, text=True
        )
        assert proc.returncode == 0
        assert proc.stderr == notice_text(cmd)

    proc = subprocess.run(
        [str(venv / "bin" / "skillgate"), "mcp", "--help"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert "Deprecated:" not in proc.stderr

    proc = subprocess.run(
        [
            py,
            "-c",
            "import warnings; warnings.simplefilter('ignore'); "
            "import skillgate_ai, afinar; assert skillgate_ai is afinar",
        ],
        env={**env, "PYTHONPATH": _pythonpath()},
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0

    proc = subprocess.run(
        [py, "-W", "error::DeprecationWarning", "-c", "import afinar, afinar.cli"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
