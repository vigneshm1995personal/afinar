from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import plain_text

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden" / "cli_help.json"


def _venv_bin(name: str) -> str | None:
    return shutil.which(name, path=str(Path(sys.executable).parent))


def _legacy_argv(extra: list[str]) -> list[str]:
    exe = _venv_bin("skillgate")
    if exe:
        return [exe, *extra]
    return [
        sys.executable,
        "-c",
        "import sys; sys.argv=['skillgate', *sys.argv[1:]]; "
        "from afinar._legacy_cli import main; main()",
        *extra,
    ]


def _afinar_argv(extra: list[str]) -> list[str]:
    exe = _venv_bin("afinar")
    if exe:
        return [exe, *extra]
    return [
        sys.executable,
        "-c",
        "import sys; sys.argv=['afinar', *sys.argv[1:]]; from afinar.cli import app; app()",
        *extra,
    ]


def _help_stdout(stdout: str) -> str:
    lines = [line.rstrip() for line in plain_text(stdout).splitlines()]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines) + "\n" if lines else ""


def _sub_env() -> dict[str, str]:
    env = {
        **os.environ,
        "COLUMNS": "100",
        "NO_COLOR": "1",
        "TERM": "dumb",
        "_TYPER_FORCE_DISABLE_TERMINAL": "1",
    }
    for key in list(env):
        if key.startswith("AFINAR_"):
            del env[key]
    return env


def test_should_notify_matrix() -> None:
    from afinar._legacy_cli import should_notify

    assert should_notify([]) is True
    assert should_notify(["--help"]) is True
    assert should_notify(["check", "x"]) is True
    assert should_notify(["--version"]) is True
    assert should_notify(["mcp"]) is False
    assert should_notify(["mcp", "--root", "x"]) is False
    assert should_notify(["mcp", "--help"]) is False


def test_legacy_name() -> None:
    from afinar._legacy_cli import legacy_name

    assert legacy_name("/x/skillgate") == "skillgate"
    assert legacy_name("/x/skillgate-ai") == "skillgate-ai"
    assert legacy_name("C:\\x\\skillgate-ai.exe") == "skillgate-ai"


def test_notice_text_exact() -> None:
    from afinar._legacy_cli import notice_text

    assert notice_text("skillgate") == (
        "Deprecated: the `skillgate` command is now `afinar`. "
        "`skillgate` stops working after 2027-03; use `afinar` instead.\n"
    )


def test_main_notifies_once_on_stderr(capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    import afinar._legacy_cli as lc

    monkeypatch.setattr(sys, "argv", ["skillgate", "--help"])
    lc._notified = False
    monkeypatch.setattr("afinar.cli.app", lambda: None)

    lc.main()
    lc.main()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.count("Deprecated:") == 1


def test_main_silent_for_mcp(capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    import afinar._legacy_cli as lc

    monkeypatch.setattr(sys, "argv", ["skillgate", "mcp"])
    lc._notified = False
    monkeypatch.setattr("afinar.cli.app", lambda: None)
    lc.main()
    assert capsys.readouterr().err == ""


def test_legacy_script_help_subprocess() -> None:
    import afinar._legacy_cli as lc

    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))[""]
    proc = subprocess.run(
        _legacy_argv(["--help"]),
        cwd=ROOT,
        env=_sub_env(),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert _help_stdout(proc.stdout) == golden.replace("Usage: afinar ", "Usage: skillgate ", 1)
    assert proc.stderr == lc.notice_text("skillgate")
    assert "Usage: skillgate " in proc.stdout


def test_afinar_help_matches_golden_subprocess() -> None:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))[""]
    proc = subprocess.run(
        _afinar_argv(["--help"]),
        cwd=ROOT,
        env=_sub_env(),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    expected = golden.replace("Usage: skillgate ", "Usage: afinar ", 1)
    assert _help_stdout(proc.stdout) == expected
    assert proc.stderr == ""


def test_legacy_json_stdout_stays_valid(tmp_path: Path) -> None:
    from test_judge_cli import _skill

    ws = tmp_path / "ws"
    ws.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    pack = _skill(ws)
    env = {**_sub_env(), "SKILLGATE_ROOT": str(ws), "HOME": str(home)}
    proc = subprocess.run(
        _legacy_argv(["judge", "show", str(pack), "--json"]),
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    json.loads(proc.stdout)
    assert proc.stderr.count("is now `afinar`") == 1


def test_legacy_mcp_stdio_silent(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    proc = subprocess.run(
        _legacy_argv(["mcp", "--root", str(tmp_path)]),
        cwd=ROOT,
        env=_sub_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.stdout == ""
    assert "Deprecated:" not in proc.stderr
