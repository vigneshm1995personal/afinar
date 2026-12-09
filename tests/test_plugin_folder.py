from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugin"

ALL_MCP_TOOLS = frozenset(
    {
        "doctor",
        "validate_skill",
        "dataset_scaffold",
        "dataset_get",
        "case_get",
        "case_add",
        "case_edit",
        "case_remove",
        "case_import",
        "pack_tool_checks_set",
        "check_start",
        "check_poll",
        "check_cancel",
        "report_latest",
        "report_get",
    }
)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _skill_frontmatter(skill_dir: Path) -> dict:
    text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---", text, re.DOTALL)
    assert match, f"missing frontmatter in {skill_dir}"
    return yaml.safe_load(match.group(1))


def _stub(dir: Path, name: str) -> None:
    script = dir / name
    script.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = mcp ] && [ "$2" = --help ]; then exit 0; fi; echo "STUB:{name} $*"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)


def test_plugin_cursor_manifest_name_and_skills() -> None:
    manifest = _read_json(PLUGIN / ".cursor-plugin" / "plugin.json")
    assert manifest["name"] == "afinar"
    assert manifest["skills"] == "./skills/"
    assert manifest["mcpServers"] == "./mcp.json"
    assert manifest["logo"] == "assets/logo.svg"
    logo = PLUGIN / manifest["logo"]
    assert logo.is_file()
    assert logo.suffix == ".svg"


def test_plugin_claude_manifest_name_and_skills() -> None:
    manifest = _read_json(PLUGIN / ".claude-plugin" / "plugin.json")
    assert manifest["name"] == "afinar"
    assert manifest["displayName"] == "Afinar AI"
    assert manifest["skills"] == "./skills/"
    assert manifest["mcpServers"] == "./.mcp.json"


def test_plugin_version_matches_pyproject() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    cursor_ver = _read_json(PLUGIN / ".cursor-plugin" / "plugin.json")["version"]
    claude_ver = _read_json(PLUGIN / ".claude-plugin" / "plugin.json")["version"]
    assert cursor_ver == version
    assert claude_ver == version


def test_cursor_marketplace_lists_plugin_source() -> None:
    market = _read_json(ROOT / ".cursor-plugin" / "marketplace.json")
    assert len(market["plugins"]) == 1
    entry = market["plugins"][0]
    assert entry["name"] == "afinar"
    assert entry["source"] == "./plugin"
    assert entry.get("logo") == "assets/logo.svg"
    assert (PLUGIN / entry["logo"]).is_file()


def test_claude_marketplace_lists_plugin_source() -> None:
    market = _read_json(ROOT / ".claude-plugin" / "marketplace.json")
    assert len(market["plugins"]) == 1
    entry = market["plugins"][0]
    assert entry["name"] == "afinar"
    assert entry["source"] == "./plugin"


def test_mcp_json_afinar_stdio_no_secrets() -> None:
    cases = (
        ("mcp.json", "${CURSOR_PLUGIN_ROOT}/bin/afinar-mcp"),
        (".mcp.json", "${CLAUDE_PLUGIN_ROOT}/bin/afinar-mcp"),
    )
    wrapper = PLUGIN / "bin" / "afinar-mcp"
    assert wrapper.is_file()
    assert wrapper.stat().st_mode & 0o111
    assert (PLUGIN / "bin" / "skillgate-mcp").stat().st_mode & 0o111
    for name, command in cases:
        path = PLUGIN / name
        text = path.read_text(encoding="utf-8")
        assert "sk-" not in text
        assert "API_KEY" not in text
        assert "/Users/" not in text
        cfg = json.loads(text)
        server = cfg["mcpServers"]["afinar"]
        assert server["command"] == command
        assert server["args"] == ["--root", "."]


def test_afinar_mcp_wrapper_prefers_path_not_secrets() -> None:
    text = (PLUGIN / "bin" / "afinar-mcp").read_text(encoding="utf-8")
    assert "AFINAR_BIN" in text
    assert "SKILLGATE_BIN" in text
    assert '--from "afinar[mcp]" afinar mcp' in text
    assert "skillgate-ai[mcp]" not in text
    assert ".skillgate" not in text
    assert "sk-" not in text


def test_afinar_setup_skill_frontmatter() -> None:
    meta = _skill_frontmatter(PLUGIN / "skills" / "afinar-setup")
    assert meta["name"] == "afinar-setup"
    assert meta.get("description", "").strip()


def test_afinar_dataset_skill_frontmatter() -> None:
    meta = _skill_frontmatter(PLUGIN / "skills" / "afinar-dataset")
    assert meta["name"] == "afinar-dataset"
    assert meta.get("description", "").strip()


def test_afinar_check_skill_frontmatter() -> None:
    meta = _skill_frontmatter(PLUGIN / "skills" / "afinar-check")
    assert meta["name"] == "afinar-check"
    assert meta.get("description", "").strip()


def test_plugin_skills_document_all_mcp_tools() -> None:
    found: set[str] = set()
    for sub in ("afinar-setup", "afinar-dataset", "afinar-check"):
        body = (PLUGIN / "skills" / sub / "SKILL.md").read_text(encoding="utf-8")
        for tool in ALL_MCP_TOOLS:
            if f"`{tool}`" in body:
                found.add(tool)
    assert found == ALL_MCP_TOOLS


def test_plugin_manifests_brand() -> None:
    for rel in (".cursor-plugin/plugin.json", ".claude-plugin/plugin.json"):
        manifest = _read_json(PLUGIN / rel)
        assert manifest["homepage"] == "https://www.afinar-ai.app/"
        assert manifest["author"]["name"] == "Afinar AI contributors"
        assert "afinar" in manifest["keywords"]
        assert "skillgate-ai" in manifest["keywords"]
        assert manifest["repository"] == "https://github.com/vigneshm1995personal/skillgate"


@pytest.mark.skipif(sys.platform == "win32", reason="bash launcher")
@pytest.mark.skipif(shutil.which("bash") is None, reason="no bash")
def test_launcher_prefers_afinar_over_skillgate(tmp_path: Path) -> None:
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    (tmp_path / "plugin").mkdir()
    _stub(venv_bin, "afinar")
    _stub(venv_bin, "skillgate")
    script = PLUGIN / "bin" / "afinar-mcp"
    result = subprocess.run(
        [str(script), "--root", "."],
        env={
            "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
            "HOME": str(tmp_path / "home"),
            "CLAUDE_PLUGIN_ROOT": str(tmp_path / "plugin"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "STUB:afinar mcp --root ."


@pytest.mark.skipif(sys.platform == "win32", reason="bash launcher")
@pytest.mark.skipif(shutil.which("bash") is None, reason="no bash")
def test_launcher_falls_back_to_legacy_skillgate(tmp_path: Path) -> None:
    if Path("/opt/homebrew/bin/afinar").exists() or Path("/usr/local/bin/afinar").exists():
        pytest.skip("system afinar would win over stub")
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    (tmp_path / "plugin").mkdir()
    _stub(venv_bin, "skillgate")
    script = PLUGIN / "bin" / "afinar-mcp"
    result = subprocess.run(
        [str(script), "--root", "."],
        env={
            "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
            "HOME": str(tmp_path / "home"),
            "CLAUDE_PLUGIN_ROOT": str(tmp_path / "plugin"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "STUB:skillgate mcp --root ."


@pytest.mark.skipif(sys.platform == "win32", reason="bash launcher")
@pytest.mark.skipif(shutil.which("bash") is None, reason="no bash")
def test_legacy_launcher_forwards(tmp_path: Path) -> None:
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    (tmp_path / "plugin").mkdir()
    _stub(venv_bin, "afinar")
    script = PLUGIN / "bin" / "skillgate-mcp"
    result = subprocess.run(
        [str(script), "--root", "."],
        env={
            "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
            "HOME": str(tmp_path / "home"),
            "CLAUDE_PLUGIN_ROOT": str(tmp_path / "plugin"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "STUB:afinar mcp --root ."
