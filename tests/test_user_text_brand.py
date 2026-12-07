"""User-visible Afinar AI branding (CHOE-58 PR3 commit 3)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from conftest import plain_text
from typer.testing import CliRunner

from afinar import config, errors, examples, project_config, server, suite, trusted_roots
from afinar.cli import app
from afinar.compat_paths import (
    LEGACY_PROJECT_CONFIG,
    LEGACY_PROJECT_DIRNAME,
    NEW_PROJECT_CONFIG,
    NEW_PROJECT_DIRNAME,
)
from afinar.engine import SuiteReport, TaskReport
from afinar.errors import AfinarError
from afinar.report import format_cli, format_github

_LEGACY = re.compile(r"(?i)skill ?gate")

runner = CliRunner()


def test_error_hints_name_afinar_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    texts: list[str] = []
    exc = config.missing_key_error(for_codex=True)
    texts.append(exc.render())
    texts.append(errors.harness_http_error(401).render())
    with pytest.raises(AfinarError) as caught:
        examples.bundled_example("does-not-exist")
    texts.append(caught.value.render())
    p = tmp_path / "suite.yaml"
    p.write_text("cases: []\n", encoding="utf-8")
    with pytest.raises(AfinarError) as caught_suite:
        suite.load_suite(p)
    texts.append(caught_suite.value.render())
    monkeypatch.setattr(trusted_roots, "user_home_for_allow_root", lambda: tmp_path)
    texts.append(trusted_roots._outside_pack_root_msg())
    for blob in texts:
        assert "afinar " in blob
        assert not _LEGACY.search(blob), blob
    assert "~/.afinar/allow-root" in texts[-1]


def test_allow_root_message_uses_real_home_state_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / LEGACY_PROJECT_DIRNAME).mkdir()
    monkeypatch.setattr(trusted_roots, "user_home_for_allow_root", lambda: tmp_path)
    msg = trusted_roots._outside_pack_root_msg()
    assert f"~/{LEGACY_PROJECT_DIRNAME}/allow-root" in msg


def test_server_html_says_afinar_ai(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("fastapi")
    assert "<title>Afinar AI</title>" in server._MISSING_UI
    assert "afinar ui" in server._MISSING_UI
    assert not _LEGACY.search(server._MISSING_UI)

    class _Uvicorn:
        @staticmethod
        def run(*_a, **_k) -> None:
            return None

    monkeypatch.setattr(server, "import_extra", lambda *_a, **_k: _Uvicorn)
    monkeypatch.setattr(server, "_ensure_port_free", lambda *_a: None)
    monkeypatch.setattr(server, "create_app", lambda **_k: object())
    monkeypatch.setattr(server, "attach_static", lambda _app: None)
    server.serve_ui(root=tmp_path)
    out = capsys.readouterr().out
    assert "Afinar AI UI (local, no account) at http://127.0.0.1:8765/" in out


def test_report_header_says_afinar_ai() -> None:
    task = TaskReport(
        task_id="t1",
        prompt="p",
        expect_skill="pdf",
        passed=True,
        scores=[],
        selected_skill="pdf",
        failures=[],
        judge=None,
    )
    report = SuiteReport(
        suite="suite",
        title="title",
        skill="pdf",
        harness="cursor-agent",
        sandbox="local",
        passed=True,
        tasks=[task],
        config=None,
    )
    cli = format_cli(report)
    gh = format_github(report)
    assert cli.splitlines()[0].startswith("Afinar AI  ·  title  ·")
    assert "## " in gh and "Afinar AI · " in gh
    assert not _LEGACY.search(cli)
    assert not _LEGACY.search(gh)


@pytest.mark.parametrize(
    ("legacy", "expected"),
    [(True, LEGACY_PROJECT_DIRNAME), (False, NEW_PROJECT_DIRNAME)],
)
def test_keys_messages_use_real_state_dirname(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    legacy: bool,
    expected: str,
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    if legacy:
        (proj / LEGACY_PROJECT_DIRNAME).mkdir()
    monkeypatch.setenv("AFINAR_ROOT", str(proj))
    monkeypatch.chdir(proj)
    result = runner.invoke(app, ["keys", "set", "OPENAI_API_KEY", "sk-test-not-real"])
    assert result.exit_code == 0
    out = plain_text(result.stdout)
    assert f"(`{expected}/keys`)" in out
    assert (proj / expected / "keys").is_file()


def test_keys_list_home_source_uses_real_dirname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    keys_file = home / LEGACY_PROJECT_DIRNAME / "keys"
    keys_file.parent.mkdir(parents=True)
    keys_file.write_text("OPENAI_API_KEY=home-k\n", encoding="utf-8")
    keys_file.chmod(0o600)
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("AFINAR_ROOT", str(proj))
    monkeypatch.chdir(proj)
    result = runner.invoke(app, ["keys", "list"])
    assert result.exit_code == 0
    out = plain_text(result.stdout)
    assert f"~/{LEGACY_PROJECT_DIRNAME}/keys" in out


@pytest.mark.parametrize("name", [LEGACY_PROJECT_CONFIG, NEW_PROJECT_CONFIG])
def test_project_config_errors_name_real_file(tmp_path: Path, name: str) -> None:
    (tmp_path / name).write_text("judge: [\n", encoding="utf-8")
    with pytest.raises(AfinarError) as caught:
        project_config.load_project_judge(tmp_path)
    assert caught.value.message == f"{name} is not valid YAML."
