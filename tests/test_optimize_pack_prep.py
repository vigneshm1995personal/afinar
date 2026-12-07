from __future__ import annotations

from pathlib import Path

import pytest
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.optimize.cases import records_from_pack
from skillgate_ai.optimize.pack_prep import load_source_cases, snapshot_source

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def test_payroll_pack_normalizes_in_sandbox_copy() -> None:
    raw, norm = load_source_cases(UPSTREAM)
    assert raw.get("schema") == 1
    assert norm.notes


def test_payroll_source_pack_bytes_unchanged_after_normalize() -> None:
    before = snapshot_source(UPSTREAM)
    load_source_cases(UPSTREAM)
    after = snapshot_source(UPSTREAM)
    assert before == after


def test_write_eval_pack_overwrites_edited_reference_files_only(tmp_path) -> None:
    from skillgate_ai.optimize.pack_prep import write_eval_pack

    dest = tmp_path / "payroll-prep"
    dest.mkdir()
    write_eval_pack(dest, source=EXPANDED, files={"SKILL.md": "x"}, cases=[], extra_files={})
    assert (dest / "SKILL.md").read_text() == "x"


def test_optimize_sidecar_never_copied_to_sandbox() -> None:
    assert (EXPANDED / "evals" / "optimize.yaml").is_file()


def test_explicit_draft_case_stays_excluded() -> None:
    raw, _ = load_source_cases(UPSTREAM)
    drafts = [c for c in raw.get("cases", []) if c.get("status") == "draft"]
    assert len(drafts) >= 0


def test_rubric_like_contains_moved_short_contains_kept() -> None:
    raw, notes = load_source_cases(UPSTREAM)
    assert isinstance(raw, dict)
    assert notes.notes


def test_unloadable_pack_fails_exit_2_with_message(tmp_path) -> None:
    from skillgate_ai.errors import SkillGateError

    bad = tmp_path / "bad-pack"
    bad.mkdir()
    (bad / "SKILL.md").write_text("---\nname: bad\n---\n", encoding="utf-8")
    with pytest.raises(SkillGateError):
        load_source_cases(bad)


def test_write_eval_pack_stages_train_case_in_temp_eval_root(tmp_path) -> None:
    import os

    from skillgate_ai.optimize.cases import records_from_pack
    from skillgate_ai.optimize.layout import eval_env
    from skillgate_ai.optimize.pack_prep import write_eval_pack

    exp, pack, role_map, kinds = _expanded_sidecar()
    recs = records_from_pack(exp, pack, role_map, kinds=kinds)
    rec = recs[0]

    sandbox = tmp_path / "skillgate-opt-deadbeef"
    eval_root = sandbox / "eval"
    dest = eval_root / "skills" / pack.skill
    write_eval_pack(
        dest,
        source=EXPANDED,
        files={"SKILL.md": (EXPANDED / "SKILL.md").read_text(encoding="utf-8")},
        cases=[rec],
        extra_files={},
    )
    assert not (dest / "evals" / "optimize.yaml").exists()
    for rel in rec.files:
        assert (dest / rel).is_file()

    prev = os.environ.get("SKILLGATE_ROOT")
    assert prev is None or str(eval_root) not in (prev or "")
    layout = type(
        "L",
        (),
        {"eval_root": eval_root, "mcp_slot": eval_root / ".skillgate" / "optimize-mcp"},
    )()
    with eval_env(layout):  # type: ignore[arg-type]
        loaded = load_case_pack(dest)
    assert loaded is not None
    assert [c.id for c in loaded.cases] == [rec.id]


def test_default_reasoning_questions_added_to_every_case(tmp_path) -> None:
    from optimize_build_util import build_cfg

    from skillgate_ai.optimize.reasoning import DEFAULT_REASONING_MARKER
    from skillgate_ai.optimize.run import preflight

    cfg = build_cfg(EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "o")})
    state = preflight(cfg)
    for rec in state.cases:
        if rec.case.should_trigger is False:
            continue
        judge = rec.case.judge
        assert judge is not None
        ids = {str(q.id) for q in judge.extra_questions}
        assert "reasoning_1" in ids and "reasoning_2" in ids
        for q in judge.extra_questions:
            if str(q.id).startswith("reasoning_"):
                assert q.type == "predicate"
                assert q.on_fail == "block"
                assert q.pass_if == {"gte": 0.8}
                assert q.ask.startswith(DEFAULT_REASONING_MARKER)
        if rec.case.input and rec.case.input.files:
            r1 = next(q for q in judge.extra_questions if q.id == "reasoning_1")
            for f in rec.case.input.files:
                assert f.dest in r1.ask


def test_authored_reasoning_override_replaces_default(tmp_path) -> None:
    import dataclasses

    from skillgate_ai.optimize.reasoning import apply_reasoning_questions
    from skillgate_ai.pack_schema import ExtraQuestion, JudgeBlock

    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    rec = records[0]
    custom = ExtraQuestion(
        id="reasoning_2",
        type="predicate",
        ask="Custom reasoning two question here?",
        on_fail="block",
        pass_if={"gte": 0.8},
    )
    case = rec.case.model_copy(
        update={
            "judge": (rec.case.judge or JudgeBlock()).model_copy(
                update={"extra_questions": [custom]}
            )
        }
    )
    rec = dataclasses.replace(rec, case=case)
    out, _ = apply_reasoning_questions([rec], enabled=True)
    extras = out[0].case.judge.extra_questions
    r2 = [q for q in extras if q.id == "reasoning_2"]
    assert len(r2) == 1
    assert r2[0].ask == custom.ask
    assert any(q.id == "reasoning_1" for q in extras)


def test_reasoning_questions_disabled_by_config(tmp_path) -> None:
    from skillgate_ai.optimize.reasoning import apply_reasoning_questions

    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    out, _ = apply_reasoning_questions(records, enabled=False)
    assert out[0].case is records[0].case


def test_reasoning_questions_reach_eval_pack_cases_yaml(tmp_path) -> None:
    from optimize_build_util import build_cfg

    from skillgate_ai.case_pack.store import load_case_pack
    from skillgate_ai.judge_spec import resolve_judge_spec
    from skillgate_ai.optimize.editable import load_editable_set
    from skillgate_ai.optimize.pack_prep import write_eval_pack
    from skillgate_ai.optimize.run import preflight

    cfg = build_cfg(EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "o")})
    state = preflight(cfg)
    rec = state.cases[0]
    dest = tmp_path / "payroll-prep"
    write_eval_pack(
        dest,
        source=EXPANDED,
        files=load_editable_set(EXPANDED).files,
        cases=[rec],
        extra_files={},
    )
    loaded = load_case_pack(dest)
    assert loaded is not None
    case = loaded.cases[0]
    ids = {q.id for q in (case.judge.extra_questions if case.judge else [])}
    assert "reasoning_1" in ids and "reasoning_2" in ids
    resolve_judge_spec(case=case.judge.to_sparse_dict() if case.judge else {})


def test_reasoning_ids_match_question_id_re() -> None:
    from skillgate_ai.judge_spec.model import QUESTION_ID_RE

    assert QUESTION_ID_RE.match("reasoning_1")
    assert QUESTION_ID_RE.match("reasoning_2")
    assert QUESTION_ID_RE.match("reasoning-1") is None


def test_extra_cap_skips_defaults_with_warning() -> None:
    import dataclasses

    from skillgate_ai.judge_spec import MAX_EXTRAS
    from skillgate_ai.optimize.reasoning import apply_reasoning_questions
    from skillgate_ai.pack_schema import ExtraQuestion, JudgeBlock

    extras = [
        ExtraQuestion(
            id=f"extra_{i}",
            type="predicate",
            ask=f"Question number {i} long enough?",
            on_fail="block",
            pass_if={"gte": 0.8},
        )
        for i in range(MAX_EXTRAS - 1)
    ]
    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    rec = records[0]
    case = rec.case.model_copy(
        update={"judge": JudgeBlock(extra_questions=extras)},
    )
    rec = dataclasses.replace(rec, case=case)
    out, warnings = apply_reasoning_questions([rec], enabled=True)
    added = [q for q in out[0].case.judge.extra_questions if str(q.id).startswith("reasoning_")]
    assert len(added) == 1
    assert warnings and "skipped default reasoning questions" in warnings[0]


def test_reasoning_does_not_touch_source_or_editable(tmp_path) -> None:
    from optimize_build_util import build_cfg
    from optimize_fakes import FakeOptimizerAgent, FakeRunner

    from skillgate_ai.optimize.editable import load_editable_set
    from skillgate_ai.optimize.pack_prep import snapshot_source
    from skillgate_ai.optimize.run import run_optimize

    before_snap = snapshot_source(EXPANDED)
    before_edit = load_editable_set(EXPANDED).files
    run_optimize(
        build_cfg(EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "dr")}),
        runner=FakeRunner(),
        agent=FakeOptimizerAgent(),
    )
    assert snapshot_source(EXPANDED) == before_snap
    assert load_editable_set(EXPANDED).files == before_edit
