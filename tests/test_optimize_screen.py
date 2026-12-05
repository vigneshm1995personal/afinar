from __future__ import annotations

from pathlib import Path

from optimize_fakes import FakeRunner, FakeSecondJudge

from skillgate_ai.optimize.config import build_config
from skillgate_ai.optimize.gates import ReasonCode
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


def test_screen_skipped_for_cost_goal(tmp_path) -> None:
    st, _ = _preflight_scorer(tmp_path, goal="cost")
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
