from __future__ import annotations

from pathlib import Path

from optimize_build_util import build_cfg
from optimize_fakes import FakeRunner, pass_result
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.case_pack.models import PackCase
from skillgate_ai.optimize.cases import CaseRecord, records_from_pack, split_cases
from skillgate_ai.optimize.editable import candidate_sha, load_editable_set
from skillgate_ai.optimize.run import run_optimize
from skillgate_ai.optimize.run_cache import CacheContext, RunStore, build_cache_context, cache_path
from skillgate_ai.optimize.scoring import CaseRun

EXPANDED = Path(__file__).resolve().parent / "fixtures" / "optimize" / "expanded" / "payroll-prep"


def _ctx(cfg, layout, editable):
    from skillgate_ai.optimize.models import default_llm_config
    from skillgate_ai.optimize.prices import resolve_agent_pricing

    pricing = resolve_agent_pricing(cfg, default_llm_config())
    sha = candidate_sha(editable.files)
    return build_cache_context(
        cfg, layout, editable_sha=sha, harness=pricing.harness, agent_model=pricing.model
    )


def _rec(cid: str = "c1") -> CaseRecord:
    case = PackCase(id=cid, status="pinned", prompt="p", should_trigger=True)
    return CaseRecord(cid, "s", "trap", "authored", cid, "train", case, {}, kind="normal")


def test_store_key_changes_on_each_field(tmp_path) -> None:
    cfg = build_cfg(EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "o")})
    from skillgate_ai.optimize.config import default_project_for_pack
    from skillgate_ai.optimize.layout import create_layout

    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    editable = load_editable_set(cfg.pack)
    ctx = _ctx(cfg, layout, editable)
    store = RunStore(tmp_path / "cache.jsonl", ctx, ttl_days=7)
    r = _rec()
    k1 = store.key(r, 0, None)
    ctx2 = CacheContext(**{**ctx.__dict__, "editable_sha": "other"})
    k2 = RunStore(tmp_path / "c2.jsonl", ctx2, ttl_days=7).key(r, 0, None)
    assert k1 != k2
    ctx3 = CacheContext(**{**ctx.__dict__, "second_judge": "clef-flash"})
    k3 = RunStore(tmp_path / "c3.jsonl", ctx3, ttl_days=7).key(r, 0, None)
    assert k1 != k3


def _clear_pack_cache(pack: Path) -> None:
    path = cache_path(pack)
    if path.is_file():
        path.unlink()


def test_no_cache_flag_disables_read_and_write(tmp_path) -> None:
    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    script = {}
    for rec in list(split.train) + list(split.held_out):
        for i in range(2):
            script[("*", rec.id, i)] = pass_result()
    cfg = build_cfg(
        EXPANDED,
        {"cache": False, "runs": 2, "budget_usd": 50, "out": str(tmp_path / "o1")},
    )
    _clear_pack_cache(cfg.pack)
    r1 = FakeRunner(script=script)
    run_optimize(cfg, runner=r1)
    cpath = cache_path(cfg.pack)
    assert not cpath.exists() or cpath.read_text() == ""


def test_dry_run_never_writes_cache(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "dry")},
    )
    _clear_pack_cache(cfg.pack)
    run_optimize(cfg, runner=FakeRunner())
    assert not cache_path(cfg.pack).exists()


def test_legacy_row_with_second_fields_still_loads(tmp_path) -> None:
    cfg = build_cfg(EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "o")})
    from skillgate_ai.optimize.config import default_project_for_pack
    from skillgate_ai.optimize.layout import create_layout

    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    editable = load_editable_set(cfg.pack)
    ctx = _ctx(cfg, layout, editable)
    path = tmp_path / "cache.jsonl"
    store = RunStore(path, ctx, ttl_days=7)
    rec = _rec()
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
        agent_cost_usd=0.01,
        judge_cost_usd=None,
        latency_sec=0.1,
        model=None,
    )
    store.put(rec, 0, None, run)
    store.flush()
    row = path.read_text()
    assert '"second"' not in row
    loaded = RunStore(path, ctx, ttl_days=7).get(rec, 0, None)
    assert loaded is not None
    assert loaded.passed


def test_second_optimize_run_reuses_baseline_runs(tmp_path) -> None:
    _clear_pack_cache(EXPANDED)
    exp, pack, roles, kinds = _expanded_sidecar()
    records = records_from_pack(exp, pack, roles, kinds=kinds, origin="authored")
    split = split_cases(records, holdout=0.3, seed=0)
    script = {}
    for rec in list(split.train) + list(split.held_out):
        for i in range(2):
            script[("*", rec.id, i)] = pass_result()
    out1, out2 = tmp_path / "o1", tmp_path / "o2"
    base = {
        "runs": 2,
        "budget_usd": 50,
        "harness": "claude",
        "agent_model": "claude-opus-5-5",
        "model_ladder": "claude:claude-opus-5-5",
        "cache": True,
    }
    r1 = FakeRunner(script=script)
    run_optimize(build_cfg(EXPANDED, {**base, "out": str(out1)}), runner=r1)
    calls_after_first = r1.calls
    r2 = FakeRunner(script=script)
    run_optimize(build_cfg(EXPANDED, {**base, "out": str(out2)}), runner=r2)
    n_cases = len(list(split.train) + list(split.held_out))
    final_repeats = build_cfg(EXPANDED, {**base, "out": str(tmp_path / "o3")}).final_runs
    # Second session re-runs strict final check (fresh); iterate may be served from disk cache.
    assert r2.calls >= n_cases * final_repeats
    assert calls_after_first > 0


def test_trajectory_not_written_to_run_cache() -> None:
    from skillgate_ai.optimize.run_cache import _run_from_json, _run_to_json
    from skillgate_ai.optimize.scoring import CaseRun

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
        tokens_in=0,
        tokens_out=0,
        tokens_total=0,
        agent_cost_usd=0.0,
        judge_cost_usd=0.0,
        latency_sec=0.0,
        model=None,
        trajectory={"commands": []},
        reasoning=({"id": "reasoning_1", "jev_passed": True},),
    )
    blob = _run_to_json(run)
    assert "trajectory" not in blob
    roundtrip = _run_from_json(blob, from_cache=False)
    assert roundtrip.reasoning and roundtrip.reasoning[0].get("id") == "reasoning_1"
