from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from skillgate_ai.compat_env import (
    _reset_legacy_warnings,
    child_env,
    env_flag,
    env_get,
    env_is_set,
    env_opt,
    env_override,
    env_raw,
    env_setdefault,
    env_str,
    legacy_name,
    new_name,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "skillgate_ai"


def test_new_name_wins_over_legacy(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("AFINAR_MODE", "cloud")
    monkeypatch.setenv("SKILLGATE_MODE", "local")
    _reset_legacy_warnings()
    caplog.set_level("WARNING", logger="skillgate_ai.compat_env")
    assert env_raw("MODE") == "cloud"
    assert caplog.records == []


def test_legacy_only_returns_value_verbatim(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKILLGATE_ROOT", " /x ")
    monkeypatch.delenv("AFINAR_ROOT", raising=False)
    assert env_raw("ROOT") == " /x "


def test_legacy_only_warns_once_per_variable(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("SKILLGATE_ROOT", "/r")
    monkeypatch.setenv("SKILLGATE_MODE", "local")
    monkeypatch.delenv("AFINAR_ROOT", raising=False)
    monkeypatch.delenv("AFINAR_MODE", raising=False)
    _reset_legacy_warnings()
    caplog.set_level("WARNING", logger="skillgate_ai.compat_env")
    for _ in range(3):
        env_raw("ROOT")
    for _ in range(2):
        env_raw("MODE")
    assert len(caplog.records) == 2
    msg = caplog.records[0].getMessage()
    assert "SKILLGATE_ROOT" in msg
    assert "AFINAR_ROOT" in msg
    assert "2027-03" in msg


def test_empty_new_falls_back_to_legacy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AFINAR_JUDGE", "  ")
    monkeypatch.setenv("SKILLGATE_JUDGE", "openai")
    assert env_raw("JUDGE") == "openai"


def test_neither_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKILLGATE_MODEL", raising=False)
    monkeypatch.delenv("AFINAR_MODEL", raising=False)
    assert env_raw("MODEL") is None
    assert env_get("MODEL", "d") == "d"
    assert env_str("MODEL") == ""
    assert env_opt("MODEL") is None
    assert env_is_set("MODEL") is False


def test_env_get_keeps_empty_legacy_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKILLGATE_MODEL", "")
    monkeypatch.delenv("AFINAR_MODEL", raising=False)
    assert env_get("MODEL", "d") == ""


@pytest.mark.parametrize(
    ("raw", "default", "expected"),
    [
        ("", True, True),
        ("", False, False),
        ("0", True, False),
        ("0", False, False),
        ("false", True, False),
        ("false", False, False),
        ("OFF", True, False),
        ("OFF", False, False),
        ("1", False, True),
        ("1", True, True),
        ("Yes", False, True),
        ("Yes", True, True),
        ("maybe", True, True),
        ("maybe", False, False),
    ],
)
def test_env_flag_matrix(
    monkeypatch: pytest.MonkeyPatch, raw: str, default: bool, expected: bool
) -> None:
    monkeypatch.delenv("AFINAR_JUDGE_WHY", raising=False)
    if raw:
        monkeypatch.setenv("SKILLGATE_JUDGE_WHY", raw)
    else:
        monkeypatch.delenv("SKILLGATE_JUDGE_WHY", raising=False)
    assert env_flag("JUDGE_WHY", default) == expected


def test_env_is_set_membership(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKILLGATE_X", "")
    monkeypatch.delenv("AFINAR_X", raising=False)
    assert env_is_set("X") is True
    monkeypatch.delenv("SKILLGATE_Y", raising=False)
    monkeypatch.setenv("AFINAR_Y", "1")
    assert env_is_set("Y") is True


@pytest.mark.parametrize("bad", ["SKILLGATE_ROOT", "AFINAR_ROOT", "", "root"])
def test_suffix_validation_rejects_prefixed_names(bad: str) -> None:
    with pytest.raises(ValueError):
        env_raw(bad)


def test_child_env_sets_both_names() -> None:
    assert child_env("TASK", "p") == {"SKILLGATE_TASK": "p", "AFINAR_TASK": "p"}


def test_env_setdefault_sets_both_when_neither(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKILLGATE_ROOT", raising=False)
    monkeypatch.delenv("AFINAR_ROOT", raising=False)
    env_setdefault("ROOT", "/x")
    assert os.environ["SKILLGATE_ROOT"] == "/x"
    assert os.environ["AFINAR_ROOT"] == "/x"


def test_env_setdefault_noop_when_legacy_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKILLGATE_ROOT", "/old")
    monkeypatch.delenv("AFINAR_ROOT", raising=False)
    env_setdefault("ROOT", "/new")
    assert os.environ["SKILLGATE_ROOT"] == "/old"
    assert "AFINAR_ROOT" not in os.environ


def test_env_setdefault_noop_when_new_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKILLGATE_ROOT", raising=False)
    monkeypatch.setenv("AFINAR_ROOT", "/new")
    env_setdefault("ROOT", "/x")
    assert os.environ["AFINAR_ROOT"] == "/new"
    assert "SKILLGATE_ROOT" not in os.environ


def test_env_override_sets_and_restores_both(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKILLGATE_ROOT", "/before")
    monkeypatch.delenv("AFINAR_ROOT", raising=False)
    with env_override("ROOT", "/during"):
        assert os.environ["SKILLGATE_ROOT"] == "/during"
        assert os.environ["AFINAR_ROOT"] == "/during"
    assert os.environ["SKILLGATE_ROOT"] == "/before"
    assert "AFINAR_ROOT" not in os.environ

    monkeypatch.delenv("SKILLGATE_ROOT", raising=False)
    with pytest.raises(RuntimeError), env_override("ROOT", "/during"):
        raise RuntimeError("boom")
    assert "SKILLGATE_ROOT" not in os.environ
    assert "AFINAR_ROOT" not in os.environ


def test_legacy_warning_never_printed() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("AFINAR_")}
    env["SKILLGATE_MODE"] = "local"
    src = Path(__file__).resolve().parents[1] / "src"
    env["PYTHONPATH"] = str(src)
    proc = subprocess.run(
        [sys.executable, "-c", "from skillgate_ai.compat_env import env_raw; env_raw('MODE')"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.stdout == ""
    assert proc.stderr == ""


def test_compat_env_is_stdlib_leaf() -> None:
    for path in (SRC / "compat_env.py", SRC / "compat_paths.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("skillgate_ai")
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("skillgate_ai")


def test_new_legacy_name_helpers() -> None:
    assert new_name("ROOT") == "AFINAR_ROOT"
    assert legacy_name("ROOT") == "SKILLGATE_ROOT"
