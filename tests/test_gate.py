from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from afinar.config import get_llm_config
from afinar.demo_files import ensure_demo_pdfs
from afinar.errors import HarnessError, error_payload
from afinar.gate import CheckResult, CheckResultPayload, result_payload, run_check
from afinar.harness import CursorAgentHarness, live_harness_or_error
from afinar.keys import set_vault_key
from afinar.paths import resolve_user_path


def test_exit_with_error_json_includes_auth_diagnostics(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import typer

    from afinar.cli.gate_output import _exit_with_error

    diag = {"kind": "auth_failure", "exit_code": 2}
    exc = HarnessError(
        "The agent is not signed in.",
        hint="Run `skillgate login`.",
        exit_code=2,
        diagnostics=diag,
    )
    with pytest.raises(typer.Exit) as caught:
        _exit_with_error(exc, machine=True)
    assert caught.value.exit_code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["auth_diagnostics"]["kind"] == "auth_failure"


def test_error_payload_includes_auth_diagnostics() -> None:
    exc = HarnessError(
        "The agent is not signed in.",
        hint="Run `skillgate login`.",
        exit_code=2,
        diagnostics={"kind": "auth_failure", "exit_code": 2},
    )
    payload = error_payload(exc)
    assert payload["auth_diagnostics"]["kind"] == "auth_failure"
    assert "message" in payload


def test_gate_without_key_exits_2(project_root: Path) -> None:
    pdf = project_root / "skills" / "pdf"
    ensure_demo_pdfs(pdf / "evals" / "fixtures")
    result = run_check(pdf, source="test", root=project_root)
    assert result.exit_code == 2
    assert result.report is None
    assert result.error is not None
    assert "No agent is available" in (result.error.get("message") or "")
    hint = result.error.get("hint") or ""
    assert "Checked agent CLIs" in hint
    assert "SKILLGATE_" not in hint
    assert "--key-env" not in hint


def test_ambient_key_does_not_start_a_check(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-real-key")
    dest = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", dest)
    ensure_demo_pdfs(dest / "evals" / "fixtures")
    result = run_check(dest, source="test", root=tmp_path)
    assert result.exit_code == 2
    assert result.report is None


def test_run_check_uses_live_when_key_present(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.setenv("AFINAR_OPENAI_API_KEY", "sk-test-not-a-real-key")
    dest = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", dest)
    ensure_demo_pdfs(dest / "evals" / "fixtures")

    class LiveStub:
        name = "llm"

        def run(self, *args, **kwargs):
            from afinar.errors import HarnessError

            raise HarnessError("live stub")

    monkeypatch.setattr("afinar.gate.live_harness_or_error", lambda *a, **k: LiveStub())
    result = run_check(dest, source="test", root=tmp_path)
    assert result.exit_code == 1
    assert result.demo_notice is None
    assert result.error is not None
    assert "live stub" in (result.error.get("message") or "")


def test_live_auto_uses_cursor_when_vault_has_cursor_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    set_vault_key(tmp_path, "CURSOR_API_KEY", "cur-from-vault")
    monkeypatch.setattr("afinar.harness.bins._resolve_codex_bin", lambda _preferred: None)
    monkeypatch.setattr("afinar.harness.bins._resolve_claude_bin", lambda _preferred: None)
    monkeypatch.setattr("afinar.harness.bins._resolve_agent_bin", lambda _preferred: "/bin/agent")
    cfg = get_llm_config(tmp_path)
    harness = live_harness_or_error("auto", cfg)
    assert isinstance(harness, CursorAgentHarness)
    assert harness.name == "cursor-agent"


def test_vault_openai_key_does_not_start_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    set_vault_key(tmp_path, "OPENAI_API_KEY", "sk-from-vault")
    monkeypatch.setattr("afinar.harness.bins._resolve_codex_bin", lambda _preferred: None)
    monkeypatch.setattr("afinar.harness.bins._resolve_agent_bin", lambda _preferred: None)
    monkeypatch.setattr("afinar.harness.bins._resolve_claude_bin", lambda _preferred: None)
    cfg = get_llm_config(tmp_path)
    assert cfg.openai_api_key == "sk-from-vault"
    assert cfg.has_any_key is False


def test_openai_judge_without_scoring_key_exits_2(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AFINAR_JUDGE", "openai")
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    from conftest import enable_cursor_agent

    enable_cursor_agent(monkeypatch, tmp_path)
    dest = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", dest)
    ensure_demo_pdfs(dest / "evals" / "fixtures")

    class LiveStub:
        name = "cursor-agent"

        def run(self, *args, **kwargs):
            raise AssertionError("live harness should not run without a scoring key")

    monkeypatch.setattr("afinar.gate.live_harness_or_error", lambda *a, **k: LiveStub())
    result = run_check(dest, source="test", root=tmp_path)
    assert result.exit_code == 2
    assert result.report is None
    assert result.error is not None
    message = result.error.get("message") or ""
    assert "API key" in message
    assert "OpenAI" not in message
    blob = json.dumps(result.error)
    assert "sk-" not in blob


def test_run_check_exit_2_without_judge_threads_no_judge_flag(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conftest import enable_cursor_agent

    from afinar.engine import SuiteReport, TaskReport
    from afinar.scorers import Score

    enable_cursor_agent(monkeypatch, tmp_path)
    dest = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", dest)
    ensure_demo_pdfs(dest / "evals" / "fixtures")

    class StubHarness:
        name = "cursor-agent"

        def run(self, *args, **kwargs):
            raise AssertionError("run_eval is stubbed; harness.run must not be called")

    def fake_run_eval(*_args, **_kwargs) -> SuiteReport:
        task = TaskReport(
            task_id="should-trigger-1",
            prompt="demo",
            expect_skill="pdf",
            passed=True,
            scores=[
                Score(
                    scorer="skill_trigger",
                    passed=True,
                    detail="Triggered `pdf`",
                    expected="pdf",
                    actual="pdf",
                )
            ],
            selected_skill="pdf",
            judge={"status": "skip", "provider": "skip", "passed": None},
        )
        return SuiteReport(
            suite="pdf-pack",
            title="Dataset",
            skill="pdf",
            harness="cursor-agent",
            sandbox="local",
            passed=True,
            tasks=[task],
            skill_path=str(dest),
            config={"judge": {"provider": "skip", "display_name": "Checks"}},
        )

    monkeypatch.setattr("afinar.gate.live_harness_or_error", lambda *_a, **_k: StubHarness())
    monkeypatch.setattr("afinar.gate.run_eval", fake_run_eval)

    result = run_check(dest, source="test", root=tmp_path)
    assert result.report is None
    assert result.exit_code == 2
    assert result.error is not None
    assert "Pick a decision model" in (result.error.get("message") or "")

    opted_out = run_check(dest, source="test", root=tmp_path, no_judge=True)
    assert opted_out.report is not None
    assert opted_out.exit_code == 0


def test_live_without_key_still_errors(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("afinar.harness.bins._resolve_codex_bin", lambda _preferred: None)
    dest = tmp_path / "pdf"
    shutil.copytree(project_root / "skills" / "pdf", dest)
    ensure_demo_pdfs(dest / "evals" / "fixtures")

    result = run_check(dest, source="test", root=tmp_path)
    assert result.exit_code == 2
    assert result.report is None
    assert result.error is not None


def test_resolve_user_path_prefers_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = tmp_path / "proj"
    work = proj / "work"
    work.mkdir(parents=True)
    local = work / "pdf"
    local.mkdir()
    (local / "SKILL.md").write_text("---\nname: pdf\n---\n", encoding="utf-8")
    other = proj / "pdf"
    other.mkdir()
    (other / "SKILL.md").write_text("---\nname: other\n---\n", encoding="utf-8")
    monkeypatch.chdir(work)
    resolved = resolve_user_path(Path("./pdf"), proj)
    assert resolved == local.resolve()
    via_name = resolve_user_path(Path("pdf"), proj)
    assert via_name == local.resolve()


def test_comparison_only_run_does_not_move_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from afinar.deploy_gate import pack_gate_decision
    from afinar.engine import SuiteReport, TaskReport
    from afinar.history import append_eval, load_history
    from conftest import enable_cursor_agent

    from tests.no_skill_test_helpers import make_pack

    enable_cursor_agent(monkeypatch, tmp_path)
    pack = make_pack(tmp_path)
    append_eval(pack, run_id="green", passed=True, gate_moved=True)

    def fake_run_eval(*_args, **_kwargs) -> SuiteReport:
        return SuiteReport(
            suite="s",
            title="t",
            skill="test-pack",
            harness="cursor-agent",
            sandbox="local",
            passed=True,
            tasks=[
                TaskReport(
                    task_id="c1",
                    prompt="p",
                    expect_skill=None,
                    passed=True,
                    scores=[],
                    selected_skill=None,
                )
            ],
            skill_path=str(pack),
            config={"model": "m", "harness": "cursor-agent"},
        )

    class StubHarness:
        name = "cursor-agent"

        def run(self, *_a, **_k):
            raise AssertionError("not called")

    monkeypatch.setattr("afinar.gate.live_harness_or_error", lambda *_a, **_k: StubHarness())
    monkeypatch.setattr("afinar.gate.run_eval", fake_run_eval)

    result = run_check(
        pack,
        source="test",
        root=tmp_path,
        no_judge=True,
        comparison_only=True,
    )
    assert result.exit_code == 0
    rows = load_history(pack, limit=0)
    ctrl = next(r for r in rows if r["run_id"] == result.run_id)
    assert ctrl.get("gate_moved") is False
    assert ctrl["report"]["comparison_arm"] == "no_skill"
    assert pack_gate_decision(pack)[0] == "cleared"


def test_result_payload_key_order() -> None:
    keys = [
        "run_id",
        "exit_code",
        "demo_notice",
        "expect_fail_notice",
        "error",
        "report",
    ]
    assert list(CheckResultPayload.__annotations__) == keys
    res = CheckResult(run_id="r", exit_code=1, report=None)
    res_payload = result_payload(res)
    assert list(res_payload) == keys
    assert res_payload["report"] is None
    assert json.loads(json.dumps(res_payload)) == res_payload
