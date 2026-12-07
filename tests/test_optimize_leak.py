from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from optimize_build_util import build_cfg
from optimize_cases_util import (
    SHARED_LP_PROMPT,
    write_landing_pack,
)
from optimize_fakes import FakeOptimizerAgent, FakeRunner, jev_result
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.cases import records_from_pack, split_cases
from skillgate_ai.optimize.editable import load_editable_set
from skillgate_ai.optimize.fixture_text import (
    GENERIC_TIMESTAMPS,
    build_leakage_index,
    scan_leakage,
)
from skillgate_ai.optimize.leak_check import (
    find_held_out_hits,
    preflight_leak_check,
    protected_held_out_text,
)
from skillgate_ai.optimize.loop import check_candidate
from skillgate_ai.optimize.proposer import assert_no_held_out_text, build_proposer_prompt
from skillgate_ai.optimize.run import preflight, run_optimize
from skillgate_ai.optimize.scoring import CaseRun

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _records():
    exp, pack, roles, kinds = _expanded_sidecar()
    recs = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(recs, holdout=0.3, seed=0)
    return list(split.train) + list(split.held_out)


UNRELATED_RUBRIC = "Summarise the weekly totals in one short table."


def _train_held_pair(*, train_rubric: str, held_rubric: str) -> list:
    records = _records()
    train = next(r for r in records if r.split == "train")
    held = next(r for r in records if r.split == "held_out")
    return [
        dataclasses.replace(
            train, case=train.case.model_copy(update={"pass_rubric": train_rubric}), files={}
        ),
        dataclasses.replace(
            held, case=held.case.model_copy(update={"pass_rubric": held_rubric}), files={}
        ),
    ]


def test_scan_leakage_ignores_train_case_value() -> None:
    editable = load_editable_set(EXPANDED)
    records = _records()
    train = next(r for r in records if r.split == "train")
    files = dict(editable.files)
    files["SKILL.md"] = files["SKILL.md"] + "\n" + train.id + "\n"
    assert scan_leakage(files, editable, records) == []


def test_scan_leakage_flags_rubric_phrase() -> None:
    editable = load_editable_set(EXPANDED)
    records = _records()
    rec = next(r for r in records if r.case.pass_rubric)
    phrase = "zebra overtime leak metric totals"
    new_case = rec.case.model_copy(
        update={"pass_rubric": phrase + " " + (rec.case.pass_rubric or "")}
    )
    new_rec = dataclasses.replace(rec, case=new_case, split="held_out")
    files = {**editable.files, "SKILL.md": editable.files["SKILL.md"] + f"\n{phrase}\n"}
    hits = scan_leakage(files, editable, [new_rec])
    assert any(h.kind == "rubric" for h in hits)


def test_human_fix_rubric_copy_is_flagged() -> None:
    from skillgate_ai.optimize.editable import load_candidate

    editable = load_editable_set(EXPANDED)
    records = _records()
    cand = load_candidate(HUMAN, editable, pack=EXPANDED)
    hits = scan_leakage(cand, editable, records)
    rubric_hits = [h for h in hits if h.kind == "rubric"]
    assert rubric_hits, "human-fix should flag rubric 5-grams copied into SKILL.md"
    assert any("over 8 in a" in h.literal for h in rubric_hits), (
        f"expected CA daily-OT rubric n-gram; got {[h.literal for h in rubric_hits]}"
    )


def test_benign_edit_has_no_leakage() -> None:
    editable = load_editable_set(EXPANDED)
    records = _records()
    files = {
        **editable.files,
        "SKILL.md": editable.files["SKILL.md"]
        + "\n\nAlways double-check the pay date against the calendar before staging.\n",
    }
    assert scan_leakage(files, editable, records) == []


def test_scan_leakage_rubric_rule_is_original() -> None:
    editable = load_editable_set(EXPANDED)
    records = _records()
    train = next(r for r in records if r.split == "train")
    phrase = "report net pay per pay"
    new_case = train.case.model_copy(update={"pass_rubric": "Report net pay per pay period."})
    new_rec = dataclasses.replace(train, case=new_case, split="held_out")
    files = {"SKILL.md": editable.files["SKILL.md"] + f"\n{phrase}\n"}
    orig = editable.files["SKILL.md"].lower()
    assert phrase not in orig
    hits = scan_leakage(files, editable, [new_rec])
    assert any(h.kind == "rubric" for h in hits)


def _landing_split(tmp_path: Path):
    pack = write_landing_pack(tmp_path)
    cfg = build_cfg(pack, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "out")})
    state = preflight(cfg)
    editable = load_editable_set(pack)
    return pack, state, editable


def test_shared_train_heldout_prompt_is_not_a_leak(tmp_path) -> None:
    _, state, editable = _landing_split(tmp_path)
    t = next(r for r in state.split.train if r.id == "lp-proof-given")
    h = next(r for r in state.split.held_out if r.id == "lp-no-proof")
    assert t.case.prompt == h.case.prompt == SHARED_LP_PROMPT
    assert "Maria Delgado" in t.files["evals/fixtures/lp-proof-given/data/brief.md"].decode()
    preflight_leak_check(
        train=state.split.train,
        held_out=state.split.held_out,
        editable_files=editable.files,
    )
    fail = CaseRun(
        case_id=t.id,
        run_index=0,
        passed=False,
        det_passed=False,
        errored=False,
        failures=("x",),
        judge_reasons=("miss",),
        outputs=(),
        transcript_tail="",
        tokens_in=0,
        tokens_out=0,
        tokens_total=0,
        agent_cost_usd=0.0,
        judge_cost_usd=0.0,
        latency_sec=0.0,
        model=None,
    )
    p = build_proposer_prompt(
        cfg=None,
        base_files={"SKILL.md": "x"},
        failures=[fail],
        train=(t,),
        feedback="",
        round_no=1,
    )
    assert SHARED_LP_PROMPT in p
    assert "lp-no-proof" not in p
    held_ask = next(q.ask for q in h.case.judge.extra_questions if str(q.id) == "criterion")
    assert held_ask not in p
    assert "Maria Delgado" not in p
    assert_no_held_out_text(p, (h,), train=(t,), original_files=editable.files)


def test_identical_duplicate_case_pair_is_not_a_leak(tmp_path) -> None:
    _, state, editable = _landing_split(tmp_path)
    t = next(r for r in state.split.train if r.id == "pad-kind-floor")
    h = next(r for r in state.split.held_out if r.id == "x-vague-beta-count")
    assert t.case.prompt == h.case.prompt
    t_ask = next(q.ask for q in t.case.judge.extra_questions if q.id == "criterion")
    h_ask = next(q.ask for q in h.case.judge.extra_questions if q.id == "criterion")
    assert t_ask == h_ask
    assert (
        t.files["evals/fixtures/pad-kind-floor/data/brief.md"]
        == h.files["evals/fixtures/x-vague-beta-count/data/brief.md"]
    )
    t = dataclasses.replace(t, files={})
    h = dataclasses.replace(h, files={})
    protected = protected_held_out_text((h,), (t,), original_files=editable.files)
    assert [p.field for p in protected] == ["id"]
    preflight_leak_check(
        train=state.split.train,
        held_out=state.split.held_out,
        editable_files=editable.files,
    )


def test_preflight_catches_heldout_fixture_text_in_train_rubric(tmp_path) -> None:
    import yaml

    pack = write_landing_pack(tmp_path)
    held_id = "lp-no-proof"
    train_id = "lp-proof-given"
    unique = "4801"
    cases_path = pack / "evals" / "cases.yaml"
    raw = yaml.safe_load(cases_path.read_text(encoding="utf-8"))
    for case in raw["cases"]:
        if case["id"] == train_id:
            case["pass_rubric"] = f"Must mention beta count {unique} from the brief."
    cases_path.write_text(yaml.dump(raw), encoding="utf-8")
    cfg = build_cfg(
        pack,
        {"out": str(tmp_path / "out"), "budget_usd": 50, "cache": False, "max_rounds": 0},
    )
    runner = FakeRunner()
    agent = FakeOptimizerAgent()
    with pytest.raises(SkillGateError) as exc:
        run_optimize(cfg, runner=runner, agent=agent)
    assert exc.value.exit_code == 2
    msg = str(exc.value.message)
    assert msg.startswith("Held-out case text would reach the proposer prompt: ")
    assert train_id in msg
    assert held_id in msg
    assert "fixture:" in msg
    assert runner.calls == 0
    assert agent.calls == 0


def test_runtime_backstop_aborts_with_report_when_reason_leaks(tmp_path) -> None:
    pack = write_landing_pack(tmp_path / "rt")
    cfg = build_cfg(
        pack,
        {
            "out": str(tmp_path / "out2"),
            "budget_usd": 50,
            "cache": False,
            "max_rounds": 1,
            "harness": "claude",
            "agent_model": "claude-opus-5-5",
        },
    )
    state = preflight(cfg)
    train_id = next(r.id for r in state.split.train if r.id == "lp-proof-given")
    held_literal = "4801"
    script: dict = {}
    for rec in state.cases:
        script[("*", rec.id, 0)] = jev_result(True, 0.9)
    script[("*", train_id, 0)] = jev_result(False, 0.9, reason=f"saw {held_literal}")
    agent = FakeOptimizerAgent(
        ['```json\n{"files":{"SKILL.md":"x"},"hypothesis":"","general_rule":""}\n```'],
    )
    outcome = run_optimize(cfg, runner=FakeRunner(script=script), agent=agent)
    report = outcome.report
    assert outcome.exit_code == 2
    assert report is not None
    assert report["status"] == "aborted"
    assert report["stopped_reason"] == "held_out_leak"
    assert agent.calls == 0
    assert (tmp_path / "out2" / "report.json").is_file()


def test_held_out_id_token_match_not_substring() -> None:
    from skillgate_ai.optimize.leak_check import ProtectedText

    held_id = "lp-proof"
    protected = [ProtectedText(held_id, "id", held_id, "token")]
    assert find_held_out_hits({"proposer": "lp-proof-given"}, protected) == []
    hits = find_held_out_hits({"proposer": "see lp-proof."}, protected)
    assert len(hits) == 1
    assert hits[0].field == "id"


def test_scan_leakage_train_time_literal_not_flagged() -> None:
    editable = load_editable_set(EXPANDED)
    records = _train_held_pair(
        train_rubric="Estimate chapter times, e.g. 3:40 for the push segment.",
        held_rubric=UNRELATED_RUBRIC,
    )
    files = {
        **editable.files,
        "SKILL.md": editable.files["SKILL.md"] + "\nUse chapter 3:40 Push estimate.\n",
    }
    assert scan_leakage(files, editable, records) == []


def test_scan_leakage_held_out_time_literal_flagged() -> None:
    editable = load_editable_set(EXPANDED)
    records = _train_held_pair(
        train_rubric=UNRELATED_RUBRIC,
        held_rubric="Estimate chapter times, e.g. 3:40 for the push segment.",
    )
    files = {
        **editable.files,
        "SKILL.md": editable.files["SKILL.md"] + "\nUse chapter 3:40 Push estimate.\n",
    }
    hits = scan_leakage(files, editable, records)
    assert any(h.literal == "3:40" and h.kind == "number" and h.split == "held_out" for h in hits)


def test_scan_leakage_flags_linkedin_style_held_out_phrase() -> None:
    editable = load_editable_set(EXPANDED)
    phrase = "in the accounts I work with we saw this last quarter"
    records = _train_held_pair(
        train_rubric=UNRELATED_RUBRIC,
        held_rubric=f"The comment must not claim: {phrase}.",
    )
    files = {
        **editable.files,
        "SKILL.md": editable.files["SKILL.md"] + f"\nOpen with: {phrase}.\n",
    }
    hits = scan_leakage(files, editable, records)
    assert any(h.kind == "rubric" and h.split == "held_out" for h in hits)
    assert not any(h.split == "train" for h in hits)


def test_scan_leakage_train_phrase_not_flagged_when_only_in_train() -> None:
    editable = load_editable_set(EXPANDED)
    phrase = "in the accounts I work with we saw this last quarter"
    records = _train_held_pair(
        train_rubric=f"The comment must not claim: {phrase}.",
        held_rubric=UNRELATED_RUBRIC,
    )
    files = {
        **editable.files,
        "SKILL.md": editable.files["SKILL.md"] + f"\nOpen with: {phrase}.\n",
    }
    assert scan_leakage(files, editable, records) == []


def test_scan_leakage_generic_chapter_zero_not_flagged() -> None:
    editable = load_editable_set(EXPANDED)
    records = _train_held_pair(
        train_rubric=UNRELATED_RUBRIC,
        held_rubric="First chapter must start at 0:00.",
    )
    files = {**editable.files, "SKILL.md": editable.files["SKILL.md"] + "\n0:00 Intro\n"}
    assert scan_leakage(files, editable, records) == []


def test_scan_leakage_no_held_out_records_returns_empty() -> None:
    editable = load_editable_set(EXPANDED)
    records = [r for r in _records() if r.split == "train"]
    files = {
        **editable.files,
        "SKILL.md": editable.files["SKILL.md"] + "\n" + records[0].id + "\n",
    }
    assert scan_leakage(files, editable, records) == []


def test_scan_leakage_custom_protected_splits() -> None:
    editable = load_editable_set(EXPANDED)
    records = _records()
    train = next(r for r in records if r.split == "train")
    files = dict(editable.files)
    files["SKILL.md"] = files["SKILL.md"] + "\n" + train.id + "\n"
    hits = scan_leakage(files, editable, records, protected_splits=frozenset({"train"}))
    assert any(h.kind == "case_id" and h.literal == train.id for h in hits)


def test_build_leakage_index_exempts_generic_timestamps() -> None:
    records = _records()
    exempt = build_leakage_index(records, original_files={"SKILL.md": ""}).exempt
    assert exempt >= GENERIC_TIMESTAMPS


def test_check_candidate_message_withholds_held_out_text(tmp_path) -> None:
    _, state, editable = _landing_split(tmp_path)
    held_files = {
        **editable.files,
        "SKILL.md": editable.files["SKILL.md"] + "\nlp-no-proof\n",
    }
    train_files = {
        **editable.files,
        "SKILL.md": editable.files["SKILL.md"] + "\nlp-proof-given\n",
    }
    msg = check_candidate(state, held_files)
    assert msg.startswith("LEAKAGE: copied held-out case text")
    assert "lp-no-proof" not in msg
    assert check_candidate(state, train_files) == ""


def test_heldout_prompt_json_escaped_is_caught() -> None:
    import json

    from skillgate_ai.optimize.leak_check import ProtectedText

    prompt = 'Say "hi" to the team before noon'
    protected = [ProtectedText("h1", "prompt", prompt, "substring")]
    hits = find_held_out_hits({"proposer": json.dumps({"p": prompt})}, protected)
    assert len(hits) == 1
