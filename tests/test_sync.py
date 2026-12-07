from __future__ import annotations

import os
import plistlib
import subprocess
from pathlib import Path

import pytest
from conftest import plain_text
from typer.testing import CliRunner

from afinar.cli import app
from afinar.sync import _redact_repo_url, _validate_repo_url, install_launchd_plist, sync_once

runner = CliRunner()


def _init_repo(path: Path, skills: list[str]) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    for name in skills:
        folder = path / "skills" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(
            "---\n"
            f"name: {name}\n"
            "description: A skill for sync tests. Use when verifying install.\n"
            "---\n\n"
            f"# {name}\n",
            encoding="utf-8",
        )
    subprocess.run(["git", "add", "-A"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=Test",
            "commit",
            "-m",
            "seed",
        ],
        cwd=path,
        check=True,
        capture_output=True,
    )
    return path


def test_validate_repo_url_and_redact() -> None:
    url = _validate_repo_url("https://github.com/example/skills.git")
    assert url.startswith("https://")
    assert "@" not in _redact_repo_url("https://user:secret@github.com/x/y.git")


def test_sync_copies_skills_into_targets(project_root: Path, tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo", ["notes", "pdf-tools"])
    result = sync_once(str(repo), targets=["cursor", "codex", "claude"])
    assert set(result["skills"]) == {"notes", "pdf-tools"}
    for target in ("cursor", "codex", "claude"):
        root = Path(os.environ[f"SKILLGATE_{target.upper()}_SKILLS"])
        assert (root / "notes" / "SKILL.md").is_file()
        assert (root / "pdf-tools" / "SKILL.md").is_file()


def test_sync_skips_skill_whose_latest_check_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from afinar.history import append_eval

    repo = _init_repo(tmp_path / "repo", ["ok-skill", "red-skill"])
    monkeypatch.setenv("AFINAR_ROOT", str(repo))
    append_eval(repo / "skills" / "red-skill", run_id="red", passed=False)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=Test",
            "commit",
            "-m",
            "red history",
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    sync_once(str(repo), targets=["cursor"])
    cursor_root = Path(os.environ["SKILLGATE_CURSOR_SKILLS"])
    assert (cursor_root / "ok-skill" / "SKILL.md").is_file()
    assert not (cursor_root / "red-skill").exists()


def test_sync_cli_reports_skipped_not_synced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from afinar.history import append_eval

    repo = _init_repo(tmp_path / "repo", ["ok-skill", "red-skill"])
    monkeypatch.setenv("AFINAR_ROOT", str(repo))
    append_eval(repo / "skills" / "red-skill", run_id="red", passed=False)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=Test",
            "commit",
            "-m",
            "red history",
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    result = runner.invoke(app, ["sync", "--repo", str(repo), "--targets", "cursor"])
    out = plain_text(result.stdout + result.stderr)
    assert result.exit_code == 0, out
    assert "skipped red-skill: latest check did not pass" in out
    assert "synced  red-skill" not in out
    assert "synced  ok-skill" in out


def test_sync_failed_copy_leaves_existing_install(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cursor_root = Path(os.environ["SKILLGATE_CURSOR_SKILLS"])
    existing = cursor_root / "notes"
    existing.mkdir(parents=True)
    marker = existing / "KEEP.txt"
    marker.write_text("old-install", encoding="utf-8")
    repo = _init_repo(tmp_path / "repo", ["notes"])

    def boom(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("afinar.pack.tree.shutil.copytree", boom)
    with pytest.raises(PermissionError):
        sync_once(str(repo), targets=["cursor"])
    assert marker.is_file()
    assert marker.read_text(encoding="utf-8") == "old-install"


def test_sync_never_deletes_unmanaged(project_root: Path, tmp_path: Path) -> None:
    cursor_root = Path(os.environ["SKILLGATE_CURSOR_SKILLS"])
    cursor_root.mkdir(parents=True, exist_ok=True)
    # Unrelated folder must survive every sync.
    (cursor_root / "other" / "SKILL.md").parent.mkdir(parents=True, exist_ok=True)
    (cursor_root / "other" / "SKILL.md").write_text(
        "---\nname: other\ndescription: keep\n---\n\n# other\n"
    )

    repo_one = _init_repo(tmp_path / "repo-one", ["keep", "drop"])
    sync_once(str(repo_one), targets=["cursor"])
    assert (cursor_root / "keep" / "SKILL.md").is_file()
    assert (cursor_root / "drop" / "SKILL.md").is_file()

    repo_two = _init_repo(tmp_path / "repo-two", ["keep"])
    sync_once(str(repo_two), targets=["cursor"])
    # Managed-then-removed skill is deleted; unrelated folder survives.
    assert (cursor_root / "keep" / "SKILL.md").is_file()
    assert not (cursor_root / "drop").exists()
    assert (cursor_root / "other" / "SKILL.md").is_file()


def test_sync_rejects_nested_symlink(tmp_path: Path) -> None:
    from afinar.errors import SkillGateError
    from afinar.sync import _reject_symlinks

    skill = tmp_path / "evil"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "---\nname: evil\ndescription: sync skill with symlink\n---\n", encoding="utf-8"
    )
    target = tmp_path / "outside"
    target.mkdir()
    try:
        os.symlink(target, skill / "link")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported here")
    with pytest.raises(SkillGateError):
        _reject_symlinks(skill)


def test_sync_rejects_top_level_symlink(tmp_path: Path) -> None:
    from afinar.errors import SkillGateError
    from afinar.sync import _reject_symlinks

    target = tmp_path / "real"
    target.mkdir()
    (target / "SKILL.md").write_text(
        "---\nname: real\ndescription: real skill\n---\n", encoding="utf-8"
    )
    link = tmp_path / "evil"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported here")
    with pytest.raises(SkillGateError):
        _reject_symlinks(link)


def test_sync_install_launchd_plist(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from afinar import sync as sync_mod

    launch_dir = tmp_path / "LaunchAgents"
    monkeypatch.setattr(sync_mod, "launch_agents_dir", lambda: launch_dir)
    monkeypatch.setattr(sync_mod.sys, "platform", "darwin")
    dest = install_launchd_plist(
        "https://github.com/acme/skills.git", targets=["cursor"], interval=60
    )
    assert dest.is_file()
    plist = plistlib.loads(dest.read_bytes())
    assert plist["RunAtLoad"] is True
    assert "https://github.com/acme/skills.git" in plist["ProgramArguments"]
    assert os.stat(dest).st_mode & 0o777 == 0o600


def test_clone_uses_double_dash_and_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from afinar import sync as sync_mod

    captured: dict[str, object] = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["timeout"] = kwargs.get("timeout")

        class _Proc:
            returncode = 0
            stdout = ""
            stderr = ""

        return _Proc()

    monkeypatch.setattr(sync_mod.subprocess, "run", fake_run)
    sync_mod._clone("https://example.com/repo.git", tmp_path / "work")
    cmd = captured["cmd"]
    assert "--" in cmd
    assert cmd[cmd.index("--") + 1] == "https://example.com/repo.git"
    assert captured["timeout"] == 300


def test_clone_rejects_git_transport_syntax(tmp_path: Path) -> None:
    from afinar import sync as sync_mod
    from afinar.errors import SkillGateError

    with pytest.raises(SkillGateError, match="Invalid git repo URL"):
        sync_mod._validate_repo_url("git::https://evil.example/repo.git")


def test_clone_rejects_option_injection_url(tmp_path: Path) -> None:
    from afinar import sync as sync_mod
    from afinar.errors import SkillGateError

    with pytest.raises(SkillGateError, match="Invalid git repo URL"):
        sync_mod._clone("--upload-pack=echo pwned", tmp_path / "work")


def test_clone_error_redacts_credentials(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from afinar import sync as sync_mod
    from afinar.errors import SkillGateError

    def fake_run(cmd, **kwargs):
        class _Proc:
            returncode = 1
            stdout = ""
            stderr = "fatal: auth failed for https://user:secret@github.com/acme/repo.git"

        return _Proc()

    monkeypatch.setattr(sync_mod.subprocess, "run", fake_run)
    url = "https://user:secret@github.com/acme/repo.git"
    with pytest.raises(SkillGateError) as exc:
        sync_mod._clone(url, tmp_path / "work")
    message = f"{exc.value.message} {exc.value.hint or ''}"
    assert "secret" not in message
    assert "user:secret@" not in message
