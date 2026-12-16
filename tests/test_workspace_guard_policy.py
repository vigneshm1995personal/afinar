from __future__ import annotations

import os
from pathlib import Path

from afinar.compat_paths import LEGACY_PROJECT_DIRNAME, NEW_PROJECT_DIRNAME
from afinar.workspace_guard_policy import (
    BUCKET_RANK,
    access_log,
    display_path,
    is_cloud_config_path,
    is_private_user_path,
    private_user_roots,
)


def test_private_user_roots_cover_required_entries(tmp_path: Path) -> None:
    home = str(tmp_path)
    roots = {os.path.realpath(r) for r in private_user_roots(home)}
    assert os.path.realpath(os.path.join(home, ".ssh")) in roots
    assert os.path.realpath(os.path.join(home, ".gnupg")) in roots
    assert os.path.realpath(os.path.join(home, "Library", "Keychains")) in roots
    assert os.path.realpath(os.path.join(home, ".config", "gcloud")) in roots
    assert os.path.realpath(os.path.join(home, ".docker")) in roots
    assert os.path.realpath(os.path.join(home, ".kube")) in roots
    assert os.path.realpath(os.path.join(home, ".netrc")) in roots
    assert os.path.realpath(os.path.join(home, ".git-credentials")) in roots
    assert os.path.realpath(os.path.join(home, NEW_PROJECT_DIRNAME, "keys")) in roots
    assert os.path.realpath(os.path.join(home, LEGACY_PROJECT_DIRNAME, "keys")) in roots
    assert os.path.realpath("/Library/Keychains") in roots


def test_is_private_user_path_matches_and_respects_boundaries(tmp_path: Path) -> None:
    home = str(tmp_path)
    id_rsa = tmp_path / ".ssh" / "id_rsa"
    id_rsa.parent.mkdir(parents=True)
    id_rsa.write_text("k", encoding="utf-8")
    assert is_private_user_path(os.path.realpath(str(id_rsa)), home=home) is True
    not_ssh = tmp_path / ".sshx" / "a"
    not_ssh.parent.mkdir(parents=True)
    assert is_private_user_path(os.path.realpath(str(not_ssh)), home=home) is False
    notes = tmp_path / "notes.txt"
    notes.write_text("n", encoding="utf-8")
    assert is_private_user_path(os.path.realpath(str(notes)), home=home) is False


def test_env_files_private_but_templates_not(tmp_path: Path) -> None:
    home = str(tmp_path)
    assert is_private_user_path("/x/.env", home=home) is True
    assert is_private_user_path("/x/.env.local", home=home) is True
    assert is_private_user_path("/x/.env.example", home=home) is False
    assert is_private_user_path("/x/.env.sample", home=home) is False
    assert is_private_user_path("/x/.env.template", home=home) is False
    assert is_private_user_path("/x/.env.dist", home=home) is False
    assert is_private_user_path("/x/env", home=home) is False


def test_is_cloud_config_path_aws_azure_only(tmp_path: Path) -> None:
    home = str(tmp_path)
    aws_cred = tmp_path / ".aws" / "credentials"
    aws_cred.parent.mkdir(parents=True)
    azure = tmp_path / ".azure"
    azure.mkdir()
    assert is_cloud_config_path(os.path.realpath(str(aws_cred)), home=home) is True
    assert is_cloud_config_path(os.path.realpath(str(azure)), home=home) is True
    awsx = tmp_path / ".awsx" / "a"
    awsx.parent.mkdir()
    assert is_cloud_config_path(os.path.realpath(str(awsx)), home=home) is False
    gcloud = tmp_path / ".config" / "gcloud"
    gcloud.mkdir(parents=True)
    assert is_cloud_config_path(os.path.realpath(str(gcloud)), home=home) is False


def test_display_path_uses_tilde_under_home(tmp_path: Path) -> None:
    home = str(tmp_path)
    assert display_path(home, home=home) == "~"
    azure_c = tmp_path / ".azure" / "c"
    azure_c.parent.mkdir()
    azure_c.write_text("x", encoding="utf-8")
    assert display_path(str(azure_c), home=home) == "~/.azure/c"
    assert display_path("/opt/x", home=home) == "/opt/x"


def test_access_log_none_when_empty() -> None:
    assert access_log([], [], home="/h") is None


def test_bucket_rank_order() -> None:
    assert BUCKET_RANK["void"] > BUCKET_RANK["warned"]
    assert BUCKET_RANK["warned"] > BUCKET_RANK["logged"]
    assert BUCKET_RANK["logged"] > BUCKET_RANK["ignore"]
