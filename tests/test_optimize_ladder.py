from __future__ import annotations

from pathlib import Path

import pytest
from optimize_build_util import build_cfg
from optimize_fakes import FakeOptimizerAgent, FakeRunner, FakeSecondJudge, jev_result

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.agent_protocol import ReadFailuresAction, dispatch
from skillgate_ai.optimize.config import parse_ladder_rung, parse_ladder_rungs
from skillgate_ai.optimize.editable import candidate_sha, changed_paths
from skillgate_ai.optimize.gates import GateOutcome, ReasonCode
from skillgate_ai.optimize.run import Candidate, evaluate_candidate, preflight, run_optimize
from skillgate_ai.optimize.scoring import Scorer

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"
SONNET_OPT = {"optimizer_model": "claude:claude-sonnet-5-5"}


def _ladder_cfg(tmp_path: Path, **extra: object):
    return build_cfg(
        EXPANDED,
        {
            "dry_run": False,
            "budget_usd": 200,
            "out": str(tmp_path / "out"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "claude-sonnet-5-5",
            "model_ladder": "claude:cheap-model,claude:mid-model,claude:late-model",
            "runs": 1,
            "screen": False,
            "candidate": str(HUMAN),
            **SONNET_OPT,
            **extra,
        },
    )


def _patch_gates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("skillgate_ai.optimize.run.check_candidate_shape", lambda *a, **k: None)
    monkeypatch.setattr(
        "skillgate_ai.optimize.sweep.final_sweep",
        lambda *a, **k: GateOutcome(True, ReasonCode.OK, "sweep", {}),
    )


def test_parse_ladder_rung_syntax() -> None:
    r = parse_ladder_rung("ollama:qwen3.5:9b")
    assert r.harness == "ollama" and r.model == "qwen3.5:9b"
    r = parse_ladder_rung("claude-code:x")
    assert r.harness == "claude" and r.model == "x"
    r = parse_ladder_rung("local:m")
    assert r.harness == "ollama" and r.model == "m"
    r = parse_ladder_rung("qwen3.5:9b")
    assert r.harness is None and r.model == "qwen3.5:9b"
    r = parse_ladder_rung("claude-haiku-5-5")
    assert r.harness is None and r.model == "claude-haiku-5-5"
    with pytest.raises(SkillGateError, match="Duplicate"):
        parse_ladder_rungs(["a", "a"], goal="ladder")


def test_ladder_stops_at_cheapest_passing_model(tmp_path, monkeypatch) -> None:
    _patch_gates(monkeypatch)
    runner = FakeRunner()
    runner.model_script[("claude:cheap-model", "*", "*")] = jev_result(False, 0.2)
    cfg = _ladder_cfg(tmp_path)
    outcome = run_optimize(cfg, runner=runner, judge2=FakeSecondJudge(), echo=lambda _s: None)
    assert outcome.report is not None
    lad = outcome.report["ladder"]
    assert lad["recommended"] == "claude:mid-model"
    models = {m["model"]: m["status"] for m in lad["models"]}
    assert models["claude:late-model"] == "not_run"
    late_calls = [m for m in runner.models_seen if m[1] == "late-model"]
    assert not late_calls


def test_ladder_recommends_reference_when_none_pass(tmp_path, monkeypatch) -> None:
    _patch_gates(monkeypatch)
    runner = FakeRunner()
    runner.model_script[("claude:cheap-model", "*", "*")] = jev_result(False, 0.2)
    runner.model_script[("claude:mid-model", "*", "*")] = jev_result(False, 0.2)
    runner.model_script[("claude:late-model", "*", "*")] = jev_result(False, 0.2)
    cfg = _ladder_cfg(tmp_path)
    outcome = run_optimize(cfg, runner=runner, judge2=FakeSecondJudge(), echo=lambda _s: None)
    lad = outcome.report["ladder"]
    assert lad["recommended_is_reference"] is True
    assert outcome.report["models"]["recommended_model"] == "claude:claude-sonnet-5-5"


def test_rung_blocked_by_held_out_drop_second_judge(tmp_path, monkeypatch) -> None:
    _patch_gates(monkeypatch)
    cfg = _ladder_cfg(tmp_path)
    st = preflight(cfg, judge2=FakeSecondJudge())
    runner = FakeRunner()
    scorer = Scorer(st.layout, cfg, st.ledger, st.runs.effective, cfg.pack, runner=runner)
    st.baseline = scorer.score(
        st.editable.files, [r for r in st.all_records if r.origin == "authored"]
    )
    from skillgate_ai.optimize import ladder as ladder_mod

    runner.model_script[("claude:cheap-model", "*", "*")] = jev_result(False, 0.2)
    from skillgate_ai.optimize.run import _second_judge_held_out

    _second_judge_held_out(st, FakeSecondJudge())
    ladder_mod.init_confidence(st)
    held_id = next(r.id for r in st.all_records if r.split == "held_out")
    ladder_mod.run_ladder(
        st,
        scorer,
        FakeSecondJudge(fail_pairs=frozenset({(held_id, "mid-model")})),
        st.editable.files,
        agent=FakeOptimizerAgent(['{"action":"stop","reason":"x"}']),
        echo=lambda _s: None,
    )
    row = next(m for m in st.ladder["models"] if m["model"] == "claude:mid-model")
    assert row["status"] == "fail"
    assert "held_out_second" in row.get("fail_reasons", [])


def test_edit_blocked_by_held_out_drop(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize import ladder as ladder_mod
    from skillgate_ai.optimize.run import _second_judge_held_out

    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": False,
            "budget_usd": 50,
            "out": str(tmp_path / "gate"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "claude-sonnet-5-5",
            "model_ladder": "claude:haiku",
            "runs": 3,
            "screen": False,
            **SONNET_OPT,
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    held_id = next(r.id for r in st.all_records if r.split == "held_out")
    mkey = "claude:claude-sonnet-5-5"
    runner = FakeRunner()
    runner.model_script[(mkey, "*", "*")] = jev_result(True, 0.95)
    scorer = Scorer(st.layout, cfg, st.ledger, 3, cfg.pack, runner=runner)
    st.baseline = scorer.score(
        st.editable.files, [r for r in st.all_records if r.origin == "authored"]
    )
    _second_judge_held_out(st, FakeSecondJudge())
    ladder_mod.init_confidence(st)
    runner.model_script[(mkey, held_id, "*")] = jev_result(True, 0.05)
    monkeypatch.setattr("skillgate_ai.optimize.run.check_candidate_shape", lambda *a, **k: None)
    monkeypatch.setattr("skillgate_ai.optimize.run.check_fixture_text", lambda *a, **k: ([], None))
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.win_gate",
        lambda *a, **k: GateOutcome(True, ReasonCode.OK, "win", {}),
    )
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.held_out_gate",
        lambda *a, **k: GateOutcome(True, ReasonCode.OK, "held_out", {}),
    )
    monkeypatch.setattr(
        ladder_mod,
        "confidence_win",
        lambda _s, _t: GateOutcome(True, ReasonCode.OK, "confidence_win", {}),
    )

    files = {**st.editable.files, "SKILL.md": st.editable.files["SKILL.md"] + "\nfix\n"}
    cand = Candidate(
        "c1",
        files,
        candidate_sha(files),
        "original",
        changed_paths(st.editable.files, files),
        "h",
        "g",
    )
    gate = evaluate_candidate(st, cand, scorer, FakeSecondJudge())
    assert gate.gate == "confidence_held_out"
    assert gate.reason == ReasonCode.HELDOUT_DROP


def test_existing_gates_run_in_order_for_ladder(tmp_path, monkeypatch) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": False,
            "budget_usd": 50,
            "out": str(tmp_path / "ord"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "m",
            "model_ladder": "claude:haiku",
            "runs": 1,
            **SONNET_OPT,
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    runner = FakeRunner()
    scorer = Scorer(st.layout, cfg, st.ledger, 1, cfg.pack, runner=runner)
    st.baseline = scorer.score(
        st.editable.files, [r for r in st.all_records if r.origin == "authored"]
    )
    from skillgate_ai.optimize import ladder as ladder_mod

    ladder_mod.init_confidence(st)
    monkeypatch.setattr("skillgate_ai.optimize.run.check_candidate_shape", lambda *a, **k: None)
    from skillgate_ai.optimize.fixture_text import FixtureHit

    monkeypatch.setattr(
        "skillgate_ai.optimize.run.check_fixture_text",
        lambda *a, **k: (
            [FixtureHit(kind="number", literal="9.99", split="train", path="SKILL.md")],
            None,
        ),
    )
    calls_before = runner.calls
    files = {**st.editable.files, "SKILL.md": st.editable.files["SKILL.md"] + "\n9.99\n"}
    cand = Candidate(
        "c1",
        files,
        candidate_sha(files),
        "original",
        changed_paths(st.editable.files, files),
        "h",
        "g",
    )
    gate = evaluate_candidate(st, cand, scorer, FakeSecondJudge())
    assert gate.gate == "fixture_text"
    assert runner.calls == calls_before


def test_read_failures_ladder_targets_train_only_ranked(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.agent_protocol import LoopContext

    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "rf"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "m",
            "model_ladder": "claude:haiku",
            **SONNET_OPT,
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    runner = FakeRunner()
    scorer = Scorer(st.layout, cfg, st.ledger, st.runs.effective, cfg.pack, runner=runner)
    st.baseline = scorer.score(
        st.editable.files, [r for r in st.all_records if r.origin == "authored"]
    )
    from skillgate_ai.optimize import ladder as ladder_mod

    ladder_mod.init_confidence(st)
    if not st.confidence_targets:
        from skillgate_ai.optimize.confidence import CaseConfidence, RangeStats, TargetCase

        train_recs = [r for r in st.all_records if r.split == "train"]
        st.confidence_targets = [
            TargetCase(
                case_id=train_recs[0].id if train_recs else "t1",
                kind="failure",
                rank=1,
                conf=CaseConfidence(
                    case_id="x",
                    stats=RangeStats(3, 0.2, 0.5, 0.9, 0.7, 0.1),
                    per_key={},
                    pass_rate=1.0,
                    all_passed=True,
                    any_failed=False,
                    source="jev",
                    worst_run_index=0,
                    worst_rationale=("k: c (0.20) — r",),
                ),
            )
        ]
    from skillgate_ai.optimize.fixture_text import build_fixture_index

    skill = st.editable.files["SKILL.md"]
    idx = build_fixture_index(train_recs, original_skill=skill, name_pool=())
    ctx = LoopContext(st, None, FakeSecondJudge(), dict(st.editable.files), {}, idx)
    act = ReadFailuresAction.model_validate({"action": "read_failures", "candidate": "original"})
    resp = dispatch(act, ctx)
    failures = resp.get("failures") or resp.get("entries") or []
    ranks = [f.get("rank") for f in failures if "rank" in f]
    assert ranks == sorted(ranks)
    held = {r.id for r in st.all_records if r.split == "held_out"}
    assert all(f.get("case_id") not in held for f in failures)
    assert failures and "confidence" in failures[0]
    assert "per_key" in failures[0]
    assert failures[0]["worst_run"]["rationale"] is not None


def test_budget_stop_mid_ladder_writes_partial_report(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.budget import BudgetStop

    _patch_gates(monkeypatch)
    cfg = _ladder_cfg(tmp_path)
    runner = FakeRunner()
    real_score = Scorer.score

    def boom(self, files, cases, **kwargs):
        model = kwargs.get("model")
        if model in ("cheap-model", "mid-model", "late-model"):
            raise BudgetStop("cap")
        return real_score(self, files, cases, **kwargs)

    monkeypatch.setattr(Scorer, "score", boom)
    outcome = run_optimize(cfg, runner=runner, judge2=FakeSecondJudge(), echo=lambda _s: None)
    assert outcome.report is not None
    assert outcome.report["ladder"]["stopped_reason"] == "budget"
    stopped = [m for m in outcome.report["ladder"]["models"] if m["status"] == "budget_stopped"]
    assert stopped


def test_refix_per_rung_runs_fix_loop_for_short_rung(tmp_path, monkeypatch) -> None:
    _patch_gates(monkeypatch)
    agent_calls: list[int] = []
    sweep_calls: list[int] = []

    class CountingAgent(FakeOptimizerAgent):
        def turn(self, prompt: str):
            agent_calls.append(1)
            return super().turn(prompt)

    def track_sweep(*_a, **_k):
        sweep_calls.append(1)
        return GateOutcome(True, ReasonCode.OK, "sweep", {})

    monkeypatch.setattr("skillgate_ai.optimize.sweep.final_sweep", track_sweep)

    accepted_files: dict[str, str] | None = None
    phase1_targets_snapshot: list[object] | None = None
    parent_targets_ref: list[object] | None = None

    import skillgate_ai.optimize.ladder_walk as ladder_walk_mod

    _real_run_ladder = ladder_walk_mod.run_ladder

    def run_ladder_capture_phase1(state, scorer, judge2, files, *, agent, echo):
        nonlocal phase1_targets_snapshot, parent_targets_ref
        phase1_targets_snapshot = list(state.confidence_targets)
        parent_targets_ref = state.confidence_targets
        return _real_run_ladder(state, scorer, judge2, files, agent=agent, echo=echo)

    monkeypatch.setattr(ladder_walk_mod, "run_ladder", run_ladder_capture_phase1)

    def fake_loop(rstate, *, agent, scorer, judge2, echo):
        nonlocal accepted_files
        from typing import cast

        from skillgate_ai.optimize.agent_protocol import LoopContext, build_agent_prompt
        from skillgate_ai.optimize.confidence import ConfidenceRun, case_confidence, rank_targets
        from skillgate_ai.optimize.fixture_text import build_fixture_index
        from skillgate_ai.optimize.loop import OPTIMIZER_SYSTEM

        agent_calls.append(1)
        expected_targets = rank_targets(
            case_confidence(cast(list[ConfidenceRun], rstate.fix_reference_runs)),
            rstate.cfg.kinds,
        )
        assert rstate.confidence_targets == expected_targets
        assert parent_targets_ref is not None
        assert rstate.confidence_targets is not parent_targets_ref
        assert phase1_targets_snapshot is not None
        assert rstate.confidence_targets != phase1_targets_snapshot
        train_recs = [
            r for r in rstate.all_records if r.split == "train" and r.origin == "authored"
        ]
        idx = build_fixture_index(
            train_recs, original_skill=rstate.editable.files["SKILL.md"], name_pool=()
        )
        ctx = LoopContext(rstate, scorer, judge2, dict(rstate.editable.files), {}, idx)
        prompt = build_agent_prompt(ctx, round_no=1, system=OPTIMIZER_SYSTEM)
        top = expected_targets[0]
        st0 = top.conf.stats
        rung_bit = (
            f"{top.case_id} [{top.kind}] min={st0.min:.2f} mean={st0.mean:.2f} "
            f"max={st0.max:.2f} range={st0.range:.2f}"
        )
        assert rung_bit in prompt
        if phase1_targets_snapshot:
            p1 = phase1_targets_snapshot[0]
            phase1_bit = (
                f"{p1.case_id} [{p1.kind}] min={p1.conf.stats.min:.2f} "
                f"mean={p1.conf.stats.mean:.2f} max={p1.conf.stats.max:.2f} "
                f"range={p1.conf.stats.range:.2f}"
            )
            assert phase1_bit != rung_bit
        else:
            assert "Targets (train" in prompt
        rung = rstate.phase_rung
        if rung is not None:
            runner.model_script[(f"claude:{rung.model}", "*", "*")] = jev_result(True, 0.95)
        files = {
            **rstate.editable.files,
            "SKILL.md": rstate.editable.files["SKILL.md"] + "\nrefix tweak\n",
        }
        accepted_files = files
        rstate.accepted.append(
            (
                Candidate(
                    "r1",
                    files,
                    candidate_sha(files),
                    "original",
                    changed_paths(rstate.editable.files, files),
                    "h",
                    "g",
                ),
                GateOutcome(True, ReasonCode.OK, "win", {}),
                {},
            )
        )

    monkeypatch.setattr("skillgate_ai.optimize.loop.run_agent_loop", fake_loop)

    runner = FakeRunner()
    runner.model_script[("claude:cheap-model", "*", "*")] = jev_result(False, 0.2)
    runner.model_script[("claude:mid-model", "*", "*")] = jev_result(True, 0.95)
    cfg = _ladder_cfg(tmp_path, refix_per_rung=False)
    run_optimize(
        cfg,
        runner=runner,
        judge2=FakeSecondJudge(),
        agent=CountingAgent(['{"action":"stop","reason":"x"}']),
        echo=lambda _s: None,
    )
    assert not agent_calls
    agent_calls.clear()
    sweep_calls.clear()
    out_dir = tmp_path / "b"
    cfg2 = _ladder_cfg(out_dir, refix_per_rung=True)
    outcome = run_optimize(
        cfg2,
        runner=runner,
        judge2=FakeSecondJudge(),
        agent=CountingAgent(['{"action":"stop","reason":"x"}']),
        echo=lambda _s: None,
    )
    assert agent_calls
    assert sweep_calls
    slug_skill = out_dir / "out" / "rungs" / "claude-cheap-model" / "optimized" / "SKILL.md"
    assert slug_skill.is_file()
    assert outcome.report is not None
    cheap = next(
        m for m in outcome.report["ladder"]["models"] if m["model"] == "claude:cheap-model"
    )
    assert cheap["skill"] == "refixed"
