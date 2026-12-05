from __future__ import annotations

import dataclasses
import json
from pathlib import Path

from optimize_fakes import FakeRunner, FakeSecondJudge

from skillgate_ai.optimize.agent_protocol import LoopContext, SubmitAction, dispatch
from skillgate_ai.optimize.config import build_config
from skillgate_ai.optimize.fixture_text import build_fixture_index
from skillgate_ai.optimize.gates import GateOutcome, ReasonCode
from skillgate_ai.optimize.run import evaluate_candidate, preflight
from skillgate_ai.optimize.scoring import Scorer
from skillgate_ai.optimize.screen import screen_set

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"

_FAIL = {"exit_code": 1, "report": {"tasks": [{"passed": False}]}}


def _preflight_scorer(tmp_path, *, runs=3, screen=True, goal="performance"):
    cfg = build_config(
        EXPANDED,
        {
            "dry_run": False,
            "budget_usd": 50,
            "out": str(tmp_path / "out"),
            "runs": runs,
            "screen": screen,
            "goal": goal,
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    scorer = Scorer(st.layout, cfg, st.ledger, st.runs.effective, cfg.pack, runner=FakeRunner())
    return st, scorer


def test_screen_baseline_perfect_rejects_without_scoring(tmp_path, monkeypatch) -> None:
    st, scorer = _preflight_scorer(tmp_path, runs=1)
    from skillgate_ai.optimize.editable import candidate_sha
    from skillgate_ai.optimize.run import Candidate

    monkeypatch.setattr("skillgate_ai.optimize.run.check_candidate_shape", lambda *a, **k: None)
    monkeypatch.setattr("skillgate_ai.optimize.run.check_fixture_text", lambda *a, **k: ([], None))
    train = [r for r in st.all_records if r.origin == "authored"]
    st.baseline = scorer.score(st.editable.files, train)
    calls_before = scorer.runner.calls
    files = {**st.editable.files, "SKILL.md": st.editable.files["SKILL.md"] + "\n# t\n"}
    cand = Candidate("c1", files, candidate_sha(files), "p", (), "h", "g")
    out = evaluate_candidate(st, cand, scorer, FakeSecondJudge())
    assert out.reason == ReasonCode.NO_WIN
    assert scorer.runner.calls == calls_before


def test_screen_skipped_for_cost_goal(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.editable import candidate_sha
    from skillgate_ai.optimize.run import Candidate

    st, scorer = _preflight_scorer(tmp_path, goal="cost")
    monkeypatch.setattr("skillgate_ai.optimize.run.check_candidate_shape", lambda *a, **k: None)
    monkeypatch.setattr("skillgate_ai.optimize.run.check_fixture_text", lambda *a, **k: ([], None))
    st.baseline = scorer.score(
        st.editable.files, [r for r in st.all_records if r.origin == "authored"]
    )
    files = {**st.editable.files, "SKILL.md": st.editable.files["SKILL.md"] + "\n# cost\n"}
    cand = Candidate("c1", files, candidate_sha(files), "p", (), "h", "g")
    evaluate_candidate(st, cand, scorer, FakeSecondJudge())
    assert st.screen_log == []


def test_screen_set_train_only(tmp_path) -> None:
    st, scorer = _preflight_scorer(tmp_path, runs=1)
    train = [r for r in st.all_records if r.split == "train" and r.origin == "authored"]
    trap = next(r for r in train if r.role == "trap")
    scorer.runner.script = {("*", trap.id, 0): _FAIL}
    st.baseline = scorer.score(st.editable.files, train)
    recs, trap_ids, _guard_ids = screen_set(st)
    assert all(r.split == "train" for r in recs)
    assert trap.id in trap_ids


def test_screen_rejects_when_delta_le_zero_without_full_eval(tmp_path, monkeypatch) -> None:
    st, scorer = _preflight_scorer(tmp_path, runs=3)
    from skillgate_ai.optimize.editable import candidate_sha
    from skillgate_ai.optimize.run import Candidate

    monkeypatch.setattr("skillgate_ai.optimize.run.check_candidate_shape", lambda *a, **k: None)
    monkeypatch.setattr("skillgate_ai.optimize.run.check_fixture_text", lambda *a, **k: ([], None))
    train = [r for r in st.all_records if r.origin == "authored"]
    trap = next(r for r in train if r.role == "trap")
    scorer.runner.script = {("*", trap.id, 0): _FAIL}
    st.baseline = scorer.score(st.editable.files, train)
    seen_before = len(scorer.runner.seen)
    files = {**st.editable.files, "SKILL.md": st.editable.files["SKILL.md"] + "\n# screen test\n"}
    cand_sha = candidate_sha(files)
    cand = Candidate("c1", files, cand_sha, "p", (), "h", "g")
    out = evaluate_candidate(st, cand, scorer, FakeSecondJudge())
    assert out.gate == "screen"
    new_seen = scorer.runner.seen[seen_before:]
    assert new_seen and max(s[2] for s in new_seen) == 0
    assert st.screen_log[-1]["passed"] is False


def _held_out_vault_ids(state) -> set[str]:
    return {r.id for r in state.all_records if r.split in ("held_out", "vault")}


def _assert_no_held_out_vault_in_screen(state, response: dict[str, object] | None = None) -> None:
    forbidden = _held_out_vault_ids(state)
    assert forbidden, "fixture must include held-out or vault cases"
    for entry in state.screen_log:
        assert not forbidden.intersection(entry.get("case_ids", []))
        blob = json.dumps(entry)
        assert not any(sid in blob for sid in forbidden)
    if response is not None:
        blob = json.dumps(response)
        assert not any(sid in blob for sid in forbidden)


def test_screen_never_scores_or_logs_held_out_or_vault(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.editable import candidate_sha
    from skillgate_ai.optimize.run import Candidate

    st, scorer = _preflight_scorer(tmp_path, runs=3)
    forbidden = _held_out_vault_ids(st)
    scored_case_ids: list[str] = []
    real_score = scorer.score

    def track_score(files, records, model=None, indices=None):
        if indices == [0] or (indices is not None and list(indices) == list(range(1, scorer.runs))):
            scored_case_ids.extend(r.id for r in records)
        return real_score(files, records, model=model, indices=indices)

    scorer.score = track_score  # type: ignore[method-assign]

    monkeypatch.setattr("skillgate_ai.optimize.run.check_candidate_shape", lambda *a, **k: None)
    monkeypatch.setattr("skillgate_ai.optimize.run.check_fixture_text", lambda *a, **k: ([], None))
    train = [r for r in st.all_records if r.origin == "authored"]
    trap = next(r for r in train if r.role == "trap")
    for i in range(3):
        scorer.runner.script[("*", trap.id, i)] = _FAIL
    st.baseline = real_score(st.editable.files, train)

    bad_files = {**st.editable.files, "SKILL.md": st.editable.files["SKILL.md"] + "\n# bad\n"}
    bad = Candidate("bad", bad_files, candidate_sha(bad_files), "p", (), "h", "g")
    scored_case_ids.clear()
    evaluate_candidate(st, bad, scorer, FakeSecondJudge())
    assert not forbidden.intersection(scored_case_ids)
    _assert_no_held_out_vault_in_screen(st)

    good_files = {**st.editable.files, "SKILL.md": st.editable.files["SKILL.md"] + "\n# good\n"}
    good = Candidate("good", good_files, candidate_sha(good_files), "p", (), "h", "g")
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.win_gate",
        lambda *a, **k: GateOutcome(False, ReasonCode.NO_WIN, "win", {"stop": True}),
    )
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.held_out_gate",
        lambda *a, **k: GateOutcome(True, ReasonCode.OK, "held_out", {}),
    )
    scored_case_ids.clear()
    evaluate_candidate(st, good, scorer, FakeSecondJudge())
    assert not forbidden.intersection(scored_case_ids)
    _assert_no_held_out_vault_in_screen(st)  # screen_log only; full eval may score held-out

    train_recs = [r for r in st.all_records if r.split == "train"]
    idx = build_fixture_index(
        train_recs, original_skill=st.editable.files["SKILL.md"], name_pool=()
    )
    ctx = LoopContext(st, None, FakeSecondJudge(), dict(st.editable.files), {}, idx)
    ctx.candidates["c1"] = good_files

    def on_submit(cand):
        return evaluate_candidate(st, cand, scorer, ctx.judge2)

    ctx.on_submit = on_submit
    resp = dispatch(
        SubmitAction.model_validate({"action": "submit_candidate", "candidate": "c1"}), ctx
    )
    assert set(resp.keys()) <= {"accepted", "reason", "budget_left_usd"}
    assert not forbidden.intersection(scored_case_ids)
    _assert_no_held_out_vault_in_screen(st, resp)  # scored_case_ids = screen-phase only


def test_accept_requires_full_n_win_gate(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize import gates
    from skillgate_ai.optimize.editable import candidate_sha
    from skillgate_ai.optimize.run import Candidate
    from skillgate_ai.optimize.screen import ScreenResult

    runs = 3
    st, scorer = _preflight_scorer(tmp_path, runs=runs)
    monkeypatch.setattr(
        "skillgate_ai.optimize.screen.screen_candidate",
        lambda state, cand, scorer: ScreenResult(
            passed=True,
            outcome=None,
            case_ids=("screen-trap",),
            trap_ids=(),
            guard_ids=(),
            delta=0.25,
            base_rate=0.5,
            cand_rate=0.75,
            guard_regressions=(),
            runs=1,
        ),
    )
    st.cfg = dataclasses.replace(st.cfg, min_effect=0.0)
    monkeypatch.setattr("skillgate_ai.optimize.run.check_candidate_shape", lambda *a, **k: None)
    monkeypatch.setattr("skillgate_ai.optimize.run.check_fixture_text", lambda *a, **k: ([], None))
    train = [r for r in st.all_records if r.origin == "authored"]
    trap = next(r for r in train if r.role == "trap")
    traps = [
        r.id
        for r in st.all_records
        if r.split == "train" and r.origin == "authored" and r.role == "trap"
    ]
    for i in range(runs):
        scorer.runner.script[("*", trap.id, i)] = _FAIL
    st.baseline = scorer.score(st.editable.files, train)
    base_sha = candidate_sha(st.editable.files)
    for i in range(runs):
        scorer.runner.script[(base_sha, trap.id, i)] = _FAIL

    margin_ns: list[int] = []
    real_margin = gates.noise_margin

    def spy_margin(base, trap_ids, *, n, min_effect):
        margin_ns.append(n)
        return real_margin(base, trap_ids, n=n, min_effect=min_effect)

    monkeypatch.setattr("skillgate_ai.optimize.gates.noise_margin", spy_margin)

    from skillgate_ai.optimize.gates import win_gate as real_win_gate

    seen_cand: list = []

    def spy_win_gate(goal, base, cand, confirm, recs, cfg, *, runs):
        seen_cand.append(list(cand))
        return real_win_gate(goal, base, cand, confirm, recs, cfg, runs=runs)

    monkeypatch.setattr("skillgate_ai.optimize.run.win_gate", spy_win_gate)
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.held_out_gate",
        lambda *a, **k: GateOutcome(True, ReasonCode.OK, "held_out", {}),
    )

    files = {**st.editable.files, "SKILL.md": st.editable.files["SKILL.md"] + "\n# win\n"}
    cand = Candidate("c1", files, candidate_sha(files), "p", (), "h", "g")
    evaluate_candidate(st, cand, scorer, FakeSecondJudge())

    assert margin_ns and margin_ns[-1] == runs
    assert seen_cand, "win_gate must run after screen passes"
    from collections import Counter

    cand_runs = max(seen_cand, key=len)
    counts = Counter(r.case_id for r in cand_runs)
    for tid in traps:
        assert counts[tid] == runs, f"{tid}: {counts[tid]} in {dict(list(counts.items())[:4])}"
