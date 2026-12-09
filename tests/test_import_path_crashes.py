"""CLI import and check must not crash outside the trusted-root fast path (CHOE-58 QA)."""

from __future__ import annotations

import io
import json
import os
import shutil
import zipfile
from pathlib import Path

import pytest
import typer
from conftest import plain_text
from typer.testing import CliRunner

from afinar.allow_root import get_cli_allow_root, set_cli_allow_root
from afinar.cli import app
from afinar.path_traversal import PathTraversalError

runner = CliRunner()


def _skill_md(name: str | None = "demo") -> str:
    head = f"name: {name}\n" if name is not None else ""
    desc = "Demo skill for import tests. Use when testing."
    return f"---\n{head}description: {desc}\n---\n\n# Demo\n"


def _clean(result) -> str:
    out = plain_text(result.stdout + result.stderr)
    assert "Traceback" not in out
    assert result.exception is None or isinstance(result.exception, SystemExit), out
    return out


@pytest.fixture
def real_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No legacy root env, no allow-root, cwd in a workspace with skills/ — like a real shell."""
    ws = tmp_path / "ws"
    (ws / "skills").mkdir(parents=True)
    monkeypatch.delenv("SKILL" + "GATE_ROOT", raising=False)
    monkeypatch.setattr("afinar.allow_root.read_user_allow_root_file", lambda: None)
    monkeypatch.chdir(ws)
    set_cli_allow_root(None)
    return ws


@pytest.fixture
def outside(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("outside")
    (out / "demo").mkdir()
    (out / "demo" / "SKILL.md").write_text(_skill_md(), encoding="utf-8")
    return out


def test_import_md_creates_pack_in_workspace(real_workspace: Path, outside: Path) -> None:
    md = outside / "SKILL.md"
    md.write_text(_skill_md(), encoding="utf-8")
    result = runner.invoke(app, ["import", "--md", str(md)])
    assert result.exit_code == 0
    _clean(result)
    assert (real_workspace / "skills" / "demo" / "SKILL.md").is_file()


def test_import_zip_copies_files_into_workspace(real_workspace: Path) -> None:
    ws = real_workspace
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("demo/SKILL.md", _skill_md())
        zf.writestr("demo/references/notes.md", "notes")
    zip_path = ws / "demo.zip"
    zip_path.write_bytes(buf.getvalue())
    result = runner.invoke(app, ["import", "--zip", str(zip_path)])
    assert result.exit_code == 0
    _clean(result)
    assert (ws / "skills" / "demo" / "SKILL.md").is_file()
    assert (ws / "skills" / "demo" / "references" / "notes.md").is_file()


def test_import_git_url_imports_cloned_skill(
    real_workspace: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = real_workspace

    def fake(_url: str, work: Path) -> None:
        shutil.copytree(outside / "demo", work / "skills" / "demo")

    monkeypatch.setattr("afinar.sync._clone", fake)
    result = runner.invoke(app, ["import", "https://example.com/org/skills.git"])
    assert result.exit_code == 0
    _clean(result)
    assert (ws / "skills" / "demo" / "SKILL.md").is_file()
    assert list((ws / "skills").glob("sg-import-*")) == []


def test_import_git_url_root_skill_uses_frontmatter_slug(
    real_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = real_workspace

    def fake_a(_url: str, work: Path) -> None:
        (work / "SKILL.md").write_text(_skill_md("rooty"), encoding="utf-8")

    monkeypatch.setattr("afinar.sync._clone", fake_a)
    result = runner.invoke(app, ["import", "https://example.com/org/some-repo.git"])
    assert result.exit_code == 0
    _clean(result)
    assert (ws / "skills" / "rooty" / "SKILL.md").is_file()
    assert list((ws / "skills").glob("sg-import-*")) == []

    def fake_b(_url: str, work: Path) -> None:
        (work / "SKILL.md").write_text(_skill_md(None), encoding="utf-8")

    monkeypatch.setattr("afinar.sync._clone", fake_b)
    result = runner.invoke(app, ["import", "https://example.com/org/fallback-repo.git/"])
    assert result.exit_code == 0
    _clean(result)
    assert (ws / "skills" / "fallback-repo" / "SKILL.md").is_file()
    assert list((ws / "skills").glob("sg-import-*")) == []


def test_import_folder_outside_workspace_copies_into_skills(
    real_workspace: Path, outside: Path
) -> None:
    result = runner.invoke(app, ["import", str(outside / "demo")])
    assert result.exit_code == 0
    _clean(result)
    assert (real_workspace / "skills" / "demo" / "SKILL.md").is_file()
    assert get_cli_allow_root() is None


def test_import_folder_relative_dotdot_path(real_workspace: Path, outside: Path) -> None:
    rel = Path("..") / ".." / outside.name / "demo"
    result = runner.invoke(app, ["import", str(rel)])
    assert result.exit_code == 0
    _clean(result)
    assert (real_workspace / "skills" / "demo" / "SKILL.md").is_file()


def test_import_folder_without_skill_md_is_clean_error(real_workspace: Path, outside: Path) -> None:
    result = runner.invoke(app, ["import", str(outside / "missing")])
    assert result.exit_code == 1
    out = _clean(result)
    assert "contains SKILL.md" in out
    assert "--allow-root" not in out


def test_import_library_still_rejects_outside_folder_without_allow_root(
    real_workspace: Path, outside: Path
) -> None:
    from afinar.api_intake import import_path_or_git_result, import_skill_folder

    ws = real_workspace
    with pytest.raises(PathTraversalError):
        import_skill_folder(ws, outside / "demo")
    with pytest.raises(PathTraversalError):
        import_path_or_git_result(ws, str(outside / "demo"))
    assert not (ws / "skills" / "demo").exists()

    result = runner.invoke(app, ["import", str(outside / "demo")])
    assert result.exit_code == 0
    assert get_cli_allow_root() is None

    with pytest.raises(PathTraversalError):
        import_skill_folder(ws, outside / "demo")


def test_import_zip_traversal_entries_never_escape_workspace(
    real_workspace: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    ws = real_workspace
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("demo/SKILL.md", _skill_md())
        zf.writestr("../escape.txt", "bad")
        zf.writestr("demo/../../escape2.txt", "bad2")
        zf.writestr("/abs/escape3.txt", "bad3")
        zf.writestr("demo/ok.txt", "ok")
    zip_path = ws / "evil.zip"
    zip_path.write_bytes(buf.getvalue())
    result = runner.invoke(app, ["import", "--zip", str(zip_path)])
    assert result.exit_code == 0
    _clean(result)
    assert (ws / "skills" / "demo" / "SKILL.md").is_file()
    assert (ws / "skills" / "demo" / "ok.txt").is_file()
    assert list(tmp_path_factory.getbasetemp().rglob("escape*.txt")) == []
    assert not Path("/abs/escape3.txt").exists()


def test_import_md_name_with_dotdot_is_rejected_cleanly(real_workspace: Path) -> None:
    ws = real_workspace
    md = ws / "evil.md"
    md.write_text(
        "---\nname: ../../evil\ndescription: x\n---\n# x\n",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["import", "--md", str(md)])
    assert result.exit_code == 1
    _clean(result)
    out = plain_text(result.stdout + result.stderr)
    assert "Skill names are lowercase" in out
    assert not (ws / "skills" / "evil").exists()
    assert not (ws.parent / "evil").exists()


def test_new_pack_dir_rule_does_not_open_other_workspace_dirs(
    real_workspace: Path, outside: Path
) -> None:
    from afinar.fs_anchor import FsAnchor
    from afinar.trusted_roots import pack_access_root

    ws = real_workspace
    (ws / "skills" / "fresh").mkdir(parents=True)
    (ws / "other" / "newdir").mkdir(parents=True)
    (ws / "skills" / "a" / "b" / "c").mkdir(parents=True)
    (outside / "empty").mkdir(parents=True)
    (ws / "skills" / "notadir").touch()
    link = ws / "skills" / "link"
    if link.exists():
        link.unlink()
    os.symlink(outside / "empty", link)

    assert pack_access_root(ws / "skills" / "fresh") == (
        FsAnchor.WORKSPACE,
        ("skills", "fresh"),
    )
    for bad in (
        ws / "other" / "newdir",
        ws / "skills" / "a" / "b" / "c",
        outside / "empty",
        ws / "skills" / "notadir",
        ws / "skills" / "link",
    ):
        with pytest.raises(PathTraversalError):
            pack_access_root(bad)


def test_temporary_allow_root_restores_previous_value(tmp_path: Path) -> None:
    from afinar.allow_root import temporary_allow_root

    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()

    set_cli_allow_root(a)
    with temporary_allow_root(b):
        assert get_cli_allow_root() == os.path.realpath(b)
    assert get_cli_allow_root() == os.path.realpath(a)

    with pytest.raises(RuntimeError), temporary_allow_root(b):
        raise RuntimeError
    assert get_cli_allow_root() == os.path.realpath(a)

    set_cli_allow_root(None)
    with temporary_allow_root(b):
        pass
    assert get_cli_allow_root() is None


def test_check_outside_workspace_is_clean_error(real_workspace: Path, outside: Path) -> None:
    result = runner.invoke(app, ["check", str(outside / "demo")])
    assert result.exit_code == 2
    out = _clean(result)
    assert "--allow-root" in out


def test_check_outside_workspace_json_is_clean_error(real_workspace: Path, outside: Path) -> None:
    result = runner.invoke(app, ["check", str(outside / "demo"), "--json"])
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["exit_code"] == 2
    assert "--allow-root" in payload["error"]
    assert "Traceback" not in result.stdout + result.stderr


def test_check_allow_root_relative_path_is_resolved(
    real_workspace: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake(target: Path, **_kw: object) -> None:
        from afinar.trusted_roots import pack_access_root

        pack_access_root(target)
        raise typer.Exit(7)

    monkeypatch.setattr("afinar.cli.cmd_gate.run_check", fake)
    rel = Path("..") / ".." / outside.name
    result = runner.invoke(
        app,
        ["check", str(outside / "demo"), "--allow-root", str(rel)],
    )
    assert result.exit_code == 7
    out = _clean(result)
    assert "outside the workspace" not in out
