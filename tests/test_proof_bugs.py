from __future__ import annotations

import json
from pathlib import Path

import pytest

from skillgate_ai.agent_session_judge import AgentSessionJudge
from skillgate_ai.baseline import run_baseline_comparison
from skillgate_ai.engine.run_setup import _reference_twin
from skillgate_ai.errors import SkillGateError
from skillgate_ai.ingest import IngestError, ingest_skill
from skillgate_ai.judge_openai.payload import _answers_from_decisions_list
from skillgate_ai.mcp.compact import compact_run_payload
from skillgate_ai.pack_validate import validate_skill_pack_cases
from skillgate_ai.scorers import score_task_completion


def test_reference_twin_does_not_walk_parents(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    parent.mkdir()
    (parent / "skills" / "pdf").mkdir(parents=True)
    skill_md = "---\nname: pdf\ndescription: x\n---\n"
    (parent / "skills" / "pdf" / "SKILL.md").write_text(skill_md, encoding="utf-8")
    skill_dir = tmp_path / "mine"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("---\nname: mine\ndescription: y\n---\n", encoding="utf-8")
    from skillgate_ai.ingest import Skill

    skill = Skill(path=skill_dir, name="mine", display_name="mine", description="y", body="")
    assert _reference_twin(skill_dir, skill) is None


def test_baseline_unknown_case_exits(tmp_path: Path) -> None:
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


def test_jev_openrouter_output_parsing() -> None:
    blob = {
        "output": {
            "task_completion": {"choice": "Fully completed", "reason": "done"},
            "correctness": {"choice": "Correct", "reason": "ok"},
        }
    }
    answers = _answers_from_decisions_list(blob)
    assert answers["task_completion"]["choice"] == "Fully completed"


def test_agent_session_judge_fake_cli() -> None:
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


def test_task_completion_contains_is_substring(tmp_path: Path) -> None:
    from skillgate_ai.suite import FileExpect

    out = tmp_path / "out.txt"
    out.write_text("hello world", encoding="utf-8")
    score = score_task_completion([FileExpect(path="out.txt", contains="world")], tmp_path)
    assert score.passed is True
