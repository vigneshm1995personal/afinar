from __future__ import annotations

import stat
from pathlib import Path

import pytest

import afinar.compat_paths as compat_paths
from afinar.compat_paths import (
    LEGACY_CACHE_DIRNAME,
    LEGACY_PROJECT_CONFIG,
    LEGACY_PROJECT_DIRNAME,
    NEW_CACHE_DIRNAME,
    NEW_PROJECT_CONFIG,
    NEW_PROJECT_DIRNAME,
    PREFER_NEW_WHEN_NEITHER_EXISTS,
    WORKSPACE_STATE_DIRNAME,
    cache_dir_under,
    migrate_legacy_dir,
    project_config_file,
    state_dir_under,
)


def test_state_dir_legacy_only_resolves_legacy(tmp_path: Path) -> None:
    (tmp_path / LEGACY_PROJECT_DIRNAME).mkdir()
    assert state_dir_under(tmp_path) == tmp_path / LEGACY_PROJECT_DIRNAME


def test_state_dir_new_only_resolves_new(tmp_path: Path) -> None:
    (tmp_path / NEW_PROJECT_DIRNAME).mkdir()
    assert state_dir_under(tmp_path) == tmp_path / NEW_PROJECT_DIRNAME


def test_state_dir_both_resolves_new(tmp_path: Path) -> None:
    (tmp_path / LEGACY_PROJECT_DIRNAME).mkdir()
    (tmp_path / NEW_PROJECT_DIRNAME).mkdir()
    assert state_dir_under(tmp_path) == tmp_path / NEW_PROJECT_DIRNAME


def test_state_dir_neither_resolves_new_by_default(tmp_path: Path) -> None:
    assert state_dir_under(tmp_path) == tmp_path / NEW_PROJECT_DIRNAME


def _touch_config(root: Path, name: str) -> None:
    (root / name).write_text("judge: {}\n", encoding="utf-8")


@pytest.mark.parametrize("prefer_new", [False, True])
@pytest.mark.parametrize(
    ("scenario", "expected_when_false", "expected_when_true"),
    [
        ("legacy_only", LEGACY_PROJECT_CONFIG, LEGACY_PROJECT_CONFIG),
        ("new_only", NEW_PROJECT_CONFIG, NEW_PROJECT_CONFIG),
        ("both", NEW_PROJECT_CONFIG, NEW_PROJECT_CONFIG),
        ("neither", LEGACY_PROJECT_CONFIG, NEW_PROJECT_CONFIG),
    ],
)
def test_project_config_file_pick_scenarios(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    prefer_new: bool,
    expected_when_false: str,
    expected_when_true: str,
) -> None:
    if scenario in {"legacy_only", "both"}:
        _touch_config(tmp_path, LEGACY_PROJECT_CONFIG)
    if scenario in {"new_only", "both"}:
        _touch_config(tmp_path, NEW_PROJECT_CONFIG)
    monkeypatch.setattr(compat_paths, "PREFER_NEW_WHEN_NEITHER_EXISTS", prefer_new)
    expected = expected_when_true if prefer_new else expected_when_false
    assert project_config_file(tmp_path) == tmp_path / expected


@pytest.mark.parametrize("prefer_new", [False, True])
@pytest.mark.parametrize(
    ("scenario", "expected_when_false", "expected_when_true"),
    [
        ("legacy_only", LEGACY_CACHE_DIRNAME, LEGACY_CACHE_DIRNAME),
        ("new_only", NEW_CACHE_DIRNAME, NEW_CACHE_DIRNAME),
        ("both", NEW_CACHE_DIRNAME, NEW_CACHE_DIRNAME),
        ("neither", LEGACY_CACHE_DIRNAME, NEW_CACHE_DIRNAME),
    ],
)
def test_cache_dir_under_pick_scenarios(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    prefer_new: bool,
    expected_when_false: str,
    expected_when_true: str,
) -> None:
    if scenario in {"legacy_only", "both"}:
        (tmp_path / LEGACY_CACHE_DIRNAME).mkdir()
    if scenario in {"new_only", "both"}:
        (tmp_path / NEW_CACHE_DIRNAME).mkdir()
    monkeypatch.setattr(compat_paths, "PREFER_NEW_WHEN_NEITHER_EXISTS", prefer_new)
    expected = expected_when_true if prefer_new else expected_when_false
    assert cache_dir_under(tmp_path) == tmp_path / expected


def test_prefer_new_flag_defaults_true() -> None:
    assert PREFER_NEW_WHEN_NEITHER_EXISTS is True


def test_workspace_state_dirname_is_legacy() -> None:
    assert WORKSPACE_STATE_DIRNAME == ".skillgate"


def test_workspace_state_dirname_ignores_prefer_new() -> None:
    assert PREFER_NEW_WHEN_NEITHER_EXISTS is True
    assert WORKSPACE_STATE_DIRNAME == LEGACY_PROJECT_DIRNAME == ".skillgate"


def test_migrate_copies_tree_and_keeps_legacy(tmp_path: Path) -> None:
    old = tmp_path / LEGACY_PROJECT_DIRNAME
    new = tmp_path / NEW_PROJECT_DIRNAME
    old.mkdir()
    secret = old / "keys"
    secret.mkdir(mode=0o700)
    keyfile = secret / "keys"
    keyfile.write_text("x=1\n", encoding="utf-8")
    keyfile.chmod(0o600)
    assert migrate_legacy_dir(old, new) is True
    assert new.is_dir()
    copied = new / "keys" / "keys"
    assert copied.read_text(encoding="utf-8") == "x=1\n"
    assert stat.S_IMODE(copied.stat().st_mode) == 0o600
    assert old.is_dir()
    assert keyfile.read_text(encoding="utf-8") == "x=1\n"


def test_migrate_never_clobbers_existing_new(tmp_path: Path) -> None:
    old = tmp_path / LEGACY_PROJECT_DIRNAME
    new = tmp_path / NEW_PROJECT_DIRNAME
    old.mkdir()
    (old / "a.txt").write_text("from-old", encoding="utf-8")
    new.mkdir()
    (new / "x.txt").write_text("keep", encoding="utf-8")
    assert migrate_legacy_dir(old, new) is False
    assert (new / "x.txt").read_text(encoding="utf-8") == "keep"
    assert not (new / "a.txt").exists()


def test_migrate_is_idempotent(tmp_path: Path) -> None:
    old = tmp_path / LEGACY_PROJECT_DIRNAME
    new = tmp_path / NEW_PROJECT_DIRNAME
    old.mkdir()
    (old / "f.txt").write_text("1", encoding="utf-8")
    assert migrate_legacy_dir(old, new) is True
    assert migrate_legacy_dir(old, new) is False
    assert not list(tmp_path.glob("*.migrating-*"))


def test_migrate_missing_legacy_is_noop(tmp_path: Path) -> None:
    new = tmp_path / NEW_PROJECT_DIRNAME
    assert migrate_legacy_dir(tmp_path / LEGACY_PROJECT_DIRNAME, new) is False
    assert not new.exists()
