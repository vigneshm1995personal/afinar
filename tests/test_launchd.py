from __future__ import annotations

import os
import plistlib
from pathlib import Path

import pytest

from afinar.helper import install_launchd_plist as helper_install_launchd_plist
from afinar.launchd import (
    LEGACY_LABELS,
    migrate_legacy_agent,
    run_launchctl,
    write_launch_agent,
)
from afinar.sync import install_launchd_plist as sync_install_launchd_plist

LABEL = "com.example.skillgate.test"


@pytest.fixture
def launch_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr("afinar.launchd.shutil.which", lambda _: "/opt/bin/afinar")
    return tmp_path


def test_write_launch_agent_omits_keep_alive_by_default(launch_home: Path) -> None:
    launch_dir = launch_home / "LaunchAgents"
    dest = write_launch_agent(
        launch_dir, label=LABEL, program_arguments=["/opt/bin/afinar", "helper"]
    )
    plist = plistlib.loads(dest.read_bytes())
    assert "KeepAlive" not in plist
    assert (dest.stat().st_mode & 0o777) == 0o600
    assert (launch_dir.stat().st_mode & 0o777) == 0o755


def test_write_launch_agent_writes_keep_alive_false(launch_home: Path) -> None:
    launch_dir = launch_home / "LaunchAgents"
    dest = write_launch_agent(
        launch_dir,
        label=LABEL,
        program_arguments=["/opt/bin/afinar", "helper"],
        keep_alive=False,
    )
    assert plistlib.loads(dest.read_bytes())["KeepAlive"] is False


def test_helper_plist_uses_afinar_label_and_binary(
    launch_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("afinar.helper.sys.platform", "darwin")
    plist = plistlib.loads(helper_install_launchd_plist().read_bytes())
    assert plist["Label"] == "com.afinar.helper"
    assert plist["ProgramArguments"] == ["/opt/bin/afinar", "helper"]


def test_sync_plist_uses_afinar_label_and_binary(
    launch_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("afinar.sync.sys.platform", "darwin")
    plist = plistlib.loads(
        sync_install_launchd_plist(
            "https://github.com/acme/skills.git", targets=["cursor"], interval=60
        ).read_bytes()
    )
    assert plist["Label"] == "com.afinar.sync"
    assert plist["ProgramArguments"][0] == "/opt/bin/afinar"


def _legacy_plist(launch_home: Path, label: str) -> Path:
    path = launch_home / "Library" / "LaunchAgents" / f"{label}.plist"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps({"Label": label}))
    return path


class _FakeLaunchctl:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> int:
        self.calls.append(argv)
        return 0


def test_helper_install_migrates_legacy_agent(
    launch_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("afinar.helper.sys.platform", "darwin")
    _legacy_plist(launch_home, "com.skillgate-ai.helper")
    fake = _FakeLaunchctl()
    dest = helper_install_launchd_plist(runner=fake)
    assert not (
        launch_home / "Library" / "LaunchAgents" / "com.skillgate-ai.helper.plist"
    ).is_file()
    assert dest.name == "com.afinar.helper.plist"
    assert fake.calls == [["bootout", f"gui/{os.getuid()}/com.skillgate-ai.helper"]]
    assert capsys.readouterr().err == (
        "Removed the old LaunchAgent com.skillgate-ai.helper; "
        "com.afinar.helper replaces it and starts at next login.\n"
    )


def test_sync_install_migrates_legacy_agent(
    launch_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("afinar.sync.sys.platform", "darwin")
    _legacy_plist(launch_home, "com.skillgate-ai.sync")
    fake = _FakeLaunchctl()
    dest = sync_install_launchd_plist(
        "https://github.com/acme/skills.git",
        targets=["cursor"],
        runner=fake,
    )
    assert not (launch_home / "Library" / "LaunchAgents" / "com.skillgate-ai.sync.plist").is_file()
    assert dest.name == "com.afinar.sync.plist"
    assert fake.calls == [["bootout", f"gui/{os.getuid()}/com.skillgate-ai.sync"]]
    assert capsys.readouterr().err == (
        "Removed the old LaunchAgent com.skillgate-ai.sync; "
        "com.afinar.sync replaces it and starts at next login.\n"
    )


def test_install_migration_is_idempotent(
    launch_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("afinar.helper.sys.platform", "darwin")
    _legacy_plist(launch_home, "com.skillgate-ai.helper")
    fake = _FakeLaunchctl()
    helper_install_launchd_plist(runner=fake)
    capsys.readouterr()
    helper_install_launchd_plist(runner=fake)
    err = capsys.readouterr().err
    assert len(fake.calls) == 1
    assert err == ""
    assert (launch_home / "Library" / "LaunchAgents" / "com.afinar.helper.plist").is_file()


def test_migration_ignores_unrelated_labels(
    launch_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("afinar.helper.sys.platform", "darwin")
    _legacy_plist(launch_home, "com.example.skillgate.test")
    _legacy_plist(launch_home, "com.skillgate-ai.other")
    fake = _FakeLaunchctl()
    helper_install_launchd_plist(runner=fake)
    assert (launch_home / "Library" / "LaunchAgents" / "com.example.skillgate.test.plist").is_file()
    assert (launch_home / "Library" / "LaunchAgents" / "com.skillgate-ai.other.plist").is_file()
    assert fake.calls == []


def test_migrate_legacy_agent_skips_off_macos(
    launch_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch_dir = launch_home / "Library" / "LaunchAgents"
    old = _legacy_plist(launch_home, "com.skillgate-ai.helper")
    fake = _FakeLaunchctl()
    monkeypatch.setattr("afinar.launchd.sys.platform", "linux")
    assert migrate_legacy_agent(launch_dir, "com.afinar.helper", runner=fake) is None
    assert old.is_file()
    assert fake.calls == []


def test_migrate_unknown_label_is_noop(launch_home: Path) -> None:
    launch_dir = launch_home / "Library" / "LaunchAgents"
    fake = _FakeLaunchctl()
    assert migrate_legacy_agent(launch_dir, "com.example.other", runner=fake) is None


def test_run_launchctl_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("afinar.launchd.shutil.which", lambda _: None)

    def _boom(*_a: object, **_k: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr("afinar.launchd.subprocess.run", _boom)
    assert run_launchctl(["list"]) == 127


def test_legacy_labels_are_exactly_the_two_0_7_labels() -> None:
    assert LEGACY_LABELS == {
        "com.afinar.helper": "com.skillgate-ai.helper",
        "com.afinar.sync": "com.skillgate-ai.sync",
    }
