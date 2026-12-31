from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from afinar.errors import SkillGateError
from afinar.extras import (
    EXTRA_MESSAGE,
    PDF_SCORING_FEATURE,
    UI_FEATURE,
    MissingExtraError,
    import_extra,
    require_extra,
)

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

UI_MODULES = ("fastapi", "starlette", "uvicorn", "multipart", "python_multipart")
DOCS_MODULES = ("pypdf", "docx", "openpyxl")
DEMO_MODULES = ("reportlab",)

BLOCKER = """
import sys
class _Blocker:
    def find_spec(self, fullname, path=None, target=None):
        top = fullname.split(".", 1)[0]
        if top in set(sys.argv[1].split(",")):
            raise ModuleNotFoundError(f"blocked {{top}}")
        return None
sys.meta_path.insert(0, _Blocker())
"""


def _run_without(
    blocked: tuple[str, ...],
    code: str,
    tmp_path: Path,
    *,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {
        **dict(__import__("os").environ),
        "HOME": str(tmp_path),
        "PYTHONPATH": str(SRC),
    }
    joined = ",".join(blocked)
    full = BLOCKER + code
    return subprocess.run(
        [sys.executable, "-c", full, joined],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd or ROOT),
        timeout=60,
    )


def test_missing_extra_error_contract() -> None:
    err = MissingExtraError("x", "ui")
    assert isinstance(err, ImportError)
    assert isinstance(err, SkillGateError)
    assert err.exit_code == 2
    assert err.render() == str(err)
    assert err.hint is None


def test_missing_extra_message_is_exact() -> None:
    err = MissingExtraError(PDF_SCORING_FEATURE, "docs")
    expected = EXTRA_MESSAGE.format(feature=PDF_SCORING_FEATURE, extra="docs")
    assert str(err) == expected


def test_require_extra_passes_when_installed() -> None:
    require_extra("all", feature="all features")


def test_require_extra_unknown_extra_raises_value_error() -> None:
    with pytest.raises(ValueError, match="Unknown extra"):
        require_extra("nope", feature="nope")


def test_import_extra_wraps_import_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    import afinar.extras as extras_mod

    real = importlib.import_module

    def fake(name: str, *args, **kwargs):
        if name == "fastapi":
            raise ModuleNotFoundError("no fastapi")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(extras_mod.importlib, "import_module", fake)
    with pytest.raises(MissingExtraError) as caught:
        import_extra("fastapi", extra="ui", feature=UI_FEATURE)
    assert isinstance(caught.value.__cause__, ModuleNotFoundError)


def test_core_cli_imports_without_ui_or_docs_extras(tmp_path: Path) -> None:
    proc = _run_without(
        UI_MODULES + DOCS_MODULES + DEMO_MODULES,
        "import afinar.cli; from typer.testing import CliRunner; "
        "from afinar.cli import app; "
        "r=CliRunner().invoke(app, ['--help']); "
        "assert r.exit_code == 0, r.output",
        tmp_path,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_core_modules_import_without_extras(tmp_path: Path) -> None:
    mods = (
        "afinar.gate",
        "afinar.engine",
        "afinar.scorers",
        "afinar.demo_files",
        "afinar.pack",
        "afinar.api_payloads",
        "afinar.checks_show",
        "afinar.compare",
        "afinar.history",
        "afinar.judge_context",
        "afinar.document_text",
    )
    code = ";".join(f"import {m}" for m in mods)
    proc = _run_without(UI_MODULES + DOCS_MODULES + DEMO_MODULES, code, tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_write_pdf_without_demo_extra_raises_friendly_error(tmp_path: Path) -> None:
    proc = _run_without(
        DEMO_MODULES,
        "from pathlib import Path\n"
        "from afinar.demo_files import write_pdf\n"
        "from afinar.extras import MissingExtraError\n"
        "try:\n"
        f" write_pdf(Path({str(tmp_path / 'out.pdf')!r}), 'hi')\n"
        "except MissingExtraError as e:\n"
        " import sys; print(e)\n"
        " ok = e.extra == 'demo' and \"pip install 'afinar[demo]'\" in str(e)\n"
        " sys.exit(0 if ok else 2)\n"
        "raise SystemExit(9)",
        tmp_path,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_checks_show_cli_runs_without_ui_extra(tmp_path: Path) -> None:
    proc = _run_without(
        UI_MODULES,
        "from typer.testing import CliRunner; from afinar.cli import app; "
        "r=CliRunner().invoke(app, ['checks','show','path_efficiency']); "
        "assert r.exit_code == 0",
        tmp_path,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_server_import_without_ui_extra_raises_friendly_error(tmp_path: Path) -> None:
    proc = _run_without(
        UI_MODULES,
        "try:\n import afinar.server\nexcept Exception as e:\n "
        "import sys; print(e); sys.exit(0 if 'afinar[ui]' in str(e) else 1)",
        tmp_path,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_create_app_without_ui_extra_raises_friendly_error(tmp_path: Path) -> None:
    proc = _run_without(
        UI_MODULES,
        "try:\n from afinar.api import create_app\nexcept Exception as e:\n "
        "import sys; print(e); sys.exit(0 if 'afinar[ui]' in str(e) else 1)",
        tmp_path,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_ui_command_without_ui_extra_exits_2_with_install_hint(tmp_path: Path) -> None:
    proc = _run_without(
        UI_MODULES,
        "from typer.testing import CliRunner; from afinar.cli import app; "
        "r=CliRunner().invoke(app, ['ui','--no-browser']); "
        "assert r.exit_code == 2; "
        "plain = ' '.join(r.output.split()); "
        "assert \"pip install 'afinar[ui]'\" in plain",
        tmp_path,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize(
    "module",
    [
        "afinar.api",
        "afinar.api_compare",
        "afinar.api_evals",
        "afinar.api_runs",
        "afinar.api_shims",
        "afinar.api_skills",
        "afinar.local_guard",
        "afinar.server",
    ],
)
def test_ui_modules_each_raise_friendly_error_without_fastapi(module: str, tmp_path: Path) -> None:
    proc = _run_without(
        UI_MODULES,
        f"from afinar.extras import MissingExtraError\n"
        f"try:\n import {module}\nexcept MissingExtraError as e:\n "
        "import sys; sys.exit(0 if e.extra == 'ui' else 2)\n"
        "raise SystemExit(9)",
        tmp_path,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_mcp_extra_declared() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = data["project"]["optional-dependencies"]
    assert "mcp>=" in " ".join(extras["mcp"])
    assert "mcp" in " ".join(extras["all"])


def test_require_extra_mcp_names_extra() -> None:
    from afinar.extras import MCP_FEATURE

    require_extra("mcp", feature=MCP_FEATURE)


def test_pyproject_core_dependencies_are_slim() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = data["project"]["dependencies"]
    assert len(deps) == 7
    extras = data["project"]["optional-dependencies"]
    assert "ui" in extras and "docs" in extras and "demo" in extras and "all" in extras
    assert "fastapi>=" in " ".join(extras["ui"])
    assert "pypdf>=" in " ".join(extras["docs"])
    assert "reportlab>=" in " ".join(extras["demo"])
    assert "reportlab" not in " ".join(extras["docs"])
    assert "demo" not in " ".join(extras["all"])
    assert "reportlab" not in " ".join(extras["dev"])


def test_dockerfile_installs_docs_extra_not_ui() -> None:
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "['optional-dependencies']['docs']" in text
    assert "[ui]" not in text
    assert "fastapi" not in text.lower()


def test_readme_and_quickstart_document_extras() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    quick = (ROOT / "docs" / "quickstart.md").read_text(encoding="utf-8")
    for needle in (
        "afinar[ui]",
        "afinar[docs]",
        "afinar[demo]",
        "afinar[mcp]",
        "afinar[all]",
    ):
        assert needle in readme
        assert needle in quick
