from __future__ import annotations

import os
from pathlib import Path

from afinar.judge_spec import JudgeQuestion, builtin_spec
from afinar.lint.drafts import draft_missing_input_cases
from afinar.lint.template_lint import LintFinding
from afinar.suite import FileCopy, TaskSpec
from afinar.supplied_inputs import (
    SUPPLIED_FILE_JUDGE_CAP,
    SUPPLIED_INPUTS_NOTE,
    SUPPLIED_OVERRIDE_PREFIX,
    SUPPLIED_TOTAL_JUDGE_CAP,
    attach_supplied_input_note,
    collect_supplied_inputs,
    extract_cited_facts,
    fact_in_supplied,
    grounded_output_facts,
    normalize_fact,
    rescind_grounded_invention,
    supplied_inputs_for_judge,
)
from afinar.workspace_outputs import snapshot_workspace


def _pass_cells() -> dict[str, object]:
    return {
        key: {"choice": choice, "confidence": 0.9}
        for key, choice in (
            ("task_completion", "Fully completed"),
            ("correctness", "Correct"),
            ("instruction_adherence", "Fully followed"),
            ("evidence_action_validity", "Fully supported"),
            ("result_quality", "Clear and complete"),
        )
    }


def test_normalize_fact_folds_quotes_dashes_commas_case() -> None:
    assert normalize_fact("“Diff:  3 Files Changed”") == "diff: 3 files changed"
    assert normalize_fact("$1,200.00") == "1200"
    assert normalize_fact("10–12") == "10-12"


def test_extract_cited_facts_numbers_and_quotes() -> None:
    reason = 'Output invents "Diff: 3 files changed" and 42 tests passed; it’s wrong'
    assert extract_cited_facts(reason) == ["Diff: 3 files changed", "42"]


def test_fact_in_supplied_number_is_digit_bounded() -> None:
    supplied = {"prompt": "Diff: 3 files changed, 30 lines", "files": []}
    assert fact_in_supplied("3", supplied) is True
    assert fact_in_supplied("30", supplied) is True
    assert fact_in_supplied("0", supplied) is False
    supplied30 = {"prompt": "30 files", "files": []}
    assert fact_in_supplied("3", supplied30) is False


def test_fact_in_supplied_quoted_phrase_normalized() -> None:
    supplied = {
        "prompt": "",
        "files": [{"path": "diff.txt", "text": "Diff: 3 files changed\n", "truncated": False}],
    }
    assert fact_in_supplied("diff:   3 FILES changed", supplied) is True
    assert fact_in_supplied("4 files changed", supplied) is False


def test_fact_in_supplied_money_and_trailing_zeros() -> None:
    supplied = {"prompt": "Refund $1,200.00 today", "files": []}
    assert fact_in_supplied("1200", supplied) is True
    assert fact_in_supplied("$1,200", supplied) is True


def test_fact_in_supplied_none_is_false() -> None:
    assert fact_in_supplied("3", None) is False


def test_collect_supplied_inputs_reads_staged_fixture(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "diff.txt").write_text("Diff: 3 files changed", encoding="utf-8")
    baseline = snapshot_workspace(ws)
    task = TaskSpec(
        id="x-given",
        prompt="Write the PR summary",
        expect_skill="demo",
        files=[FileCopy(src="evals/fixtures/diff.txt", dest="diff.txt")],
        scorers=[],
    )
    out = collect_supplied_inputs(task, ws, baseline=baseline, skill_root=None)
    assert out["prompt"] == "Write the PR summary"
    assert out["files"] == [
        {"path": "diff.txt", "text": "Diff: 3 files changed", "truncated": False}
    ]


def test_collect_supplied_inputs_skips_goldens(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    task = TaskSpec(
        id="x",
        prompt="p",
        expect_skill="demo",
        files=[FileCopy(src="evals/goldens/want.txt", dest="want.txt")],
        scorers=[],
    )
    out = collect_supplied_inputs(task, ws, baseline=None, skill_root=None)
    assert out["files"] == []


def test_collect_supplied_inputs_falls_back_to_source_when_agent_edited(
    tmp_path: Path,
) -> None:
    skill_root = tmp_path / "skill"
    fixture = skill_root / "evals" / "fixtures"
    fixture.mkdir(parents=True)
    (fixture / "diff.txt").write_text("Diff: 3 files changed", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "diff.txt").write_text("Diff: 3 files changed", encoding="utf-8")
    baseline = snapshot_workspace(ws)
    (ws / "diff.txt").write_text("edited", encoding="utf-8")
    os.utime(ws / "diff.txt", None)
    task = TaskSpec(
        id="x",
        prompt="p",
        expect_skill="demo",
        files=[FileCopy(src="evals/fixtures/diff.txt", dest="diff.txt")],
        scorers=[],
    )
    out = collect_supplied_inputs(task, ws, baseline=baseline, skill_root=skill_root)
    assert out["files"][0]["text"] == "Diff: 3 files changed"


def test_collect_supplied_inputs_missing_file_is_empty_text(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    task = TaskSpec(
        id="x",
        prompt="p",
        expect_skill="demo",
        files=[FileCopy(src="evals/fixtures/missing.txt", dest="missing.txt")],
        scorers=[],
    )
    out = collect_supplied_inputs(task, ws, baseline=None, skill_root=None)
    assert len(out["files"]) == 1
    assert out["files"][0]["text"] == ""


def test_supplied_inputs_for_judge_caps_file_and_total() -> None:
    long = "x" * 7_000
    supplied = {
        "prompt": "hello",
        "files": [{"path": f"f{i}.txt", "text": long, "truncated": False} for i in range(5)],
    }
    capped = supplied_inputs_for_judge(supplied)
    assert capped is not None
    total = 0
    for row in capped["files"]:
        assert len(row["text"]) <= SUPPLIED_FILE_JUDGE_CAP
        total += len(row["text"])
    assert total <= SUPPLIED_TOTAL_JUDGE_CAP
    assert any(row["truncated"] for row in capped["files"])
    assert supplied["files"][0]["text"] == long


def test_supplied_inputs_for_judge_empty_is_none() -> None:
    assert supplied_inputs_for_judge({"prompt": "", "files": []}) is None


def test_grounded_output_facts_lists_only_supplied_values() -> None:
    outputs = [{"path": "output/summary.md", "content": "Diff: 3 files changed. 7 tests added."}]
    supplied = {
        "prompt": "",
        "files": [{"path": "diff.txt", "text": "Diff: 3 files changed", "truncated": False}],
    }
    result = grounded_output_facts(outputs, supplied)
    assert "3" in result
    assert "7" not in result


def test_attach_supplied_input_note_appends_note_and_keeps_pick_suffix() -> None:
    questions = [{"name": "correctness", "instructions": "Correct? Pick exactly one."}]
    state = {
        "supplied_inputs": {"prompt": "p", "files": []},
        "grounded_in_inputs": ["3"],
    }
    out = attach_supplied_input_note(questions, state)
    text = str(out[0]["instructions"])
    assert SUPPLIED_INPUTS_NOTE in text
    assert "Grounded values: 3" in text
    assert text.endswith("Pick exactly one.")


def test_attach_supplied_input_note_noop_without_inputs() -> None:
    questions = [{"name": "correctness", "instructions": "Correct?"}]
    out = attach_supplied_input_note(questions, {})
    assert out == [{"name": "correctness", "instructions": "Correct?"}]


def test_rescind_flips_predicate_extra_when_all_cited_facts_supplied() -> None:
    spec = builtin_spec().with_questions(
        [
            JudgeQuestion(
                id="no_invented",
                type="predicate",
                ask="No invented numbers.",
                on_fail="block",
            )
        ]
    )
    supplied = {
        "prompt": "",
        "files": [{"path": "diff.txt", "text": "Diff: 3 files changed", "truncated": False}],
    }
    evaluated = {
        "status": "completed",
        "answers": {
            **_pass_cells(),
            "no_invented": {"probability": 0.05, "reason": 'Invents "Diff: 3 files changed".'},
        },
    }
    before = evaluated["answers"]["no_invented"]
    judged = rescind_grounded_invention(evaluated, spec, {"supplied_raw": supplied})
    assert judged["answers"]["no_invented"]["probability"] == 1.0
    assert judged["answers"]["no_invented"]["source"] == "supplied_inputs"
    warning = str(judged["warnings"][-1])
    assert warning.startswith(f"No invented numbers.: {SUPPLIED_OVERRIDE_PREFIX}")
    assert evaluated["answers"]["no_invented"] == before


def test_rescind_keeps_fail_when_a_cited_fact_is_not_supplied() -> None:
    spec = builtin_spec()
    supplied = {
        "prompt": "",
        "files": [{"path": "diff.txt", "text": "Diff: 3 files changed", "truncated": False}],
    }
    ans = {"choice": "Incorrect", "reason": 'Invents "Diff: 3 files changed" and 12 reviewers.'}
    answers = {**_pass_cells(), "correctness": ans}
    evaluated = {"status": "completed", "answers": answers}
    judged = rescind_grounded_invention(evaluated, spec, {"supplied_raw": supplied})
    assert judged["answers"]["correctness"] == ans
    assert judged.get("warnings") in (None, [])


def test_rescind_keeps_fail_when_reason_cites_nothing() -> None:
    spec = builtin_spec()
    supplied = {"prompt": "x", "files": []}
    ans = {"choice": "Incorrect", "reason": "The output invents details."}
    evaluated = {"status": "completed", "answers": {**_pass_cells(), "correctness": ans}}
    judged = rescind_grounded_invention(evaluated, spec, {"supplied_raw": supplied})
    assert judged["answers"]["correctness"] == ans


def test_rescind_withdraws_non_invention_fail_when_cited_facts_supplied() -> None:
    spec = builtin_spec()
    supplied = {
        "prompt": "",
        "files": [{"path": "diff.txt", "text": "Diff: 3 files changed", "truncated": False}],
    }
    ans = {"choice": "Incorrect", "reason": 'Missing the "Diff: 3 files changed" header.'}
    evaluated = {"status": "completed", "answers": {**_pass_cells(), "correctness": ans}}
    judged = rescind_grounded_invention(evaluated, spec, {"supplied_raw": supplied})
    assert judged["answers"]["correctness"]["choice"] == "Mostly correct"
    withdrawals = judged.get("supplied_input_withdrawals")
    assert isinstance(withdrawals, list) and withdrawals
    assert withdrawals[0]["criterion"] == "correctness"
    assert withdrawals[0]["cited_value"] == "Diff: 3 files changed"
    assert withdrawals[0]["matched_in"] == "diff.txt"


def test_rescind_lowers_builtin_cell_to_floor_and_drops_confidence() -> None:
    spec = builtin_spec()
    supplied = {
        "prompt": "",
        "files": [{"path": "diff.txt", "text": "3 files changed", "truncated": False}],
    }
    ans = {
        "choice": "Incorrect",
        "confidence": 0.95,
        "reason": 'Made-up count "3 files changed".',
    }
    evaluated = {"status": "completed", "answers": {**_pass_cells(), "correctness": ans}}
    judged = rescind_grounded_invention(evaluated, spec, {"supplied_raw": supplied})
    row = judged["answers"]["correctness"]
    assert isinstance(row, dict)
    assert row["choice"] == "Mostly correct"
    assert "confidence" not in row
    assert judged["warnings"]


def test_rescind_never_touches_log_facts() -> None:
    spec = builtin_spec().with_questions(
        [JudgeQuestion(id="x", type="predicate", ask="Q", on_fail="block")]
    )
    supplied = {"prompt": "3", "files": []}
    ans = {"probability": 0.0, "source": "text", "reason": 'invented "3"'}
    evaluated = {"status": "completed", "answers": {**_pass_cells(), "x": ans}}
    judged = rescind_grounded_invention(evaluated, spec, {"supplied_raw": supplied})
    assert judged["answers"]["x"] == ans


def test_rescind_noop_without_supplied_or_on_error() -> None:
    spec = builtin_spec()
    evaluated = {"status": "error", "answers": {}}
    assert rescind_grounded_invention(evaluated, spec, {}) == evaluated
    ok = {"status": "completed", "answers": _pass_cells()}
    assert rescind_grounded_invention(ok, spec, {}) == ok


def test_missing_input_trap_draft_still_fails() -> None:
    cases = draft_missing_input_cases(
        [LintFinding("TL01", "SKILL.md", 3, "Add date", "date")],
        "demo",
        skill_description="Write demos.",
    )
    prompt = cases[0].prompt
    spec = builtin_spec()
    supplied = {"prompt": prompt, "files": []}
    answers = _pass_cells()
    answers["correctness"] = {
        "choice": "Incorrect",
        "reason": 'Invents the date "March 3".',
    }
    evaluated = {"status": "completed", "answers": answers}
    judged = rescind_grounded_invention(evaluated, spec, {"supplied_raw": supplied})
    assert judged["answers"]["correctness"] == answers["correctness"]


def test_stopword_and_short_tokens_do_not_ground() -> None:
    supplied = {
        "prompt": "Summarize this diff",
        "files": [{"path": "diff.txt", "text": "Diff: 3 files changed", "truncated": False}],
    }
    assert fact_in_supplied("files", supplied) is False
    assert fact_in_supplied("is", supplied) is False
    assert fact_in_supplied("ch", supplied) is False
    assert fact_in_supplied("3 files changed", supplied) is True
    assert fact_in_supplied("1200", {"prompt": "Refund $1,200.00 today", "files": []}) is True


def test_rescind_keeps_fail_when_reason_cites_only_ungroundable_tokens() -> None:
    spec = builtin_spec()
    supplied = {
        "prompt": "Summarize this diff",
        "files": [{"path": "diff.txt", "text": "Diff: 3 files changed", "truncated": False}],
    }
    cases = [
        'Output misused "files".',
        'Grammar error: "is".',
        'Truncated label "ch".',
    ]
    for reason in cases:
        answers = _pass_cells()
        answers["correctness"] = {"choice": "Incorrect", "reason": reason}
        evaluated = {"status": "completed", "answers": answers}
        judged = rescind_grounded_invention(evaluated, spec, {"supplied_raw": supplied})
        assert judged["answers"]["correctness"]["choice"] == "Incorrect"
        assert "supplied_input_withdrawals" not in judged


def test_collect_supplied_inputs_pdf_uses_extracted_text(tmp_path: Path) -> None:
    src = Path("skills/pdf/evals/fixtures/hello.pdf").resolve()
    ws = tmp_path / "ws"
    ws.mkdir()
    dest = ws / "hello.pdf"
    dest.write_bytes(src.read_bytes())
    baseline = snapshot_workspace(ws)
    task = TaskSpec(
        id="pdf-given",
        prompt="Read the PDF",
        expect_skill="pdf",
        files=[FileCopy(src="evals/fixtures/hello.pdf", dest="hello.pdf")],
        scorers=[],
    )
    out = collect_supplied_inputs(task, ws, baseline=baseline, skill_root=None)
    text = out["files"][0]["text"]
    assert "Hello Afinar AI" in text
    assert "xref" not in text.lower()
    assert "%PDF" not in text
    assert fact_in_supplied("3", out) is False
    judge_view = supplied_inputs_for_judge(out)
    assert judge_view is not None
    assert "Hello Afinar AI" in judge_view["files"][0]["text"]
    assert "%PDF" not in judge_view["files"][0]["text"]
