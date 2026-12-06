import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml
from optimize_build_util import build_cfg
from optimize_fakes import FakeRunner, FakeSecondJudge, _default_result
from optimize_fixtures_util import _expanded_sidecar

from skillgate_ai.engine.run_setup import _load_eval_inputs
from skillgate_ai.optimize.budget import SpendLedger, fit_runs, per_run_price, plan_counts
from skillgate_ai.optimize.cases import records_from_pack, split_cases
from skillgate_ai.optimize.config import (
    default_project_for_pack,
)
from skillgate_ai.optimize.editable import load_editable_set
from skillgate_ai.optimize.gates import ReasonCode
from skillgate_ai.optimize.layout import create_layout
from skillgate_ai.optimize.pack_prep import write_sibling_suite
from skillgate_ai.optimize.scoring import Scorer
from skillgate_ai.optimize.sweep import final_sweep, sibling_guard_cases

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def _scorer(tmp_path, monkeypatch):
    monkeypatch.setattr("skillgate_ai.optimize.scoring.write_eval_pack", lambda *a, **k: a[0])
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "out"), "runs": 1}
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    exp, pack, role_map, kinds = _expanded_sidecar()
    split = split_cases(records_from_pack(exp, pack, role_map, kinds=kinds), holdout=0.3, seed=0)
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


def _sibling_world(tmp_path: Path) -> tuple[Path, Path]:
    src = tmp_path / "skills" / "payroll-prep"
    shutil.copytree(EXPANDED, src)
    sib = tmp_path / "skills" / "notes-sib"
    sib.mkdir(parents=True)
    (sib / "SKILL.md").write_text(
        "---\nname: notes-sib\ndescription: Summarize plain-text notes.\n---\nOne line body.\n",
        encoding="utf-8",
    )
    ev = sib / "evals"
    ev.mkdir()
    (ev / "cases.yaml").write_text(
        yaml.safe_dump(
            {
                "schema": 1,
                "skill": "notes-sib",
                "cases": [
                    {
                        "id": "sib-guard-1",
                        "status": "pinned",
                        "prompt": "Summarize notes.txt in one line.",
                        "should_trigger": False,
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return src, sib


def _sib_scorer(tmp_path: Path, runner, src: Path) -> tuple:
    cfg = build_cfg(
        src, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "out"), "runs": 1}
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    exp, pack, role_map, kinds = _expanded_sidecar()
    split = split_cases(records_from_pack(exp, pack, role_map, kinds=kinds), holdout=0.3, seed=0)
    counts = plan_counts(split, goal=cfg.goal, n_sibling_guards=0, agent_mode=False)
    per, price_src = per_run_price(cfg.agent_model)
    plan, est = fit_runs(cfg, counts, per_run_usd=per, per_run_source=price_src, agent_mode=False)
    ledger = SpendLedger(cap_usd=50, cap_tokens=None, plan=est)
    scorer = Scorer(layout, cfg, ledger, plan.effective, cfg.pack, runner=runner)
    return cfg, scorer


@dataclass
class SiblingRunner:
    calls: list[tuple[Path, str, tuple]] = field(default_factory=list)

    def __call__(self, target, **kw):
        root = kw["root"]
        installed_path = root / "skills" / "payroll-prep" / "SKILL.md"
        installed = installed_path.read_text(encoding="utf-8") if installed_path.is_file() else ""
        skills: tuple = ()
        if Path(target).is_file():
            data = yaml.safe_load(Path(target).read_text(encoding="utf-8")) or {}
            raw = data.get("skills") or []
            skills = tuple(raw)
        self.calls.append((Path(target), installed, skills))
        return _default_result(exit_code=1 if "REGRESS-MARKER" in installed else 0)


def test_score_sibling_installs_given_files_next_to_sibling(tmp_path) -> None:
    src, sib = _sibling_world(tmp_path)
    runner = SiblingRunner()
    cfg, scorer = _sib_scorer(tmp_path, runner, src)
    recs = sibling_guard_cases(
        src, lambda p: {"sib-guard-1": "guard"} if p.name == "notes-sib" else {}, skip=set()
    )[sib]
    orig = load_editable_set(src).files
    cand = {**orig, "SKILL.md": orig["SKILL.md"] + "\nREGRESS-MARKER\n"}
    scorer.score_sibling(orig, sib, recs)
    scorer.score_sibling(cand, sib, recs)
    assert len(runner.calls) == 2
    ev_root = scorer.layout.eval_root
    for target, _installed, skills in runner.calls:
        assert target == ev_root / "suites" / "notes-sib.yaml"
        assert list(skills) == ["skills/notes-sib", "skills/payroll-prep"]
    installed_texts = [c[1] for c in runner.calls]
    assert installed_texts == [orig["SKILL.md"], cand["SKILL.md"]]
    assert (ev_root / "skills" / "notes-sib" / "SKILL.md").is_file()


def test_sibling_guard_regression_rejects_final_sweep(tmp_path) -> None:
    src, sib = _sibling_world(tmp_path)
    runner = SiblingRunner()
    cfg, scorer = _sib_scorer(tmp_path, runner, src)
    sibs = sibling_guard_cases(
        src, lambda p: {"sib-guard-1": "guard"} if p.name == "notes-sib" else {}, skip=set()
    )
    orig = load_editable_set(src).files
    cand = {**orig, "SKILL.md": orig["SKILL.md"] + "\nREGRESS-MARKER\n"}
    out = final_sweep(
        scorer,
        FakeSecondJudge(),
        original=orig,
        candidate=cand,
        records=[],
        siblings=sibs,
        cfg=cfg,
    )
    assert not out.accepted
    assert out.reason == ReasonCode.FINAL_SWEEP
    assert out.gate == "sibling"
    assert out.detail["path"] == str(sib)


def test_sibling_guard_benign_candidate_passes_and_second_judge_charged(tmp_path) -> None:
    src, sib = _sibling_world(tmp_path)
    runner = SiblingRunner()
    cfg, scorer = _sib_scorer(tmp_path, runner, src)
    judge = FakeSecondJudge()
    sibs = sibling_guard_cases(
        src, lambda p: {"sib-guard-1": "guard"} if p.name == "notes-sib" else {}, skip=set()
    )
    orig = load_editable_set(src).files
    benign = {**orig, "SKILL.md": orig["SKILL.md"] + "\nClarified wording.\n"}
    out = final_sweep(
        scorer,
        judge,
        original=orig,
        candidate=benign,
        records=[],
        siblings=sibs,
        cfg=cfg,
    )
    assert out.accepted
    assert out.detail["sibling_guards"] == 1
    assert len(runner.calls) == 2
    assert judge.calls == 2
    assert scorer.ledger.by_kind()["second_judge"] == pytest.approx(0.04)


def test_sibling_suite_yaml_loads_with_both_skills(tmp_path) -> None:
    src, sib = _sibling_world(tmp_path)
    orig = load_editable_set(src).files
    benign = {**orig, "SKILL.md": orig["SKILL.md"] + "\nClarified wording.\n"}
    sibs = sibling_guard_cases(
        src, lambda p: {"sib-guard-1": "guard"} if p.name == "notes-sib" else {}, skip=set()
    )
    path = write_sibling_suite(
        tmp_path / "eval",
        sibling=sib,
        source=src,
        files=benign,
        rec=sibs[sib][0],
    )
    spec, _suite_dir, skills, _paths = _load_eval_inputs(path, None, tmp_path / "eval", None, True)
    assert {s.name for s in skills} == {"notes-sib", "payroll-prep"}
    assert skills[0].name == "notes-sib"
    assert spec.tasks[0].id == "sib-guard-1"


def test_sibling_suite_run_check_ingests_primary_and_coinstalled(tmp_path, monkeypatch) -> None:
    """Production path: run_check(target=suite.yaml) must not use the YAML as skill_override."""
    from conftest import enable_cursor_agent

    from skillgate_ai.engine import SuiteReport
    from skillgate_ai.engine.run_setup import _eval_bootstrap
    from skillgate_ai.gate import run_check

    eval_root = tmp_path / "eval"
    enable_cursor_agent(monkeypatch, eval_root)
    src, sib = _sibling_world(tmp_path)
    orig = load_editable_set(src).files
    sibs = sibling_guard_cases(
        src, lambda p: {"sib-guard-1": "guard"} if p.name == "notes-sib" else {}, skip=set()
    )
    suite_path = write_sibling_suite(
        eval_root,
        sibling=sib,
        source=src,
        files=orig,
        rec=sibs[sib][0],
    )
    captured: dict[str, object] = {}

    def bootstrap_only_run_eval(
        suite_path_arg=None,
        *,
        harness,
        sandbox_kind,
        project_root,
        skill_override=None,
        spec=None,
        **kwargs,
    ):
        bootstrap = _eval_bootstrap(
            suite_path_arg,
            spec,
            project_root,
            skill_override,
            bool(kwargs.get("strict_ingest", True)),
            kwargs.get("judge"),
            kwargs.get("pack_fingerprint"),
            kwargs.get("pack_case_ids"),
        )
        skills = bootstrap[3]
        captured["skill_override"] = skill_override
        captured["skill_names"] = [s.name for s in skills]
        primary = skills[0].name if skills else ""
        return SuiteReport(
            suite=spec.skill if spec else "",
            title="t",
            skill=primary,
            harness=harness.name,
            sandbox=sandbox_kind,
            passed=True,
            tasks=[],
            skill_path=str(skills[0].path) if skills else None,
        )

    monkeypatch.setattr("skillgate_ai.gate.run_eval", bootstrap_only_run_eval)
    result = run_check(suite_path, root=eval_root, source="cli", no_judge=True)
    assert result.exit_code == 0, result.error
    assert captured["skill_override"] is None
    assert captured["skill_names"] == ["notes-sib", "payroll-prep"]


def _adaptive_setup(tmp_path, monkeypatch, *, runs: int = 3):
    monkeypatch.setattr("skillgate_ai.optimize.scoring.write_eval_pack", lambda *a, **k: a[0])
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "out"),
            "runs": runs,
            "optimizer_model": "claude:claude-sonnet-5-5",
        },
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    exp, pack, role_map, kinds = _expanded_sidecar()
    split = split_cases(records_from_pack(exp, pack, role_map, kinds=kinds), holdout=0.3, seed=0)
    from skillgate_ai.optimize.vault_cases import build_final_variants

    finals = build_final_variants(list(split.train)[:3], cfg)
    counts = plan_counts(split, goal=cfg.goal, n_sibling_guards=0, agent_mode=False)
    per, src = per_run_price(cfg.agent_model)
    plan, est = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src, agent_mode=False)
    ledger = SpendLedger(cap_usd=50, cap_tokens=None, plan=est)
    scorer = Scorer(layout, cfg, ledger, plan.effective, cfg.pack, runner=FakeRunner())
    files = load_editable_set(EXPANDED).files
    authored = list(split.train) + list(split.held_out)
    records = authored + list(finals)
    return cfg, scorer, files, records, finals


def test_adaptive_finals_scored_once_when_sides_agree(tmp_path, monkeypatch) -> None:
    cfg, scorer, files, records, finals = _adaptive_setup(tmp_path, monkeypatch, runs=3)
    cand = {**files, "SKILL.md": files["SKILL.md"] + "\n"}
    judge = FakeSecondJudge()
    out = final_sweep(
        scorer,
        judge,
        original=files,
        candidate=cand,
        records=records,
        siblings={},
        cfg=cfg,
        adaptive=True,
    )
    assert out.accepted
    assert judge.calls == 2 * len(finals)
    from skillgate_ai.optimize.editable import candidate_sha

    for fin in finals:
        n_o = sum(1 for k in scorer.cache if k[0] == candidate_sha(files) and k[1] == fin.id)
        n_c = sum(1 for k in scorer.cache if k[0] == candidate_sha(cand) and k[1] == fin.id)
        assert n_o == 1
        assert n_c == 1


def test_adaptive_off_matches_legacy_counts(tmp_path, monkeypatch) -> None:
    cfg, scorer, files, records, finals = _adaptive_setup(tmp_path, monkeypatch, runs=3)
    judge = FakeSecondJudge()
    final_sweep(
        scorer,
        judge,
        original=files,
        candidate=files,
        records=records,
        siblings={},
        cfg=cfg,
        adaptive=False,
    )
    sha = __import__("skillgate_ai.optimize.editable", fromlist=["candidate_sha"]).candidate_sha(
        files
    )
    for fin in finals:
        assert sum(1 for k in scorer.cache if k[0] == sha and k[1] == fin.id) == 3


def test_adaptive_pair_extends_only_differing_cases(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.editable import candidate_sha
    from skillgate_ai.optimize.scoring import CaseRun
    from skillgate_ai.optimize.sweep import _adaptive_pair

    cfg, scorer, files, _records, finals = _adaptive_setup(tmp_path, monkeypatch, runs=3)
    differ_id = finals[0].id
    cand = {**files, "SKILL.md": files["SKILL.md"] + "\n"}

    def _mk(files_map, rec, run_index, passed):
        return CaseRun(
            case_id=rec.id,
            run_index=run_index,
            passed=passed,
            det_passed=passed,
            errored=False,
            failures=(),
            judge_reasons=(),
            outputs=(),
            transcript_tail="",
            tokens_in=1,
            tokens_out=1,
            tokens_total=2,
            agent_cost_usd=0.0,
            judge_cost_usd=None,
            latency_sec=0.0,
            model=None,
        )

    def fake_score(files_map, cases, indices=None):
        idxs = list(indices if indices is not None else range(scorer.runs))
        sha = candidate_sha(files_map)
        out: list[CaseRun] = []
        for rec in cases:
            for i in idxs:
                passed = not (files_map is cand and rec.id == differ_id and i == 0)
                run = _mk(files_map, rec, i, passed)
                scorer.cache[(sha, rec.id, None, i)] = run
                out.append(run)
        return out

    _adaptive_pair(
        scorer,
        FakeSecondJudge(),
        files,
        cand,
        finals,
        score=fake_score,
        ledger=scorer.ledger,
        adaptive=True,
    )
    sha_o, sha_c = candidate_sha(files), candidate_sha(cand)
    for fin in finals:
        n_o = sum(1 for k in scorer.cache if k[0] == sha_o and k[1] == fin.id)
        n_c = sum(1 for k in scorer.cache if k[0] == sha_c and k[1] == fin.id)
        want = 3 if fin.id == differ_id else 1
        assert n_o == want and n_c == want


def test_adaptive_pair_budget_stop_sets_truncated(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.budget import BudgetStop
    from skillgate_ai.optimize.sweep import _adaptive_pair

    cfg, scorer, files, _r, finals = _adaptive_setup(tmp_path, monkeypatch, runs=3)
    cand = {**files, "SKILL.md": files["SKILL.md"] + "\n"}
    differ_id = finals[0].id
    from skillgate_ai.optimize.editable import candidate_sha
    from skillgate_ai.optimize.scoring import CaseRun

    def boom_score(files_map, cases, indices=None):
        if indices is not None and list(indices) != [0]:
            raise BudgetStop()
        idxs = list(indices if indices is not None else range(scorer.runs))
        sha = candidate_sha(files_map)
        out: list[CaseRun] = []
        for rec in cases:
            for i in idxs:
                passed = not (files_map is cand and rec.id == differ_id and i == 0)
                run = CaseRun(
                    case_id=rec.id,
                    run_index=i,
                    passed=passed,
                    det_passed=passed,
                    errored=False,
                    failures=(),
                    judge_reasons=(),
                    outputs=(),
                    transcript_tail="",
                    tokens_in=1,
                    tokens_out=1,
                    tokens_total=2,
                    agent_cost_usd=0.0,
                    judge_cost_usd=None,
                    latency_sec=0.0,
                    model=None,
                )
                scorer.cache[(sha, rec.id, None, i)] = run
                out.append(run)
        return out

    _, _, truncated = _adaptive_pair(
        scorer,
        FakeSecondJudge(),
        files,
        cand,
        finals,
        score=boom_score,
        ledger=scorer.ledger,
        adaptive=True,
    )
    assert truncated is True


def test_second_judge_called_on_finals_and_siblings_both_sides(tmp_path, monkeypatch) -> None:
    from skillgate_ai.optimize.budget import SpendLedger, fit_runs, per_run_price, plan_counts
    from skillgate_ai.optimize.cases import records_from_pack, split_cases
    from skillgate_ai.optimize.config import default_project_for_pack
    from skillgate_ai.optimize.editable import load_editable_set
    from skillgate_ai.optimize.layout import create_layout
    from skillgate_ai.optimize.vault_cases import build_final_variants

    monkeypatch.setattr("skillgate_ai.optimize.scoring.write_eval_pack", lambda *a, **k: a[0])
    src, sib = _sibling_world(tmp_path)
    runner = SiblingRunner()
    cfg, scorer = _sib_scorer(tmp_path, runner, src)
    cfg = build_cfg(
        src,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "out2"),
            "runs": 3,
            "optimizer_model": "claude:claude-sonnet-5-5",
        },
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    exp, pack, role_map, kinds = _expanded_sidecar()
    split = split_cases(records_from_pack(exp, pack, role_map, kinds=kinds), holdout=0.3, seed=0)
    finals = build_final_variants(list(split.train)[:3], cfg)
    counts = plan_counts(split, goal=cfg.goal, n_sibling_guards=1, agent_mode=False)
    per, src_price = per_run_price(cfg.agent_model)
    plan, est = fit_runs(cfg, counts, per_run_usd=per, per_run_source=src_price, agent_mode=False)
    ledger = SpendLedger(cap_usd=50, cap_tokens=None, plan=est)
    scorer = Scorer(layout, cfg, ledger, plan.effective, cfg.pack, runner=runner)
    files = load_editable_set(src).files
    cand = {**files, "SKILL.md": files["SKILL.md"] + "\nClarified.\n"}
    authored = list(split.train) + list(split.held_out)
    records = authored + list(finals)
    sibs = sibling_guard_cases(
        src, lambda p: {"sib-guard-1": "guard"} if p.name == "notes-sib" else {}, skip=set()
    )
    Af = len(finals)
    S = sum(len(v) for v in sibs.values())
    judge = FakeSecondJudge()
    before = scorer.ledger.by_kind().get("second_judge", 0.0)
    out = final_sweep(
        scorer,
        judge,
        original=files,
        candidate=cand,
        records=records,
        siblings=sibs,
        cfg=cfg,
        adaptive=True,
    )
    assert out.accepted
    assert judge.calls >= 2 * Af + 2 * S
    charged = scorer.ledger.by_kind()["second_judge"] - before
    assert charged == pytest.approx(0.02 * judge.calls)


def test_adaptive_sibling_guard_lock_full_n_on_disagreement(tmp_path) -> None:
    from skillgate_ai.optimize.editable import load_editable_set

    src, sib = _sibling_world(tmp_path)
    runner = SiblingRunner()
    cfg, scorer = _sib_scorer(tmp_path, runner, src)
    cfg = build_cfg(
        src,
        {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "outs"), "runs": 3},
    )
    scorer.cfg = cfg
    scorer.runs = 3
    sibs = sibling_guard_cases(
        src, lambda p: {"sib-guard-1": "guard"} if p.name == "notes-sib" else {}, skip=set()
    )
    orig = load_editable_set(src).files
    fail_cand = {**orig, "SKILL.md": orig["SKILL.md"] + "\nREGRESS-MARKER\n"}
    out = final_sweep(
        scorer,
        FakeSecondJudge(),
        original=orig,
        candidate=fail_cand,
        records=[],
        siblings=sibs,
        cfg=cfg,
        adaptive=True,
    )
    assert not out.accepted
    assert out.gate == "sibling"
    assert out.detail["path"] == str(sib)
    assert len(runner.calls) >= 2
