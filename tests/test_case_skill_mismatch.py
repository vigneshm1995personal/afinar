from __future__ import annotations

import shutil
from pathlib import Path

from conftest import plain_text
from typer.testing import CliRunner

from afinar.case_pack import load_case_pack
from afinar.errors import SuiteError

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[1]


def test_cases_yaml_skill_mismatch_is_plain(tmp_path: Path) -> None:
    pack = tmp_path / "pdf"
    shutil.copytree(ROOT / "skills" / "pdf", pack)
    path = pack / "evals" / "cases.yaml"
    text = path.read_text(encoding="utf-8").replace("skill: pdf", "skill: other", 1)
    path.write_text(text, encoding="utf-8")
    try:
        load_case_pack(pack)
    except SuiteError as exc:
        message = exc.render()
        assert "This check file is for `other`" in message
        assert "folder is `pdf`" in message
        assert "Traceback" not in message
        assert "pydantic" not in message.lower()
    else:
        raise AssertionError("expected SuiteError")


def test_cases_yaml_allows_docker_pack_mount(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    shutil.copytree(ROOT / "skills" / "pdf", pack)
    loaded = load_case_pack(pack)
    assert loaded is not None
    assert loaded.skill == "pdf"


def test_check_runs_when_skill_md_name_differs_from_folder(tmp_path: Path, monkeypatch) -> None:
    from conftest import enable_cursor_agent

    from afinar.errors import AfinarError
    from afinar.gate import run_check

    folder = "addyosmani-agent-skills-documentation-and-adrs"
    pack = tmp_path / "skills" / folder
    pack.mkdir(parents=True)
    (pack / "evals").mkdir()
    (pack / "SKILL.md").write_text(
        "---\nname: documentation-and-adrs\ndescription: Documentation and ADRs skill.\n---\n",
        encoding="utf-8",
    )
    import yaml

    (pack / "evals" / "cases.yaml").write_text(
        yaml.dump(
            {
                "schema": 1,
                "skill": folder,
                "cases": [
                    {
                        "id": "one",
                        "status": "pinned",
                        "prompt": "p",
                        "should_trigger": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    enable_cursor_agent(monkeypatch, tmp_path)
    captured: dict = {}

    def fake_run_eval(_suite, **kwargs):  # type: ignore[no-untyped-def]
        captured["spec"] = kwargs["spec"]
        raise AfinarError("stub reached", exit_code=2)

    monkeypatch.setattr("afinar.gate.run_eval", fake_run_eval)
    result = run_check(
        pack,
        harness="cursor-agent",
        no_judge=True,
        comparison_only=True,
        source="cli",
    )
    assert result.error is not None
    assert result.error["message"] == "stub reached"
    assert captured["spec"].tasks[0].expect_skill == folder
    assert "must match the folder name" not in str(result.error)


def test_cases_yaml_skill_mismatch_cli_prints_once(tmp_path: Path, monkeypatch) -> None:
    from afinar.cli import app

    pack = tmp_path / "pdf"
    shutil.copytree(ROOT / "skills" / "pdf", pack)
    path = pack / "evals" / "cases.yaml"
    path.write_text(
        path.read_text(encoding="utf-8").replace("skill: pdf", "skill: other", 1),
        encoding="utf-8",
    )
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    result = runner.invoke(app, ["check", str(pack)])
    combined = plain_text(result.stdout + result.stderr)
    assert result.exit_code != 0
    assert combined.count("This check file is for `other`") == 1
    assert "Traceback" not in combined
