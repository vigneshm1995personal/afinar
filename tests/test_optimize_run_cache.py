from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from optimize_fakes import FakeRunner, FakeSecondJudge
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.case_pack.models import PackCase
from skillgate_ai.optimize.cases import CaseRecord, records_from_pack
from skillgate_ai.optimize.config import build_config
from skillgate_ai.optimize.run import run_optimize
from skillgate_ai.optimize.run_cache import (
    CacheContext,
    RunStore,
    held_out_judge_label,
)
from skillgate_ai.optimize.scoring import CaseRun
from skillgate_ai.optimize.second_judge import SecondVerdict

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _sample_rec(case_id: str = "c1") -> CaseRecord:
    case = PackCase(
        id=case_id,
        status="pinned",
        prompt="do thing",
        should_trigger=True,
    )
    return CaseRecord(
        id=case_id,
        skill="payroll-prep",
        role="trap",
        origin="authored",
        family=case_id,
        split="train",
        case=case,
        files={},
        kind="normal",
    )


def _ctx(**overrides: str) -> CacheContext:
    base = dict(
        skillgate_version="9.9.9",
        pack_sha="pack",
        editable_sha="edit",
        harness="claude",
        agent_model="m",
        train_judge="jev",
        held_out_judge="cursor-agent:grok",
    )
    base.update(overrides)
    return CacheContext(**base)


def _run(case_id: str = "c1", run_index: int = 0) -> CaseRun:
    return CaseRun(
        case_id=case_id,
        run_index=run_index,
        passed=True,
        det_passed=True,
        errored=False,
        failures=(),
        judge_reasons=(),
        outputs=(),
        transcript_tail="",
        tokens_in=1,
        tokens_out=1,
        tokens_total=2,
        agent_cost_usd=0.02,
        judge_cost_usd=None,
        latency_sec=0.1,
        model=None,
    )


def test_key_scores_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    store = RunStore(path, _ctx(), ttl_days=7)
    rec = _sample_rec()
    ks = ({"key": "correctness", "choice": "correct", "p": 0.9, "passed": True},)
    run = CaseRun(
        case_id="c1",
        run_index=0,
        passed=True,
        det_passed=True,
        errored=False,
        failures=(),
        judge_reasons=(),
        outputs=(),
        transcript_tail="",
        tokens_in=1,
        tokens_out=1,
        tokens_total=2,
        agent_cost_usd=0.02,
        judge_cost_usd=None,
        latency_sec=0.1,
        model=None,
        key_scores=ks,
        confidence_score=0.9,
        confidence_source="jev",
    )
    store.put(rec, 0, None, run)
    store.flush()
    got = RunStore(path, _ctx(), ttl_days=7).get(rec, 0, None)
    assert got is not None
    assert got.confidence_score == 0.9
    assert got.confidence_source == "jev"
    assert len(got.key_scores) == 1
    assert got.key_scores[0]["key"] == "correctness"


def test_store_roundtrip_with_second_verdict(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    store = RunStore(path, _ctx(), ttl_days=7)
    rec = _sample_rec()
    run = _run()
    store.put(rec, 0, None, run)
    run.second = SecondVerdict(True, "ok", False, 0.01, 10, False)
    store.flush()
    store2 = RunStore(path, _ctx(), ttl_days=7)
    got = store2.get(rec, 0, None)
    assert got is not None
    assert got.from_cache is True
    assert got.second is not None and got.second.passed is True
    assert store2.second_hits == 1


def test_store_second_dropped_when_held_out_judge_differs(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    store = RunStore(path, _ctx(), ttl_days=7)
    rec = _sample_rec()
    run = _run()
    run.second = SecondVerdict(True, "ok", False, 0.01, 10, False)
    store.put(rec, 0, None, run)
    store.flush()
    other = RunStore(path, _ctx(held_out_judge="cursor-agent:other"), ttl_days=7)
    got = other.get(rec, 0, None)
    assert got is not None
    assert got.second is None


def test_store_key_changes_on_each_field(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    rec = _sample_rec()
    base = RunStore(path, _ctx(), ttl_days=7)
    keys = {base.key(rec, 0, None)}
    variants = [
        _ctx(skillgate_version="8"),
        _ctx(pack_sha="p2"),
        _ctx(editable_sha="e2"),
        _ctx(harness="codex"),
        _ctx(agent_model="other"),
        _ctx(train_judge="other-j"),
    ]
    for v in variants:
        keys.add(RunStore(path, v, ttl_days=7).key(rec, 0, None))
    rec2 = _sample_rec("c2")
    keys.add(base.key(rec2, 0, None))
    keys.add(base.key(rec, 1, None))
    keys.add(base.key(rec, 0, "other-model"))
    rec_bytes = CaseRecord(
        id="c1",
        skill="payroll-prep",
        role="trap",
        origin="authored",
        family="c1",
        split="train",
        case=rec.case,
        files={"reference/x.txt": b"other"},
        kind="normal",
    )
    keys.add(base.key(rec_bytes, 0, None))
    assert len(keys) >= 9
    assert len(keys) == len(set(keys))


def test_store_ttl_expiry(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    store = RunStore(path, _ctx(), ttl_days=7, now=lambda: t0)
    rec = _sample_rec()
    store.put(rec, 0, None, _run())
    store.flush()
    later = RunStore(path, _ctx(), ttl_days=7, now=lambda: t0 + timedelta(days=8))
    assert later.get(rec, 0, None) is None
    assert later.flush() == 0


def test_store_skips_corrupt_lines(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    store = RunStore(path, _ctx(), ttl_days=7)
    rec = _sample_rec()
    store.put(rec, 0, None, _run())
    store.flush()
    path.write_text(path.read_text() + "not json\n", encoding="utf-8")
    store2 = RunStore(path, _ctx(), ttl_days=7)
    assert store2.get(rec, 0, None) is not None
    assert store2.hits == 1


def test_second_optimize_run_reuses_baseline_and_held_out_verdicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_file = tmp_path / "c.jsonl"
    monkeypatch.setattr("skillgate_ai.optimize.run_cache.cache_path", lambda _p: cache_file)

    base_cli = {
        "dry_run": False,
        "budget_usd": 50,
        "out": str(tmp_path / "out1"),
        "runs": 3,
        "candidate": str(HUMAN),
        "screen": False,
        "optimizer_model": "claude:claude-sonnet-5-5",
    }
    cfg = build_config(EXPANDED, {**base_cli, "out": str(tmp_path / "out1")})
    exp, pack, role_map, kinds = _expanded_sidecar()
    authored = records_from_pack(exp, pack, role_map, kinds=kinds, origin="authored")
    n_auth = len(authored)
    n_held = sum(1 for r in authored if r.split == "held_out")
    runner1 = FakeRunner()
    judge1 = FakeSecondJudge()
    out1 = run_optimize(cfg, runner=runner1, judge2=judge1, echo=lambda _s: None)
    calls1 = runner1.calls
    judge1_calls = judge1.calls
    agent1 = out1.report["spend"]["by_kind"]["agent_run"] if out1.report else 0.0

    cfg2 = build_config(EXPANDED, {**base_cli, "out": str(tmp_path / "out2")})
    runner2 = FakeRunner()
    judge2 = FakeSecondJudge()
    out2 = run_optimize(cfg2, runner=runner2, judge2=judge2, echo=lambda _s: None)
    n_runs = out1.report["runs"]["effective"] if out1.report else cfg.runs
    assert runner2.calls <= calls1 - n_auth * n_runs
    assert judge2.calls <= judge1_calls - n_held * n_runs
    assert out2.report is not None
    assert out2.report["cache"]["hits"] >= n_auth * n_runs
    spend2 = out2.report["spend"]["by_kind"]["agent_run"]
    assert spend2 < agent1


def test_no_cache_flag_disables_read_and_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_file = tmp_path / "c.jsonl"
    monkeypatch.setattr("skillgate_ai.optimize.run_cache.cache_path", lambda _p: cache_file)
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.win_gate",
        lambda *a, **k: __import__(
            "skillgate_ai.optimize.gates", fromlist=["GateOutcome", "ReasonCode"]
        ).GateOutcome(
            True,
            __import__("skillgate_ai.optimize.gates", fromlist=["ReasonCode"]).ReasonCode.OK,
            "w",
            {},
        ),
    )
    monkeypatch.setattr(
        "skillgate_ai.optimize.run.held_out_gate",
        lambda *a, **k: __import__(
            "skillgate_ai.optimize.gates", fromlist=["GateOutcome", "ReasonCode"]
        ).GateOutcome(
            True,
            __import__("skillgate_ai.optimize.gates", fromlist=["ReasonCode"]).ReasonCode.OK,
            "h",
            {},
        ),
    )
    monkeypatch.setattr(
        "skillgate_ai.optimize.sweep.final_sweep",
        lambda *a, **k: __import__(
            "skillgate_ai.optimize.gates", fromlist=["GateOutcome", "ReasonCode"]
        ).GateOutcome(
            True,
            __import__("skillgate_ai.optimize.gates", fromlist=["ReasonCode"]).ReasonCode.OK,
            "s",
            {},
        ),
    )
    cli = {
        "dry_run": False,
        "budget_usd": 50,
        "out": str(tmp_path / "out1"),
        "runs": 1,
        "candidate": str(HUMAN),
        "screen": False,
        "cache": False,
        "optimizer_model": "claude:claude-sonnet-5-5",
    }
    runner1 = FakeRunner()
    run_optimize(
        build_config(EXPANDED, cli),
        runner=runner1,
        judge2=FakeSecondJudge(),
        echo=lambda _s: None,
    )
    assert not cache_file.exists()
    runner2 = FakeRunner()
    run_optimize(
        build_config(EXPANDED, {**cli, "out": str(tmp_path / "out2")}),
        runner=runner2,
        judge2=FakeSecondJudge(),
        echo=lambda _s: None,
    )
    assert runner2.calls == runner1.calls


def test_dry_run_never_writes_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_file = tmp_path / "c.jsonl"
    monkeypatch.setattr("skillgate_ai.optimize.run_cache.cache_path", lambda _p: cache_file)
    cfg = build_config(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "dry"),
            "optimizer_model": "claude:claude-sonnet-5-5",
        },
    )
    run_optimize(cfg, runner=FakeRunner(), judge2=FakeSecondJudge(), echo=lambda _s: None)
    assert not cache_file.exists()


def _cfg_held_out(raw: str, tmp_path: Path):
    return build_config(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "o"),
            "held_out_judge": raw,
        },
    )


def test_held_out_judge_label_tracks_bank_identity(tmp_path: Path) -> None:
    or_clef = held_out_judge_label(_cfg_held_out("openrouter:cloudflare/clef", tmp_path / "or"))
    clef = held_out_judge_label(_cfg_held_out("clef", tmp_path))
    flash = held_out_judge_label(_cfg_held_out("clef-flash", tmp_path))
    grok = held_out_judge_label(_cfg_held_out("cursor-agent:grok-4.7-high", tmp_path / "g"))
    assert or_clef == "openrouter:cloudflare/clef"
    assert clef == "clef:clef"
    assert flash == "clef:clef-flash"
    assert grok == "cursor-agent:grok-4.7-high"
    assert len({or_clef, clef, flash, grok}) == 4


def test_store_second_dropped_when_bank_judge_model_differs(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    store = RunStore(path, _ctx(held_out_judge="clef:clef"), ttl_days=7)
    rec = _sample_rec()
    run = _run()
    run.second = SecondVerdict(True, "ok", False, 0.01, 10, False)
    store.put(rec, 0, None, run)
    store.flush()
    other = RunStore(path, _ctx(held_out_judge="clef:clef-flash"), ttl_days=7)
    got = other.get(rec, 0, None)
    assert got is not None
    assert got.second is None


def test_second_roundtrip_keeps_confidence() -> None:
    from skillgate_ai.optimize.run_cache import _second_from_json, _second_to_json

    original = SecondVerdict(True, "ok", False, 0.001, 10, False, 0.9, "jev")
    assert _second_from_json(_second_to_json(original)) == original


def test_second_from_json_legacy_row_defaults_binary() -> None:
    from skillgate_ai.optimize.run_cache import _second_from_json

    row = {
        "passed": True,
        "reason": "ok",
        "errored": False,
        "usd": 0.0,
        "tokens": 0,
        "estimated": False,
    }
    v = _second_from_json(row)
    assert v is not None
    assert v.confidence is None
    assert v.confidence_source == "binary"
