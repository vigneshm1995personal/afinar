from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from test_judge import _cfg
from test_judge_cli import _skill, runner

from afinar.cli import app
from afinar.compat_env import env_override
from afinar.config import load_env
from afinar.harness.cursor_env import cursor_runner_child_env
from afinar.keys import keys_path
from afinar.paths import project_root
from afinar.project_config import load_project_judge
from afinar.sandbox import _user_cache_tmp
from afinar.workspace import init_workspace


def test_project_root_prefers_afinar_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path / "afinar-root"))
    monkeypatch.setenv("SKILLGATE_ROOT", str(tmp_path / "legacy-root"))
    assert project_root() == (tmp_path / "afinar-root").resolve()


def test_dotenv_cannot_set_afinar_trust_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("AFINAR_ROOT=/evil\n", encoding="utf-8")
    monkeypatch.delenv("AFINAR_ROOT", raising=False)
    load_env(tmp_path)
    assert "AFINAR_ROOT" not in os.environ


def test_keys_path_prefers_afinar_when_neither_present(tmp_path: Path) -> None:
    (tmp_path / ".afinar").mkdir()
    assert keys_path(tmp_path) == tmp_path / ".afinar" / "keys"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert keys_path(empty) == empty / ".afinar" / "keys"
    (tmp_path / ".skillgate").mkdir()
    assert keys_path(tmp_path) == tmp_path / ".afinar" / "keys"


def test_project_config_reads_afinar_yaml_when_present(tmp_path: Path) -> None:
    (tmp_path / "afinar.yaml").write_text("judge:\n  provider: openai\n", encoding="utf-8")
    loaded = load_project_judge(tmp_path)
    assert loaded == {"provider": "openai"}


def test_user_cache_tmp_uses_afinar_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_home = tmp_path / "cache"
    cache_home.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_home))
    assert _user_cache_tmp() == cache_home / "afinar" / "tmp"
    (cache_home / "afinar").mkdir()
    (cache_home / "afinar" / "tmp").mkdir()
    assert _user_cache_tmp() == cache_home / "afinar" / "tmp"


def test_cursor_child_env_sets_both_task_names() -> None:
    env = cursor_runner_child_env(_cfg(cursor_api_key="k"), task="t")
    assert env.get("SKILLGATE_TASK") == "t"
    assert env.get("AFINAR_TASK") == "t"


def test_sync_env_override_restores_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKILLGATE_ROOT", "/before")
    monkeypatch.delenv("AFINAR_ROOT", raising=False)
    with pytest.raises(RuntimeError), env_override("ROOT", "/during"):
        raise RuntimeError("boom")
    assert os.environ.get("SKILLGATE_ROOT") == "/before"
    assert "AFINAR_ROOT" not in os.environ


def test_init_gitignores_both_dirs(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    lines = (tmp_path / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".skillgate/" in lines
    assert ".afinar/" in lines
    before = (tmp_path / ".gitignore").read_bytes()
    init_workspace(tmp_path)
    assert (tmp_path / ".gitignore").read_bytes() == before

    partial = tmp_path / "partial"
    partial.mkdir()
    (partial / ".gitignore").write_text(".skillgate/\n", encoding="utf-8")
    init_workspace(partial)
    text = (partial / ".gitignore").read_text(encoding="utf-8")
    assert ".afinar/" in text.splitlines()


def test_cli_json_not_polluted_by_legacy_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = _skill(tmp_path)
    monkeypatch.setenv("SKILLGATE_ROOT", str(tmp_path))
    monkeypatch.setenv("SKILLGATE_JUDGE_MODEL", "x")
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["judge", "show", str(dest), "--json"])
    assert result.exit_code == 0
    parsed = json.loads(result.stdout)
    assert parsed
    assert "deprecated" not in result.output.lower()
