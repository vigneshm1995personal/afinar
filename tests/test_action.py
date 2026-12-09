"""GitHub Action metadata and the keyless check runner."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / "action.yml"
README = ROOT / "README.md"
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
WORKFLOW = ROOT / ".github" / "workflows" / "skillgate-action.yml"
SCRIPT = ROOT / "scripts" / "skillgate_action.py"

_PROVIDER_NAMES = (
    "openai",
    "anthropic",
    "claude",
    "cursor",
    "codex",
    "cloudflare",
    "openrouter",
    "promptfoo",
    "gpt-",
    "jev",
    "typesafe",
)


def _load_action_module():
    spec = importlib.util.spec_from_file_location("skillgate_action", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _action() -> dict:
    return yaml.safe_load(ACTION.read_text(encoding="utf-8"))


def test_action_metadata_is_marketplace_ready() -> None:
    meta = _action()
    assert meta["name"] == "Afinar AI"
    description = meta["description"]
    lowered = description.lower()
    assert "exit 0" in lowered
    assert "exit 1" in lowered
    assert "exit 2" in lowered
    for name in _PROVIDER_NAMES:
        assert name not in lowered, name
    branding = meta["branding"]
    assert branding["icon"] == "shield"
    assert branding["color"] == "black"
    assert meta["runs"]["using"] == "composite"
    steps = meta["runs"]["steps"]
    setup = next(step for step in steps if step.get("uses", "").startswith("actions/setup-python@"))
    assert setup["with"]["python-version"] == "3.11"
    check = next(step for step in steps if step.get("id") == "check")
    assert check["run"] == 'python "$SKILLGATE_ACTION_SCRIPT"'
    assert "working-directory" not in check
    script_env = check["env"]["SKILLGATE_ACTION_SCRIPT"]
    assert script_env == "${{ github.action_path }}/scripts/skillgate_action.py"
    assert meta["outputs"]["exit-code"]["value"] == "${{ steps.check.outputs.exit-code }}"


def test_check_command_relative_path_uses_consumer_cwd(monkeypatch, tmp_path: Path) -> None:
    mod = _load_action_module()
    repo = tmp_path / "consumer-repo"
    (repo / "skills" / "pdf").mkdir(parents=True)
    (repo / "skills" / "pdf" / "SKILL.md").write_text(
        "---\nname: pdf\ndescription: x\n---\n# PDF\n",
        encoding="utf-8",
    )
    action_dir = tmp_path / "skillgate-action"
    action_dir.mkdir()
    monkeypatch.chdir(action_dir)
    monkeypatch.setenv("INPUT_PATH", "skills/pdf")
    cmd = mod.check_command()
    assert cmd[2] == "skills/pdf"
    executed: list[list[str]] = []

    def fake_run(command, **kwargs):
        executed.append(list(command))
        return (2, "No agent is available to run checks.")

    monkeypatch.chdir(repo)
    monkeypatch.setattr(mod, "run_command", fake_run)
    monkeypatch.setattr(mod, "install_release", lambda _v: None)
    monkeypatch.setenv("INPUT_VERSION", "0.7.9")
    monkeypatch.setenv("INPUT_ARGS", "--no-judge")
    mod.main()
    assert executed
    assert executed[0][2] == "skills/pdf"
    assert (repo / "skills" / "pdf").is_dir()


def test_action_inputs_match_the_check_command() -> None:
    inputs = _action()["inputs"]
    assert inputs["path"]["default"] == "skills"
    assert inputs["version"]["default"] == "latest"
    for name in ("judge", "model", "base-url", "account-id", "harness", "args"):
        assert name in inputs
        assert inputs[name]["required"] is False
    blob = "\n".join(item.get("description", "") for item in inputs.values()).lower()
    for name in _PROVIDER_NAMES:
        assert name not in blob, name
    assert "decision model" in inputs["judge"]["description"].lower()
    assert "another decision model" in inputs["judge"]["description"].lower()


def test_readme_has_a_copy_paste_workflow() -> None:
    text = README.read_text(encoding="utf-8")
    assert "uses: vigneshm1995personal/afinar@v1" in text
    assert "AFINAR_JEV_API_KEY: ${{ secrets.AFINAR_JEV_API_KEY }}" in text
    assert "SKILLGATE_JEV_API_KEY" not in text
    assert "name: afinar\n" in text
    assert "path: skills/pdf" in text
    assert "--no-judge" in text
    assert "exit 2" in text.lower() or "exit 2" in text


def test_self_test_workflow_expects_cannot_run_without_a_paid_key() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    job = workflow["jobs"]["action"]
    steps = job["steps"]
    gate = next(step for step in steps if step.get("uses") in {"./", "./."})
    assert gate["with"]["path"] == "skills/pdf"
    assert "--no-judge" in gate["with"]["args"]
    assert gate.get("continue-on-error") is True
    assert "secrets." not in text
    assert "OPENAI" not in text
    joined = "\n".join(step.get("run", "") for step in steps if "run" in step)
    assert "exit-code" in joined
    assert '"2"' in joined or "'2'" in joined
    assert "cannot-run" in joined
    assert "No agent is available to run checks." in joined


def test_release_workflow_does_not_publish_pypi_from_action_tags() -> None:
    text = RELEASE.read_text(encoding="utf-8")
    assert '- "v0.*.*"' in text
    assert '- "v*.*.*"' not in text
    assert "v1" in text
    for job in ("pypi-afinar", "pypi-shim", "ghcr"):
        assert f"{job}:" in text
    assert text.count("startsWith") >= 2
    assert "v0." in text


def test_latest_version_installs_that_exact_release(monkeypatch, tmp_path) -> None:
    mod = _load_action_module()
    installed: list[str] = []
    commands: list[list[str]] = []

    monkeypatch.setenv("INPUT_VERSION", "latest")
    monkeypatch.setenv("INPUT_PATH", "skills/pdf")
    monkeypatch.setenv("INPUT_ARGS", "--no-judge")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    monkeypatch.setattr(mod, "fetch_latest_version", lambda: "0.7.9")

    def install(version: str) -> None:
        installed.append(version)

    def run(cmd: list[str]) -> tuple[int, str]:
        commands.append(cmd)
        return 2, "No agent is available to run checks."

    monkeypatch.setattr(mod.shutil, "which", lambda name: f"/opt/bin/{name}")
    monkeypatch.setattr(mod, "install_release", install)
    monkeypatch.setattr(mod, "run_command", run)
    assert mod.main() == 2
    assert installed == ["0.7.9"]
    assert commands == [["afinar", "check", "skills/pdf", "--no-judge", "--summary", "github"]]
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "Cannot run" in summary
    assert "exit 2" in summary
    assert "No agent is available to run checks." in summary
    output = (tmp_path / "out.txt").read_text(encoding="utf-8")
    assert "exit-code=2" in output
    assert "result=cannot-run" in output


def test_explicit_version_is_passed_to_pip_install() -> None:
    mod = _load_action_module()
    assert mod.pip_install_args("0.7.9") == [
        "skillgate-ai[docs]==0.7.9",
    ]


def test_invalid_version_does_not_install(monkeypatch, tmp_path) -> None:
    mod = _load_action_module()
    monkeypatch.setenv("INPUT_VERSION", "0.7.9; rm -rf /")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    monkeypatch.setattr(
        mod,
        "install_release",
        lambda version: (_ for _ in ()).throw(AssertionError("install must not run")),
    )
    assert mod.main() == 2
    assert "Cannot run" in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_judge_failure_does_not_run_check_or_switch_models(monkeypatch, tmp_path) -> None:
    mod = _load_action_module()
    commands: list[list[str]] = []
    monkeypatch.setenv("INPUT_VERSION", "0.7.9")
    monkeypatch.setenv("INPUT_JUDGE", "chat")
    monkeypatch.setenv("INPUT_PATH", "skills/pdf")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    monkeypatch.setattr(mod, "install_release", lambda version: None)

    def run(cmd: list[str]) -> tuple[int, str]:
        commands.append(cmd)
        return 0, ""

    monkeypatch.setattr(mod, "run_command", run)
    assert mod.main() == 2
    assert commands == []
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "decision model" in summary.lower()
    assert "exit 2" in summary


def test_rejected_decision_model_does_not_fall_back(monkeypatch, tmp_path) -> None:
    mod = _load_action_module()
    commands: list[list[str]] = []
    monkeypatch.setenv("INPUT_VERSION", "0.7.9")
    monkeypatch.setenv("INPUT_JUDGE", "jev")
    monkeypatch.setenv("INPUT_MODEL", "typesafe/jev-1.14")
    monkeypatch.setenv("INPUT_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("INPUT_ACCOUNT_ID", "account1")
    monkeypatch.setenv("INPUT_HARNESS", "auto")
    monkeypatch.setenv("INPUT_PATH", "skills/pdf")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    monkeypatch.setattr(mod, "install_release", lambda version: None)

    def run(cmd: list[str]) -> tuple[int, str]:
        commands.append(cmd)
        if "check" in cmd:
            raise AssertionError("check must not run after a rejected decision model")
        return 2, "This decision model needs an API key."

    monkeypatch.setattr(mod.shutil, "which", lambda name: f"/opt/bin/{name}")
    monkeypatch.setattr(mod, "run_command", run)
    assert mod.main() == 2
    assert commands == [
        [
            "afinar",
            "judge",
            "provider",
            "set",
            "jev",
            "--model",
            "typesafe/jev-1.14",
            "--base-url",
            "https://openrouter.ai/api/v1",
            "--account-id",
            "account1",
        ]
    ]


def test_accepted_judge_then_check(monkeypatch, tmp_path) -> None:
    mod = _load_action_module()
    commands: list[list[str]] = []
    monkeypatch.setenv("INPUT_VERSION", "0.7.9")
    monkeypatch.setenv("INPUT_JUDGE", "jev")
    monkeypatch.setenv("INPUT_PATH", "skills/pdf")
    monkeypatch.setenv("INPUT_HARNESS", "auto")
    monkeypatch.setenv("INPUT_ARGS", "--expect-fail")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    monkeypatch.setattr(mod, "install_release", lambda version: None)

    def run(cmd: list[str]) -> tuple[int, str]:
        commands.append(cmd)
        if cmd[1] == "check":
            return 1, "Gate is red."
        return 0, "jev"

    monkeypatch.setattr(mod.shutil, "which", lambda name: f"/opt/bin/{name}")
    monkeypatch.setattr(mod, "run_command", run)
    assert mod.main() == 1
    assert commands[0][:5] == ["afinar", "judge", "provider", "set", "jev"]
    assert commands[1] == [
        "afinar",
        "check",
        "skills/pdf",
        "--harness",
        "auto",
        "--expect-fail",
        "--summary",
        "github",
    ]
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "Failed" in summary
    assert "exit 1" in summary
    output = (tmp_path / "out.txt").read_text(encoding="utf-8")
    assert "exit-code=1" in output
    assert "result=fail" in output


def test_pass_writes_a_green_summary(monkeypatch, tmp_path, capsys) -> None:
    mod = _load_action_module()
    monkeypatch.setenv("INPUT_VERSION", "0.7.9")
    monkeypatch.setenv("INPUT_PATH", "skills/pdf")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    monkeypatch.setattr(mod, "install_release", lambda version: None)
    monkeypatch.setattr(mod, "run_command", lambda cmd: (0, "Gate is green."))
    assert mod.main() == 0
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "Passed" in summary
    assert "exit 0" in summary
    assert "result=pass" in (tmp_path / "out.txt").read_text(encoding="utf-8")
    assert "Afinar AI passed (exit 0)." in capsys.readouterr().out


def test_secrets_are_masked_and_never_printed(monkeypatch, tmp_path, capsys) -> None:
    mod = _load_action_module()
    secret = "sk-test-secret-value"
    commands: list[list[str]] = []
    monkeypatch.setenv("SKILLGATE_OPENAI_API_KEY", secret)
    monkeypatch.setenv("SKILLGATE_JEV_API_KEY", secret)
    monkeypatch.setenv("INPUT_VERSION", "0.7.9")
    monkeypatch.setenv("INPUT_PATH", "skills/pdf")
    monkeypatch.setenv("INPUT_JUDGE", "jev")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    monkeypatch.setattr(mod, "install_release", lambda version: None)

    def run(cmd: list[str]) -> tuple[int, str]:
        commands.append(cmd)
        if "check" in cmd:
            return 2, f"No agent is available to run checks. key={secret}"
        return 0, "ok"

    monkeypatch.setattr(mod, "run_command", run)
    assert mod.main() == 2
    visible = [
        line for line in capsys.readouterr().out.splitlines() if not line.startswith("::add-mask::")
    ]
    assert secret not in "\n".join(visible)
    assert "::add-mask::" not in (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert secret not in (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert secret not in (tmp_path / "out.txt").read_text(encoding="utf-8")
    flat = " ".join(" ".join(cmd) for cmd in commands)
    assert secret not in flat


def test_user_summary_flag_is_not_duplicated(monkeypatch) -> None:
    mod = _load_action_module()
    monkeypatch.setattr(mod.shutil, "which", lambda name: f"/opt/bin/{name}")
    monkeypatch.setenv("INPUT_PATH", "skills/pdf")
    monkeypatch.setenv("INPUT_ARGS", "--summary json --no-judge")
    assert mod.check_command() == [
        "afinar",
        "check",
        "skills/pdf",
        "--summary",
        "json",
        "--no-judge",
    ]


def test_default_path_is_skills(monkeypatch) -> None:
    mod = _load_action_module()
    monkeypatch.delenv("INPUT_PATH", raising=False)
    assert mod.check_command()[2] == "skills"


def test_pip_failure_exits_2(monkeypatch, tmp_path) -> None:
    mod = _load_action_module()
    monkeypatch.setenv("INPUT_VERSION", "0.7.9")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))

    def install(version: str) -> None:
        raise mod.ActionError("Could not install skillgate-ai==0.7.9.")

    monkeypatch.setattr(mod, "install_release", install)
    monkeypatch.setattr(
        mod,
        "run_command",
        lambda cmd: (_ for _ in ()).throw(AssertionError("check must not run")),
    )
    assert mod.main() == 2
    assert "exit-code=2" in (tmp_path / "out.txt").read_text(encoding="utf-8")


def test_missing_skillgate_binary_is_exit_2() -> None:
    mod = _load_action_module()
    code, detail = mod.run_command(["skillgate-not-installed", "check", "skills"])
    assert code == 2
    assert "Could not run skillgate-not-installed." in detail


def test_install_release_invokes_pip(monkeypatch) -> None:
    mod = _load_action_module()
    seen: list[list[str]] = []

    def fake_run(cmd, check=False):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    mod.install_release("0.7.9")
    assert seen[0][1:3] == ["-m", "pip"]
    assert seen[0][3] == "install"
    assert seen[0][4] == "skillgate-ai[docs]==0.7.9"


def test_cli_binary_prefers_afinar(monkeypatch) -> None:
    mod = _load_action_module()
    monkeypatch.setattr(mod.shutil, "which", lambda name: f"/opt/bin/{name}")
    assert mod.cli_binary() == "afinar"


def test_cli_binary_falls_back_to_skillgate_for_old_releases(monkeypatch) -> None:
    mod = _load_action_module()

    def which(name: str) -> str | None:
        if name == "afinar":
            return None
        return f"/opt/bin/{name}"

    monkeypatch.setattr(mod.shutil, "which", which)
    assert mod.cli_binary() == "skillgate"
    assert mod.check_command()[0] == "skillgate"


def test_afinar_prefixed_secrets_are_masked(monkeypatch, tmp_path, capsys) -> None:
    mod = _load_action_module()
    secret = "sk-test-secret-value"
    commands: list[list[str]] = []
    monkeypatch.setenv("AFINAR_OPENAI_API_KEY", secret)
    monkeypatch.setenv("AFINAR_JEV_API_KEY", secret)
    monkeypatch.setenv("INPUT_VERSION", "0.7.9")
    monkeypatch.setenv("INPUT_PATH", "skills/pdf")
    monkeypatch.setenv("INPUT_JUDGE", "jev")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    monkeypatch.setattr(mod, "install_release", lambda version: None)

    def run(cmd: list[str]) -> tuple[int, str]:
        commands.append(cmd)
        if "check" in cmd:
            return 2, f"No agent is available to run checks. key={secret}"
        return 0, "ok"

    monkeypatch.setattr(mod, "run_command", run)
    assert mod.main() == 2
    visible = [
        line for line in capsys.readouterr().out.splitlines() if not line.startswith("::add-mask::")
    ]
    assert secret not in "\n".join(visible)
    assert "::add-mask::" not in (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert secret not in (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert secret not in (tmp_path / "out.txt").read_text(encoding="utf-8")
    flat = " ".join(" ".join(cmd) for cmd in commands)
    assert secret not in flat


def test_afinar_jev_key_is_masked_before_any_output(monkeypatch, capfd) -> None:
    mod = _load_action_module()
    secret = "sk-test-afinar-jev-value"
    monkeypatch.setenv("AFINAR_JEV_API_KEY", secret)
    mod.mask_skillgate_secrets()
    out = capfd.readouterr().out
    assert f"::add-mask::{secret}" in out.splitlines()
    assert mod.redact(f"key={secret}") == "key=***"


@pytest.mark.parametrize(
    ("version", "dist"),
    [
        ("0.7.9", "skillgate-ai"),
        ("0.7.21", "skillgate-ai"),
        ("0.7.*", "skillgate-ai"),
        ("0", "skillgate-ai"),
        ("0.8.0", "afinar"),
        ("0.8.0rc1", "afinar"),
        ("0.10.0", "afinar"),
        ("1.0.0", "afinar"),
        ("dev", "afinar"),
    ],
)
def test_dist_for_version_switches_at_0_8(version: str, dist: str) -> None:
    mod = _load_action_module()
    assert mod.dist_for_version(version) == dist


def test_pip_install_args_uses_afinar_from_0_8() -> None:
    mod = _load_action_module()
    assert mod.pip_install_args("0.8.0") == ["afinar[docs]==0.8.0"]


def test_install_release_afinar_from_0_8(monkeypatch, capsys) -> None:
    mod = _load_action_module()
    seen: list[list[str]] = []

    def fake_run(cmd, check=False):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    mod.install_release("0.8.0")
    assert seen[0][4] == "afinar[docs]==0.8.0"
    assert "Installing afinar==0.8.0" in capsys.readouterr().out


def test_latest_reads_afinar_index_first(monkeypatch) -> None:
    import io

    mod = _load_action_module()
    urls: list[str] = []

    def urlopen(url, timeout=30):
        urls.append(url)
        return io.BytesIO(b'{"info": {"version": "0.8.0"}}')

    monkeypatch.setattr(mod.urllib.request, "urlopen", urlopen)
    assert mod.fetch_latest_version() == "0.8.0"
    assert urls == [mod.AFINAR_PYPI_JSON]


def test_latest_falls_back_to_skillgate_ai_before_first_afinar_release(monkeypatch) -> None:
    import io
    import urllib.error

    mod = _load_action_module()
    urls: list[str] = []

    def urlopen(url, timeout=30):
        urls.append(url)
        if url == mod.AFINAR_PYPI_JSON:
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        return io.BytesIO(b'{"info": {"version": "0.7.21"}}')

    monkeypatch.setattr(mod.urllib.request, "urlopen", urlopen)
    assert mod.fetch_latest_version() == "0.7.21"
    assert mod.pip_install_args("0.7.21") == ["skillgate-ai[docs]==0.7.21"]


def test_latest_unreadable_exits_2(monkeypatch, tmp_path) -> None:
    mod = _load_action_module()
    monkeypatch.setenv("INPUT_VERSION", "latest")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))

    def urlopen(url, timeout=30):
        raise OSError

    monkeypatch.setattr(mod.urllib.request, "urlopen", urlopen)
    assert mod.main() == 2
    assert "Cannot run" in (tmp_path / "summary.md").read_text(encoding="utf-8")
