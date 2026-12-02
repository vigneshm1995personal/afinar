from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from skillgate_ai.agent_session_judge import AgentSessionJudge, _unwrap_cli_json
from skillgate_ai.baseline import run_baseline_comparison
from skillgate_ai.engine.run_setup import _reference_twin
from skillgate_ai.errors import SkillGateError
from skillgate_ai.ingest import IngestError, ingest_skill
from skillgate_ai.judge_openai.payload import _answers_from_decisions_list
from skillgate_ai.mcp.compact import compact_run_payload
from skillgate_ai.pack_validate import validate_skill_pack_cases
from skillgate_ai.scorers import score_task_completion

ROOT = Path(__file__).resolve().parents[1]


def _fake_suite(dest: Path):
    from skillgate_ai.engine import SuiteReport, TaskReport
    from skillgate_ai.scorers import Score

    task = TaskReport(
        task_id="extract-hello",
        prompt="demo",
        expect_skill="pdf",
        passed=True,
        scores=[Score(scorer="task_completion", passed=True, detail="", headline="")],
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
    )


def test_reference_twin_none_when_skill_missing(tmp_path: Path) -> None:
    assert _reference_twin(tmp_path, None) is None


def test_reference_twin_skips_when_skill_is_pdf(tmp_path: Path) -> None:
    pdf = tmp_path / "skills" / "pdf"
    pdf.mkdir(parents=True)
    (pdf / "SKILL.md").write_text("---\nname: pdf\ndescription: ref\n---\n", encoding="utf-8")
    from skillgate_ai.ingest import Skill

    skill = Skill(path=pdf, name="pdf", display_name="pdf", description="ref", body="")
    assert _reference_twin(tmp_path, skill) is None


def test_reference_twin_loads_pdf_under_project_root(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    pdf = root / "skills" / "pdf"
    pdf.mkdir(parents=True)
    (pdf / "SKILL.md").write_text("---\nname: pdf\ndescription: ref\n---\n", encoding="utf-8")
    mine = root / "skills" / "mine"
    mine.mkdir()
    (mine / "SKILL.md").write_text("---\nname: mine\ndescription: y\n---\n", encoding="utf-8")
    from skillgate_ai.ingest import Skill

    skill = Skill(path=mine, name="mine", display_name="mine", description="y", body="")
    twin = _reference_twin(root, skill)
    assert twin is not None
    assert twin.name == "pdf"


def test_reference_twin_does_not_walk_parents(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    parent.mkdir()
    (parent / "skills" / "pdf").mkdir(parents=True)
    skill_md = "---\nname: pdf\ndescription: x\n---\n"
    (parent / "skills" / "pdf" / "SKILL.md").write_text(skill_md, encoding="utf-8")
    skill_dir = parent / "sub" / "mine"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: mine\ndescription: y\n---\n", encoding="utf-8")
    from skillgate_ai.ingest import Skill

    skill = Skill(path=skill_dir, name="mine", display_name="mine", description="y", body="")
    assert _reference_twin(skill_dir, skill) is None


def test_baseline_unknown_case_exits_2(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "SKILL.md").write_text("---\nname: p\ndescription: d\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\nskill: p\ncases:\n  - id: only\n    prompt: hi\n    status: pinned\n",
        encoding="utf-8",
    )
    with pytest.raises(SkillGateError) as exc:
        run_baseline_comparison(pack, case_id="missing", no_judge=True)
    assert exc.value.exit_code == 2


def test_jev_parses_openrouter_output_choices() -> None:
    blob = {
        "output": {
            "task_completion": {"choice": "Fully completed", "reason": "done"},
            "correctness": {"choice": "Correct", "reason": "ok"},
        }
    }
    answers = _answers_from_decisions_list(blob)
    assert answers["task_completion"]["choice"] == "Fully completed"


def test_agent_session_judge_timeout() -> None:
    def runner(_argv: list[str], _timeout: float) -> tuple[int, str, str]:
        raise subprocess.TimeoutExpired(cmd="claude", timeout=1)

    judge = AgentSessionJudge(runner=runner)
    verdict = judge.judge("goal", [], "")
    assert verdict.get("status") == "error"
    assert "timed out" in (verdict.get("reason") or "").lower()


def test_agent_session_judge_explain_fail_is_none() -> None:
    judge = AgentSessionJudge(runner=lambda _a, _t: (0, "{}", ""))
    assert judge.explain_fail(["x"]) is None


def test_agent_session_judge_cli_error() -> None:
    def runner(argv: list[str], _timeout: float) -> tuple[int, str, str]:
        del argv
        return 1, "", "session limit"

    judge = AgentSessionJudge(runner=runner)
    verdict = judge.judge("goal", [], "")
    assert verdict.get("status") == "error"
    assert verdict.get("passed") is None


def test_agent_session_judge_bad_json() -> None:
    def runner(argv: list[str], _timeout: float) -> tuple[int, str, str]:
        del argv
        return 0, "not-json", ""

    judge = AgentSessionJudge(runner=runner)
    verdict = judge.judge("goal", [], "")
    assert verdict.get("status") == "error"
    assert "parse" in (verdict.get("reason") or "").lower()


def test_agent_session_judge_missing_answers() -> None:
    def runner(argv: list[str], _timeout: float) -> tuple[int, str, str]:
        del argv
        return 0, json.dumps({"not_answers": {}}), ""

    judge = AgentSessionJudge(runner=runner)
    verdict = judge.judge("goal", [{"name": "a"}], "tail")
    assert verdict.get("status") == "error"


def test_agent_session_judge_empty_stdout() -> None:
    def runner(argv: list[str], _timeout: float) -> tuple[int, str, str]:
        del argv
        return 0, "", ""

    judge = AgentSessionJudge(runner=runner)
    verdict = judge.judge("goal", [], "")
    assert verdict.get("status") == "error"


def test_unwrap_cli_json_accepts_bare_object() -> None:
    inner = {"answers": {"task_completion": {"choice": "Fully completed"}}}
    assert _unwrap_cli_json(json.dumps(inner)) == inner


def test_unwrap_cli_json_parses_nested_json_string() -> None:
    inner = {"answers": {"task_completion": {"choice": "Fully completed"}}}
    wrapped = json.dumps({"result": json.dumps(inner)})
    assert _unwrap_cli_json(wrapped) == inner


def test_agent_session_judge_parses_claude_cli_wrapper_dict_result() -> None:
    payload = {
        "answers": {
            "task_completion": {"choice": "Fully completed"},
            "correctness": {"choice": "Correct"},
            "instruction_adherence": {"choice": "Fully followed"},
            "evidence_action_validity": {"choice": "Fully supported"},
            "result_quality": {"choice": "Clear and complete"},
        }
    }
    wrapper = json.dumps({"result": payload})

    def runner(argv: list[str], _timeout: float) -> tuple[int, str, str]:
        del argv
        return 0, wrapper, ""

    judge = AgentSessionJudge(runner=runner)
    verdict = judge.judge("goal", [], "")
    assert verdict.get("status") == "completed"


def test_agent_session_judge_parses_claude_cli_wrapper() -> None:
    payload = {
        "answers": {
            "task_completion": {"choice": "Fully completed"},
            "correctness": {"choice": "Correct"},
            "instruction_adherence": {"choice": "Fully followed"},
            "evidence_action_validity": {"choice": "Fully supported"},
            "result_quality": {"choice": "Clear and complete"},
        }
    }
    wrapper = json.dumps({"result": json.dumps(payload)})

    def runner(argv: list[str], _timeout: float) -> tuple[int, str, str]:
        del argv
        return 0, wrapper, ""

    judge = AgentSessionJudge(runner=runner)
    verdict = judge.judge("goal", [], "")
    assert verdict.get("status") == "completed"
    assert verdict.get("passed") is True


def test_agent_session_judge_parses_verdict() -> None:
    payload = {
        "answers": {
            "task_completion": {"choice": "Fully completed"},
            "correctness": {"choice": "Correct"},
            "instruction_adherence": {"choice": "Fully followed"},
            "evidence_action_validity": {"choice": "Fully supported"},
            "result_quality": {"choice": "Clear and complete"},
        }
    }

    def runner(argv: list[str], _timeout: float) -> tuple[int, str, str]:
        del argv
        return 0, json.dumps(payload), ""

    judge = AgentSessionJudge(runner=runner)
    verdict = judge.judge("goal", [], "")
    assert verdict.get("passed") is True
    assert verdict.get("status") == "completed"


def test_compact_run_payload_keeps_small_report() -> None:
    slim = compact_run_payload({"report": {"tasks": [{"task_id": "t1"}]}}, include_report=True)
    assert slim.get("report_omitted") is not True
    assert slim["report"]["tasks"][0]["task_id"] == "t1"


def test_compact_run_payload_omits_report_bulk() -> None:
    tasks = [{"task_id": f"t{i}", "transcript": "x" * 5000} for i in range(30)]
    huge = {"report": {"tasks": tasks}}
    slim = compact_run_payload(huge, include_report=False)
    assert slim.get("report_omitted") is True
    assert len(json.dumps(slim)) < 20000


def test_ingest_rejects_invalid_cases_yaml(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "SKILL.md").write_text("---\nname: pack\ndescription: d\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    bad_cases = "schema: 1\nskill: pack\ncases: not-a-list\n"
    (pack / "evals" / "cases.yaml").write_text(bad_cases, encoding="utf-8")
    with pytest.raises(IngestError):
        ingest_skill(pack, strict=True)
    with pytest.raises(IngestError):
        validate_skill_pack_cases(pack)


def test_contains_substring_not_exact(tmp_path: Path) -> None:
    from skillgate_ai.suite import FileExpect

    out = tmp_path / "out.txt"
    out.write_text("hello world", encoding="utf-8")
    score = score_task_completion([FileExpect(path="out.txt", contains="world")], tmp_path)
    assert score.passed is True


@pytest.fixture
def mcp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from conftest import enable_cursor_agent

    from skillgate_ai.demo_files import ensure_demo_pdfs
    from skillgate_ai.mcp.context import McpContext

    monkeypatch.setenv("SKILLGATE_ROOT", str(tmp_path))
    monkeypatch.setenv("SKILLGATE_MCP_INPROC", "1")
    dest = tmp_path / "skills" / "pdf"
    shutil.copytree(ROOT / "skills" / "pdf", dest)
    ensure_demo_pdfs(dest / "evals" / "fixtures")
    enable_cursor_agent(monkeypatch, tmp_path)
    ctx = McpContext.for_root(tmp_path)
    yield ctx, dest


def test_baseline_none_arm_ignores_skill_trigger(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from skillgate_ai.engine.task import _judge_task
    from skillgate_ai.harness.base import HarnessResult
    from skillgate_ai.judge import SkipJudge
    from skillgate_ai.scorers import RunArtifacts, Score, TriggerEvidence
    from skillgate_ai.suite import TaskSpec

    task = TaskSpec(id="t1", prompt="do thing", expect_skill="mine", scorers=[])
    scores = [
        Score(scorer="skill_trigger", passed=False, headline="no trigger", detail=""),
        Score(scorer="task_completion", passed=True, headline="ok", detail=""),
    ]
    result = HarnessResult(
        stdout="",
        stderr="",
        returncode=0,
        transcript="",
        trigger=TriggerEvidence(selected_skill=None),
    )
    artifacts = RunArtifacts(workspace=tmp_path, trigger=result.trigger, stdout="", stderr="")
    passed, failures, judged, review = _judge_task(
        task,
        artifacts=artifacts,
        result=result,
        scores=scores,
        skills=[],
        harness=SimpleNamespace(name="cursor-agent"),
        judge=SkipJudge(),
        skill_root=None,
        spans=[],
        steps=0,
        errors=0,
        had_path=False,
        file_baseline=None,
        run_config={"skill_arm": "none"},
    )
    assert passed is True
    assert failures == []


def test_judge_provider_show_auto_exits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from skillgate_ai.cli import app

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "skills").mkdir()
    monkeypatch.setenv("SKILLGATE_ROOT", str(proj))
    monkeypatch.chdir(proj)
    result = CliRunner().invoke(app, ["judge", "provider", "show"])
    assert result.exit_code == 2


def test_judge_provider_set_writes_project_skillgate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from skillgate_ai.cli import app

    home = tmp_path / "home"
    home.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "skills").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SKILLGATE_ROOT", str(proj))
    monkeypatch.chdir(proj)
    from skillgate_ai.keys import set_vault_key

    set_vault_key(proj, "OPENAI_API_KEY", "sk-test")
    result = CliRunner().invoke(app, ["judge", "provider", "set", "openai"])
    assert result.exit_code == 0, result.output
    assert (proj / ".skillgate" / "judge").is_file()
    assert not (home / ".skillgate" / "judge").is_file()


def test_judge_provider_set_rejects_invalid_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from skillgate_ai.cli import app

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "skills").mkdir()
    monkeypatch.setenv("SKILLGATE_ROOT", str(proj))
    monkeypatch.chdir(proj)
    result = CliRunner().invoke(app, ["judge", "provider", "set", "not-a-real-provider"])
    assert result.exit_code != 0


def test_resolve_path_finds_skill_under_root(tmp_path: Path) -> None:
    from skillgate_ai.engine.run_setup import _resolve_path

    skill = tmp_path / "skills" / "mine"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: mine\ndescription: d\n---\n", encoding="utf-8")
    resolved = _resolve_path(tmp_path, tmp_path / "evals", "skills/mine")
    assert resolved == skill.resolve()


def test_judge_provider_set_global_writes_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from skillgate_ai.cli import app

    home = tmp_path / "home"
    home.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "skills").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SKILLGATE_ROOT", str(proj))
    monkeypatch.chdir(proj)
    from skillgate_ai.keys import set_vault_key

    set_vault_key(proj, "OPENAI_API_KEY", "sk-test")
    result = CliRunner().invoke(app, ["judge", "provider", "set", "openai", "--global"])
    assert result.exit_code == 0, result.output
    assert (home / ".skillgate" / "judge").is_file()


def test_mcp_baseline_compare_smoke(mcp_env, monkeypatch: pytest.MonkeyPatch) -> None:
    from skillgate_ai.baseline import BaselineArm, BaselineComparison
    from skillgate_ai.mcp import tools as mcp_tools

    ctx, _dest = mcp_env

    def fake_compare(*_a, **_k):
        return BaselineComparison(
            pack=ctx.root,
            arms=[BaselineArm("none", "no skill", None, "none")],
            rows=[],
            exit_code=0,
            regression=False,
            activation_pct=50.0,
        )

    monkeypatch.setattr("skillgate_ai.baseline.run_baseline_comparison", fake_compare)
    out = mcp_tools.baseline_compare(ctx, skill="pdf", no_judge=True)
    assert out["ok"] is True
    assert out["exit_code"] == 0
    assert "baseline" in out


def test_pack_validate_skips_when_no_cases_file(tmp_path: Path) -> None:
    pack = tmp_path / "bare"
    pack.mkdir()
    (pack / "SKILL.md").write_text("---\nname: bare\ndescription: d\n---\n", encoding="utf-8")
    validate_skill_pack_cases(pack)


def test_run_worker_main_requires_one_arg() -> None:
    from skillgate_ai.run_worker import main

    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2


def test_run_worker_main_reads_job_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from skillgate_ai.run_worker import main

    spec = tmp_path / "job.json"
    spec.write_text(
        json.dumps({"run_id": "w", "skill_path": str(tmp_path), "no_judge": True}),
        encoding="utf-8",
    )
    monkeypatch.setattr("skillgate_ai.run_worker.run_from_request", lambda _r: 0)
    with pytest.raises(SystemExit) as exc:
        main([str(spec)])
    assert exc.value.code == 0


def test_pack_validate_wraps_suite_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from skillgate_ai.errors import SuiteError

    pack = tmp_path / "suite-bad"
    pack.mkdir()
    (pack / "SKILL.md").write_text("---\nname: suite-bad\ndescription: d\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    cases = "schema: 1\nskill: suite-bad\ncases: []\n"
    (pack / "evals" / "cases.yaml").write_text(cases, encoding="utf-8")

    def boom(_root):
        raise SuiteError("suite broke", exit_code=2)

    monkeypatch.setattr("skillgate_ai.case_pack.load_case_pack", boom)
    with pytest.raises(IngestError) as exc:
        validate_skill_pack_cases(pack)
    assert exc.value.exit_code == 2


def test_pack_validate_wraps_skill_gate_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack = tmp_path / "bad"
    pack.mkdir()
    (pack / "SKILL.md").write_text("---\nname: bad\ndescription: d\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    cases = "schema: 1\nskill: bad\ncases: []\n"
    (pack / "evals" / "cases.yaml").write_text(cases, encoding="utf-8")

    def boom(_root):
        raise SkillGateError("nope", exit_code=2)

    monkeypatch.setattr("skillgate_ai.case_pack.load_case_pack", boom)
    with pytest.raises(IngestError) as exc:
        validate_skill_pack_cases(pack)
    assert exc.value.exit_code == 2


def test_pack_validate_accepts_good_cases(tmp_path: Path) -> None:
    pack = tmp_path / "good"
    pack.mkdir()
    (pack / "SKILL.md").write_text("---\nname: good\ndescription: d\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\nskill: good\ncases:\n  - id: one\n    prompt: hi\n    status: pinned\n",
        encoding="utf-8",
    )
    validate_skill_pack_cases(pack)


def test_run_worker_smoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from skillgate_ai.engine.models import SuiteReport
    from skillgate_ai.gate import CheckResult
    from skillgate_ai.run_worker import run_from_request

    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "SKILL.md").write_text("---\nname: pack\ndescription: d\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    spec = tmp_path / "job.json"
    spec.write_text(
        json.dumps(
            {
                "run_id": "abc123",
                "skill_path": str(pack),
                "root": str(tmp_path),
                "harness": "auto",
                "checks": None,
                "config": {},
                "tryout": False,
                "no_judge": True,
                "source": "mcp",
                "meta": {},
            }
        ),
        encoding="utf-8",
    )
    empty = SuiteReport(
        suite="pack",
        title="pack",
        skill="pack",
        harness="auto",
        sandbox="local",
        passed=True,
        tasks=[],
    )

    def fake_run_check(*_a, on_progress=None, **_k):
        if on_progress is not None:
            from skillgate_ai.engine.models import EvalProgress

            on_progress(
                EvalProgress(
                    suite="pack",
                    title="pack",
                    skill="pack",
                    harness="auto",
                    task_count=1,
                    completed_count=0,
                    current_task_id="t1",
                    tasks=[],
                )
            )
        return CheckResult(exit_code=0, report=empty)

    monkeypatch.setattr("skillgate_ai.run_worker.run_check", fake_run_check)
    assert run_from_request(json.loads(spec.read_text(encoding="utf-8"))) == 0


def test_run_worker_records_error_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from skillgate_ai.gate import CheckResult
    from skillgate_ai.run_worker import run_from_request

    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "SKILL.md").write_text("---\nname: pack\ndescription: d\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()

    def fake_run_check(*_a, **_k):
        return CheckResult(
            exit_code=2,
            report=None,
            error={"message": "boom", "hint": None},
        )

    monkeypatch.setattr("skillgate_ai.run_worker.run_check", fake_run_check)
    assert (
        run_from_request(
            {
                "run_id": "err1",
                "skill_path": str(pack),
                "root": str(tmp_path),
                "no_judge": True,
            }
        )
        == 2
    )


def test_mcp_version_compare_smoke(mcp_env, monkeypatch: pytest.MonkeyPatch) -> None:
    from skillgate_ai.baseline import BaselineArm, BaselineComparison
    from skillgate_ai.mcp import tools as mcp_tools

    ctx, _dest = mcp_env

    def fake_compare(*_a, **_k):
        return BaselineComparison(
            pack=ctx.root,
            arms=[
                BaselineArm("skill", "current", ctx.root, "with"),
                BaselineArm("baseline", "base", ctx.root, "with"),
            ],
            rows=[],
            exit_code=0,
            regression=False,
            activation_pct=100.0,
        )

    monkeypatch.setattr("skillgate_ai.baseline.run_baseline_comparison", fake_compare)
    out = mcp_tools.version_compare(
        ctx,
        skill="pdf",
        baseline_skill="pdf",
        no_judge=True,
    )
    assert out["ok"] is True
    assert out["exit_code"] == 0


def test_run_check_sets_skillgate_root_when_root_kwarg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from conftest import enable_cursor_agent

    from skillgate_ai.engine import SuiteReport
    from skillgate_ai.gate import run_check

    enable_cursor_agent(monkeypatch, tmp_path)
    proj = tmp_path / "proj"
    pack = proj / "skills" / "p"
    pack.mkdir(parents=True)
    (pack / "SKILL.md").write_text("---\nname: p\ndescription: d\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\nskill: p\ncases:\n  - id: one\n    prompt: hi\n    status: pinned\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("SKILLGATE_ROOT", raising=False)
    monkeypatch.setattr(
        "skillgate_ai.gate.run_eval",
        lambda *_a, **_k: SuiteReport(
            suite="p",
            title="p",
            skill="p",
            harness="cursor-agent",
            sandbox="local",
            passed=True,
            tasks=[],
            skill_path=str(pack),
        ),
    )
    run_check(pack, root=proj, no_judge=True)
    assert os.environ.get("SKILLGATE_ROOT") == str(proj.resolve())


def test_baseline_check_no_parent_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from conftest import enable_cursor_agent

    from skillgate_ai.engine import SuiteReport

    enable_cursor_agent(monkeypatch, tmp_path)
    proj = tmp_path / "proj"
    pack = proj / "skills" / "xlsx"
    pack.mkdir(parents=True)
    (pack / "SKILL.md").write_text("---\nname: xlsx\ndescription: d\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\nskill: xlsx\ncases:\n  - id: one\n    prompt: hi\n    status: pinned\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SKILLGATE_ROOT", str(proj))
    monkeypatch.setattr(
        "skillgate_ai.gate.run_eval",
        lambda *_a, **_k: SuiteReport(
            suite="xlsx",
            title="xlsx",
            skill="xlsx",
            harness="cursor-agent",
            sandbox="local",
            passed=True,
            tasks=[],
            skill_path=str(pack),
        ),
    )
    cmp = run_baseline_comparison(pack, no_judge=True, case_id="one")
    assert cmp.exit_code in (0, 1)


def test_baseline_honors_case_filter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "SKILL.md").write_text("---\nname: pack\ndescription: d\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\nskill: pack\ncases:\n"
        "  - id: first\n    prompt: one\n    status: pinned\n"
        "  - id: second\n    prompt: two\n    status: pinned\n",
        encoding="utf-8",
    )

    def fake_run_check(target, **kwargs):
        checks = kwargs.get("checks")
        task_id = str(checks[0]["id"]) if checks else "first"
        from skillgate_ai.engine.models import SuiteReport, TaskReport
        from skillgate_ai.gate import CheckResult
        from skillgate_ai.scorers import Score

        task = TaskReport(
            task_id=task_id,
            prompt="p",
            expect_skill="pack",
            passed=True,
            scores=[Score(scorer="task_completion", passed=True, detail="", headline="")],
            selected_skill="pack",
        )
        return CheckResult(
            report=SuiteReport(
                suite="pack",
                title="pack",
                skill="pack",
                harness="cursor-agent",
                sandbox="local",
                passed=True,
                tasks=[task],
            ),
            exit_code=0,
        )

    monkeypatch.setattr("skillgate_ai.baseline.run_check", fake_run_check)
    cmp = run_baseline_comparison(pack, no_judge=True, case_id="first")
    assert len(cmp.rows) == 1
    assert cmp.rows[0].case_id == "first"


def test_pass_rubric_scored_by_judge() -> None:
    from skillgate_ai.judge_openai.payload import _expected_outcome_text

    text = _expected_outcome_text(
        {
            "golden": {
                "contains": ["hello"],
                "pass_rubric": "Mentions the product name twice.",
            }
        }
    )
    assert text is not None
    assert "Pass rubric" in text
    assert "Mentions the product name twice" in text
    assert "substring" in text.lower()


def test_validate_skill_same_as_ingest_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from skillgate_ai.mcp import tools as mcp_tools
    from skillgate_ai.mcp.context import McpContext

    pack = tmp_path / "skills" / "bad"
    pack.mkdir(parents=True)
    (pack / "SKILL.md").write_text("---\nname: bad\ndescription: d\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\nskill: bad\ncases: not-a-list\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SKILLGATE_ROOT", str(tmp_path))
    ctx = McpContext.for_root(tmp_path)
    out = mcp_tools.validate_skill(ctx, skill="bad")
    assert out.get("ok") is False
    assert out.get("error")


def test_check_poll_compact_under_8k(mcp_env) -> None:
    from skillgate_ai.mcp import tools as mcp_tools

    ctx, dest = mcp_env
    tasks = [
        {
            "task_id": f"t{i}",
            "passed": True,
            "transcript": "x" * 4000,
            "failures": [],
        }
        for i in range(4)
    ]
    run_id = "compact8k01"
    ctx.registry.runs[run_id] = {
        "id": run_id,
        "status": "done",
        "passed": True,
        "gate": "green",
        "gate_decision": "cleared",
        "skill": "pdf",
        "skill_path": str(dest),
        "report": {"tasks": tasks, "task_count": 4, "passed": True},
    }
    polled = mcp_tools.check_poll(ctx, run_id=run_id, include_report=False)
    assert len(json.dumps(polled)) < 8000
    assert polled.get("report_omitted") is True


def test_report_get_full_only_when_requested(mcp_env) -> None:
    from skillgate_ai.history import append_eval
    from skillgate_ai.mcp import tools as mcp_tools

    ctx, dest = mcp_env
    tasks = [{"task_id": "t1", "transcript": "y" * 6000, "passed": True}]
    append_eval(
        dest,
        run_id="fullrep01",
        passed=True,
        report={"tasks": tasks, "task_count": 1, "passed": True, "suite": "pdf"},
    )
    slim = mcp_tools.report_get(ctx, run_id="fullrep01", skill="pdf", include_report=False)
    full = mcp_tools.report_get(ctx, run_id="fullrep01", skill="pdf", include_report=True)
    assert slim.get("report_omitted") is True
    assert (full.get("report") or {}).get("tasks")[0].get("transcript")
    assert slim.get("report") is None


def test_check_poll_wait_until_done(mcp_env, monkeypatch: pytest.MonkeyPatch) -> None:
    import itertools

    from skillgate_ai.mcp import tools as mcp_tools

    ctx, dest = mcp_env
    run_id = "waitpoll01"
    status_cycle = itertools.chain(["running", "running"], itertools.repeat("done"))

    def fake_resolve(_ctx, rid: str) -> dict:
        return {
            "id": rid,
            "status": next(status_cycle),
            "passed": True,
            "gate": "green",
            "gate_decision": "cleared",
            "skill": "pdf",
            "skill_path": str(dest),
        }

    monkeypatch.setattr(mcp_tools, "_resolve_run_record", fake_resolve)
    polled = mcp_tools.check_poll(ctx, run_id=run_id, wait_seconds=5)
    assert polled["status"] == "done"


def test_reference_twin_skips_on_path_traversal(tmp_path, monkeypatch, caplog):
    import logging

    from skillgate_ai.path_traversal import PathTraversalError

    monkeypatch.setattr(
        "skillgate_ai.engine.run_setup.ingest_skill",
        lambda *_a, **_k: (_ for _ in ()).throw(PathTraversalError("escape")),
    )
    root = tmp_path / "proj"
    root.mkdir()
    twin = root / "skills" / "pdf"
    twin.mkdir(parents=True)
    (twin / "SKILL.md").write_text("---\nname: pdf\ndescription: ref\n---\n", encoding="utf-8")
    mine = root / "skills" / "mine"
    mine.mkdir()
    (mine / "SKILL.md").write_text("---\nname: mine\ndescription: y\n---\n", encoding="utf-8")
    from skillgate_ai.ingest import Skill

    skill = Skill(path=mine, name="mine", display_name="mine", description="y", body="")
    caplog.set_level(logging.DEBUG, logger="skillgate_ai.engine.run_setup")
    assert _reference_twin(root, skill) is None
    assert any("Skipping reference twin" in r.message for r in caplog.records)


def test_reference_twin_outside_allowed_root_returns_none(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILLGATE_ROOT", str(tmp_path / "proj"))
    proj = tmp_path / "proj"
    proj.mkdir()
    skill_dir = proj / "skills" / "mine"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: mine\ndescription: y\n---\n", encoding="utf-8")
    twin = tmp_path / "skills" / "pdf"
    twin.mkdir(parents=True)
    (twin / "SKILL.md").write_text("---\nname: pdf\ndescription: ref\n---\n", encoding="utf-8")
    from skillgate_ai.ingest import ingest_skill

    skill = ingest_skill(skill_dir)
    assert _reference_twin(tmp_path, skill) is None


def test_ingest_skill_strict_wraps_path_traversal(tmp_path, monkeypatch):
    from skillgate_ai.path_traversal import PathTraversalError

    monkeypatch.setattr(
        "skillgate_ai.paths.skill_pack_root",
        lambda *_a, **_k: (_ for _ in ()).throw(PathTraversalError("escape")),
    )
    with pytest.raises(IngestError) as caught:
        ingest_skill(tmp_path / "x")
    assert "Skill folder not found" in caught.value.message
