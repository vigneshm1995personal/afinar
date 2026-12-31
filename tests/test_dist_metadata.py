"""Dist metadata: afinar (root) and the skillgate-ai compat shim (CHOE-58 PR 4)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import afinar

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "shim" / "skillgate-ai"
SHIM_CLI_MODULE = "_skillgate_ai_cli"


def _expected_pin() -> str:
    version = _root()["project"]["version"]
    major = int(version.split(".", 1)[0])
    return f">={version},<{major + 1}"


def _toml(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _root() -> dict:
    return _toml(ROOT / "pyproject.toml")


def _shim() -> dict:
    return _toml(SHIM / "pyproject.toml")


def test_main_dist_name_is_afinar() -> None:
    project = _root()["project"]
    assert project["name"] == "afinar"
    assert project["optional-dependencies"]["all"] == ["afinar[ui,docs,mcp]"]
    assert project["optional-dependencies"]["dev"][0] == "afinar[all]"


def test_main_dist_scripts_only_afinar() -> None:
    assert _root()["project"]["scripts"] == {"afinar": "afinar.cli:app"}


def test_main_dist_ships_no_skillgate_ai_package() -> None:
    find = _root()["tool"]["setuptools"]["packages"]["find"]
    assert find == {"where": ["src"], "include": ["afinar*"]}
    packages = sorted(p.name for p in (ROOT / "src").iterdir() if (p / "__init__.py").is_file())
    assert packages == ["afinar"]


def test_shim_pyproject_depends_on_afinar() -> None:
    project = _shim()["project"]
    pin = _expected_pin()
    assert project["name"] == "skillgate-ai"
    assert project["dependencies"] == [f"afinar{pin}"]
    assert project["requires-python"] == ">=3.11"
    assert "Development Status :: 7 - Inactive" in project["classifiers"]


def test_shim_scripts_are_skillgate_and_skillgate_ai() -> None:
    scripts = _shim()["project"]["scripts"]
    target = f"{SHIM_CLI_MODULE}:main"
    assert scripts == {"skillgate": target, "skillgate-ai": target}
    assert (SHIM / "src" / f"{SHIM_CLI_MODULE}.py").is_file()


def test_shim_extras_forward_to_afinar() -> None:
    extras = _shim()["project"]["optional-dependencies"]
    pin = _expected_pin()
    assert extras == {
        name: [f"afinar[{name}]{pin}"] for name in ("ui", "docs", "demo", "mcp", "all")
    }
    assert set(extras) == set(_root()["project"]["optional-dependencies"]) - {"dev"}


def test_shim_ships_no_afinar_and_same_license() -> None:
    setuptools = _shim()["tool"]["setuptools"]
    assert setuptools["package-dir"] == {"": "src"}
    assert setuptools["py-modules"] == [SHIM_CLI_MODULE]
    assert not any(p.startswith("afinar") for p in setuptools["packages"])
    assert not (SHIM / "src" / "afinar").exists()
    assert (SHIM / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


def test_versions_match() -> None:
    version = _root()["project"]["version"]
    pin = _expected_pin()
    assert _shim()["project"]["version"] == version
    assert f"afinar{pin}" in (SHIM / "README.md").read_text(encoding="utf-8")
    assert afinar.__version__ == version
    for rel in (".claude-plugin/plugin.json", ".cursor-plugin/plugin.json"):
        manifest = json.loads((ROOT / "plugin" / rel).read_text(encoding="utf-8"))
        assert manifest["version"] == version, rel
    lock_packages = _toml(ROOT / "uv.lock")["package"]
    afinar_entries = [p for p in lock_packages if p["name"] == "afinar"]
    assert len(afinar_entries) == 1
    assert afinar_entries[0]["version"] == version


def test_shim_is_not_a_uv_workspace_member() -> None:
    assert "workspace" not in _root().get("tool", {}).get("uv", {})
    names = {p["name"] for p in _toml(ROOT / "uv.lock")["package"]}
    assert "afinar" in names
    assert "skillgate-ai" not in names


def test_tooling_sees_the_shim() -> None:
    tool = _root()["tool"]
    assert "shim/skillgate-ai/src" in tool["pytest"]["ini_options"]["pythonpath"]
    assert tool["mypy"]["mypy_path"] == "src:shim/skillgate-ai/src"
    assert "shim/skillgate-ai/src" in tool["ruff"]["src"]
    gate = (ROOT / ".github" / "workflows" / "gate.yml").read_text(encoding="utf-8")
    assert "run: mypy src shim/skillgate-ai/src" in gate
    precommit = (ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert "args: [src, shim/skillgate-ai/src]" in precommit
