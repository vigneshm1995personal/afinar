from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from conftest import plain_text
from typer.testing import CliRunner

from afinar.cli import _emit_json, app
from afinar.demo_files import ensure_demo_pdfs
from afinar.deploy import latest_check_passed
from afinar.keys import set_vault_key

runner = CliRunner()


def _prepare(project_root: Path) -> None:
    for name in ("pdf", "pdf-sabotaged"):
        pack = project_root / "skills" / name
        ensure_demo_pdfs(pack / "evals" / "fixtures")


def test_check_without_key_exits_2(project_root: Path) -> None:
    _prepare(project_root)
    result = runner.invoke(app, ["check", str(project_root / "skills" / "pdf")])
    out = plain_text(result.stdout + result.stderr)
    assert result.exit_code == 2, out
    assert "Checked agent CLIs" in out
    assert "SKILLGATE_OPENAI_API_KEY" not in out
    assert "--key-env" not in out
    assert "built-in checker" not in out.lower()
    assert "not a live model" not in out.lower()


def test_check_live_without_key_errors(project_root: Path) -> None:
    _prepare(project_root)
    result = runner.invoke(app, ["check", str(project_root / "skills" / "pdf")])
    assert result.exit_code == 2
    assert "No agent is available" in result.stdout
    assert "built-in checker" not in result.stdout.lower()
    assert "BYOLLM" not in result.stdout
    assert "BYO LLM" not in result.stdout


def _wipe_history(pack: Path) -> None:
    hist = pack / "evals" / "history"
    if hist.is_dir():
        for path in hist.glob("*.jsonl"):
            path.unlink()


def test_live_missing_key_is_not_recorded_as_failed_check(
    project_root: Path, tmp_path: Path
) -> None:
    pack = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", pack)
    ensure_demo_pdfs(pack / "evals" / "fixtures")
    _wipe_history(pack)
    hist = pack / "evals" / "history"
    assert latest_check_passed(pack) is None
    result = runner.invoke(app, ["check", str(pack), "--allow-root", str(tmp_path)])
    assert result.exit_code == 2
    assert "No agent is available" in result.stdout
    assert latest_check_passed(pack) is None
    rows = list(hist.glob("*.jsonl")) if hist.exists() else []
    if rows:
        from afinar.history import load_history

        for row in load_history(pack, limit=0):
            assert row.get("gate_moved") is False
            assert row.get("gate") is None


def test_unknown_harness_is_not_recorded_and_does_not_block_deploy(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conftest import enable_cursor_agent

    from afinar.history import append_eval

    enable_cursor_agent(monkeypatch, tmp_path)
    monkeypatch.setenv("AFINAR_CURSOR_SKILLS", str(tmp_path / "cursor-skills"))
    pack = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", pack)
    ensure_demo_pdfs(pack / "evals" / "fixtures")
    _wipe_history(pack)
    append_eval(pack, run_id="green", passed=True)
    assert latest_check_passed(pack) is True
    result = runner.invoke(app, ["check", str(pack), "--harness", "demo"])
    assert result.exit_code != 0
    assert "removed" in plain_text(result.stdout + result.stderr).lower()
    assert latest_check_passed(pack) is True
    hist = pack / "evals" / "history"
    rows = []
    if hist.is_dir():
        for path in hist.glob("*.jsonl"):
            rows.extend(path.read_text(encoding="utf-8").splitlines())
    assert any("green" in line for line in rows)
    assert not any('"run_id":' in line and "green" not in line for line in rows if line.strip())
    deploy = runner.invoke(app, ["deploy", str(pack)])
    assert deploy.exit_code == 0, deploy.stdout
    assert (tmp_path / "cursor-skills" / "pdf" / "SKILL.md").is_file()


def test_invalid_config_is_not_recorded_and_does_not_block_gate(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from afinar.history import append_eval

    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    set_vault_key(tmp_path, "OPENAI_API_KEY", "sk-test-not-a-real-key")
    pack = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", pack)
    ensure_demo_pdfs(pack / "evals" / "fixtures")
    _wipe_history(pack)
    append_eval(pack, run_id="green", passed=True)
    result = runner.invoke(app, ["check", str(pack), "--timeout", "99999"])
    assert result.exit_code == 2, result.stdout
    assert latest_check_passed(pack) is True
    hist = pack / "evals" / "history"
    blob = ""
    if hist.is_dir():
        blob = "\n".join(path.read_text(encoding="utf-8") for path in hist.glob("*.jsonl"))
    assert "green" in blob
    assert blob.count('"run_id"') == 1


def test_check_with_key_runs_live(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.setenv("SKILLGATE_OPENAI_API_KEY", "sk-test-not-a-real-key")
    dest = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", dest)
    ensure_demo_pdfs(dest / "evals" / "fixtures")

    class LiveStub:
        name = "llm"

        def run(self, *args, **kwargs):
            from afinar.errors import HarnessError

            raise HarnessError("live stub")

    monkeypatch.setattr("afinar.gate.live_harness_or_error", lambda *a, **k: LiveStub())
    result = runner.invoke(app, ["check", str(dest)])
    assert result.exit_code == 1, result.stdout
    assert "live stub" in result.stdout
    assert "built-in checker" not in result.stdout.lower()
    assert "GREEN" not in result.stdout


def test_check_with_key_env_flag(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-via-flag")
    dest = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", dest)
    ensure_demo_pdfs(dest / "evals" / "fixtures")

    class LiveStub:
        name = "llm"

        def run(self, *args, **kwargs):
            from afinar.errors import HarnessError

            raise HarnessError("live stub")

    monkeypatch.setattr("afinar.gate.live_harness_or_error", lambda *a, **k: LiveStub())
    result = runner.invoke(app, ["check", str(dest), "--key-env", "OPENAI_API_KEY"])
    assert result.exit_code == 1, result.stdout
    assert "live stub" in result.stdout


def test_emit_json_does_not_wrap_long_strings(capsys: pytest.CaptureFixture[str]) -> None:
    payload = {"note": "n" * 200, "ok": True}
    _emit_json(payload)
    raw = capsys.readouterr().out
    assert json.loads(raw) == payload
    assert "n" * 200 in raw


def test_check_json_error_is_json(project_root: Path) -> None:
    result = runner.invoke(app, ["check", str(project_root / "skills" / "pdf"), "--json"])
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert "No agent is available" in str(payload.get("error") or "")
    assert payload.get("exit_code") == 2


def test_run_prints_prefer_check_hint(project_root: Path) -> None:
    _prepare(project_root)
    result = runner.invoke(app, ["run", str(project_root / "skills" / "pdf")])
    combined = result.stdout + result.stderr
    assert "Prefer `afinar check`" in combined
    assert result.exit_code == 2, combined


def test_no_serve_command() -> None:
    result = runner.invoke(app, ["serve"])
    assert result.exit_code != 0
    assert (
        "No such command" in (result.stdout + result.stderr)
        or "Got unexpected extra argument" in (result.stdout + result.stderr)
        or "No such command 'serve'" in (result.stdout + result.stderr)
    )


def test_reasoning_effort_silly_is_rejected(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    set_vault_key(tmp_path, "OPENAI_API_KEY", "sk-test")
    dest = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", dest)
    result = runner.invoke(
        app,
        ["check", str(dest), "--reasoning-effort", "silly"],
    )
    assert result.exit_code == 2, result.stdout
    combined = result.stdout + result.stderr
    assert "low, medium, high, or ultra" in combined
    assert "Traceback" not in combined


def test_check_relative_pack_from_subfolder(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "proj"
    work = proj / "work"
    work.mkdir(parents=True)
    shutil.copytree(project_root / "skills" / "pdf", work / "pdf")
    skills = proj / "skills"
    skills.mkdir()
    shutil.copytree(project_root / "skills" / "pdf", skills / "pdf")
    monkeypatch.chdir(work)
    monkeypatch.setenv("AFINAR_ROOT", str(proj))
    result = runner.invoke(app, ["check", "./pdf"])
    assert result.exit_code == 2, result.stdout
    assert "No agent is available" in result.stdout


def test_ui_help() -> None:
    result = runner.invoke(app, ["ui", "--help"], color=False)
    assert result.exit_code == 0, result.stdout
    combined = plain_text(result.stdout + result.stderr)
    assert "127.0.0.1" in combined
    assert "no account" in combined.lower()
    assert "8765" in combined


def _collapse_ws(text: str) -> str:
    return "".join(text.split())


def _cursor_read_jsonl(path: str) -> str:
    return json.dumps(
        {
            "type": "tool_call",
            "subtype": "started",
            "tool_call": {"readToolCall": {"args": {"path": path}}},
        }
    )


def _escape_check_setup(
    project_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    in_workspace: bool,
) -> tuple[Path, str | None]:
    from afinar.harness import HarnessResult
    from afinar.scorers import TriggerEvidence

    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    dest = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", dest)
    ensure_demo_pdfs(dest / "evals" / "fixtures")
    other_pack = tmp_path / "other-pack"
    other_pack.mkdir(parents=True)
    (other_pack / "evals").mkdir(parents=True)
    outside = other_pack / "evals" / "cases.yaml"
    outside.write_text("cases:\n", encoding="utf-8")
    outside_real = os.path.realpath(str(outside))

    class CursorStub:
        name = "cursor-agent"

        def run(self, sandbox, *_args, **_kwargs):
            if in_workspace:
                ws = sandbox.workspace
                inside = ws / ".skillgate" / "skills" / "pdf" / "SKILL.md"
                stdout = _cursor_read_jsonl(str(inside))
            else:
                stdout = _cursor_read_jsonl(outside_real)
            return HarnessResult(
                trigger=TriggerEvidence(selected_skill="pdf"),
                stdout=stdout,
                returncode=0,
            )

    monkeypatch.setattr("afinar.gate.live_harness_or_error", lambda *_a, **_k: CursorStub())
    return dest, None if in_workspace else outside_real


def test_check_out_of_workspace_read_exits_2_and_lists_paths(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest, outside_real = _escape_check_setup(
        project_root, tmp_path, monkeypatch, in_workspace=False
    )
    result = runner.invoke(app, ["check", str(dest), "--no-judge"])
    out = plain_text(result.stdout + result.stderr)
    assert result.exit_code == 2, out
    assert "outside its workspace" in out
    out_flat = _collapse_ws(out)
    assert _collapse_ws(outside_real) in out_flat or "other-pack/evals/cases.yaml" in out_flat
    assert "GREEN" not in out


def test_check_json_out_of_workspace_includes_escaped_paths(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest, outside_real = _escape_check_setup(
        project_root, tmp_path, monkeypatch, in_workspace=False
    )
    result = runner.invoke(app, ["check", str(dest), "--no-judge", "--json"])
    payload = json.loads(result.stdout)
    assert payload["exit_code"] == 2
    assert payload["escaped_paths"] == [outside_real]
    assert payload["escaped_path_count"] == 1
    assert "cannot run" in payload["error"].lower()


def test_check_expect_fail_does_not_mask_workspace_escape(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest, _ = _escape_check_setup(project_root, tmp_path, monkeypatch, in_workspace=False)
    result = runner.invoke(app, ["check", str(dest), "--no-judge", "--expect-fail"])
    assert result.exit_code == 2


def test_check_in_workspace_reads_score_normally(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest, _ = _escape_check_setup(project_root, tmp_path, monkeypatch, in_workspace=True)
    result = runner.invoke(
        app,
        ["check", str(dest), "--no-judge", "--case", "extract-hello"],
    )
    out = plain_text(result.stdout + result.stderr)
    assert result.exit_code in (0, 1), out
    assert "outside its workspace" not in out


def test_check_all_draft_pack_exits_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "SKILL.md").write_text("---\nname: pack\ndescription: d\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\nskill: pack\ncases:\n"
        "  - id: one\n    prompt: hi\n    status: draft\n"
        "  - id: two\n    prompt: bye\n    status: draft\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    result = runner.invoke(app, ["check", str(pack)])
    out = result.stdout + result.stderr
    assert result.exit_code == 2, out
    assert "status: draft" in out
    assert "status: pinned" in out
    assert "Traceback" not in out
    json_result = runner.invoke(app, ["check", str(pack), "--json"])
    assert json_result.exit_code == 2
    assert "error" in json_result.stdout


def test_check_without_agent_prints_no_agent_message_once(project_root: Path) -> None:
    _prepare(project_root)
    result = runner.invoke(app, ["check", str(project_root / "skills" / "pdf")])
    out = plain_text(result.stdout + result.stderr)
    assert result.exit_code == 2, out
    assert out.count("No agent is available to run checks.") == 1, out
    assert "Checked agent CLIs" in out
