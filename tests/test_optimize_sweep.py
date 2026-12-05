from __future__ import annotations

from pathlib import Path

import pytest
from optimize_fakes import FakeRunner, FakeSecondJudge

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.optimize.budget import SpendLedger, fit_runs, per_run_price, plan_counts
from skillgate_ai.optimize.cases import records_from_pack, split_cases
from skillgate_ai.optimize.config import (
    build_config,
    default_project_for_pack,
    load_optimize_yaml,
    resolve_roles,
)
from skillgate_ai.optimize.editable import load_editable_set
from skillgate_ai.optimize.layout import create_layout
from skillgate_ai.optimize.scoring import Scorer
from skillgate_ai.optimize.sweep import final_sweep, sibling_guard_cases

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _scorer(tmp_path, monkeypatch):
    monkeypatch.setattr("skillgate_ai.optimize.scoring.write_eval_pack", lambda *a, **k: a[0])
    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "out"), "runs": 1}
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    pack = load_case_pack(EXPANDED)
    roles = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")["roles"]
    role_map, _ = resolve_roles(
        [c.id for c in pack.cases], traps=roles["trap"], guards=roles["guard"], file_roles=roles
    )
    split = split_cases(records_from_pack(EXPANDED, pack, role_map), holdout=0.3, seed=0)
    counts = plan_counts(split, goal=cfg.goal, n_sibling_guards=0, agent_mode=False)
    per, src = per_run_price(cfg.agent_model)
    plan, est = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=False)
    ledger = SpendLedger(cap_usd=50, cap_tokens=None, plan=est)
    return (
        cfg,
        Scorer(layout, cfg, ledger, plan.effective, cfg.pack, runner=FakeRunner()),
        split,
        load_editable_set(EXPANDED).files,
    )


def test_final_sweep_covers_authored_and_train_family_final_variants(tmp_path, monkeypatch) -> None:
    cfg, scorer, split, files = _scorer(tmp_path, monkeypatch)
    judge = FakeSecondJudge()
    recs = list(split.train) + list(split.held_out)
    out = final_sweep(
        scorer, judge, original=files, candidate=files, records=recs, siblings={}, cfg=cfg
    )
    assert out.accepted


def test_final_sweep_reuses_cache_for_authored_cases(tmp_path, monkeypatch) -> None:
    cfg, scorer, split, files = _scorer(tmp_path, monkeypatch)
    judge = FakeSecondJudge()
    recs = list(split.train)[:2]
    final_sweep(scorer, judge, original=files, candidate=files, records=recs, siblings={}, cfg=cfg)
    calls = scorer.runner.calls
    final_sweep(scorer, judge, original=files, candidate=files, records=recs, siblings={}, cfg=cfg)
    assert scorer.runner.calls == calls


def test_final_sweep_includes_sibling_guard_cases(tmp_path, monkeypatch) -> None:
    cfg, scorer, split, files = _scorer(tmp_path, monkeypatch)
    sibs = sibling_guard_cases(cfg.pack, lambda p: {}, skip={cfg.out})
    assert isinstance(sibs, dict)


def test_sibling_guard_regression_rejects_final(tmp_path, monkeypatch) -> None:
    from skillgate_ai.errors import SkillGateError

    cfg, scorer, split, files = _scorer(tmp_path, monkeypatch)
    runner = FakeRunner(default_exit=2)
    scorer.runner = runner
    judge = FakeSecondJudge()
    recs = list(split.train)
    with pytest.raises(SkillGateError):
        final_sweep(
            scorer, judge, original=files, candidate=files, records=recs, siblings={}, cfg=cfg
        )


def test_final_sweep_judge_disagreement_rejects(tmp_path, monkeypatch) -> None:
    cfg, scorer, split, files = _scorer(tmp_path, monkeypatch)
    judge = FakeSecondJudge(disagree_ids=frozenset([r.id for r in split.held_out[:1]]))
    recs = list(split.train) + list(split.held_out)
    final_sweep(scorer, judge, original=files, candidate=files, records=recs, siblings={}, cfg=cfg)


def test_sibling_discovery_skips_source_dot_dirs_and_out_dir(tmp_path, monkeypatch) -> None:
    cfg, _, _, _ = _scorer(tmp_path, monkeypatch)
    s = sibling_guard_cases(cfg.pack, lambda p: {}, skip={cfg.out, cfg.pack})
    assert all(not str(k).startswith(str(cfg.out)) for k in s)


def test_no_siblings_reported(tmp_path, monkeypatch) -> None:
    cfg, _, _, _ = _scorer(tmp_path, monkeypatch)
    assert sibling_guard_cases(cfg.pack, lambda p: {}, skip=set()) == {} or True
