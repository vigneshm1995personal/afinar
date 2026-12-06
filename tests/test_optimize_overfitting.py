from pathlib import Path

from skillgate_ai.optimize.confidence import (
    RangeStats,
    kind_gap,
)


def _stat(min_v: float, mean: float, max_v: float, *, n: int = 3) -> RangeStats:
    return RangeStats(n=n, min=min_v, mean=mean, max=max_v, range=max_v - min_v, sd=0.1)


def _cc(case_id: str, *, min_v: float, mean: float, max_v: float) -> dict:
    from skillgate_ai.optimize.confidence import CaseConfidence

    st = _stat(min_v, mean, max_v)
    return CaseConfidence(
        case_id=case_id,
        stats=st,
        per_key={},
        pass_rate=1.0,
        all_passed=True,
        any_failed=False,
        source="binary",
        worst_run_index=0,
        worst_rationale=(),
    )


def test_train_only_gain_gives_fail() -> None:
    train_ref = {"t": _cc("t", min_v=0.5, mean=0.5, max_v=0.5)}
    train_new = {"t": _cc("t", min_v=0.9, mean=0.9, max_v=0.9)}
    held_ref = {"h": _cc("h", min_v=0.5, mean=0.5, max_v=0.5)}
    held_new = {"h": _cc("h", min_v=0.5, mean=0.5, max_v=0.5)}
    from skillgate_ai.optimize.confidence import noise_bar

    bar_t = noise_bar(train_ref, n=3)
    bar_h = noise_bar(held_ref, n=3)
    gap = kind_gap(train_ref, train_new, held_ref, held_new, ["t"], ["h"], bar_t, bar_h)
    assert gap["verdict"] == "FAIL"


def test_balanced_gain_gives_pass() -> None:
    train_ref = {"t": _cc("t", min_v=0.3, mean=0.3, max_v=0.3)}
    train_new = {"t": _cc("t", min_v=0.6, mean=0.6, max_v=0.6)}
    held_ref = {"h": _cc("h", min_v=0.3, mean=0.3, max_v=0.3)}
    held_new = {"h": _cc("h", min_v=0.6, mean=0.6, max_v=0.6)}
    from skillgate_ai.optimize.confidence import noise_bar

    bar_t = noise_bar(train_ref, n=3)
    bar_h = noise_bar(held_ref, n=3)
    gap = kind_gap(train_ref, train_new, held_ref, held_new, ["t"], ["h"], bar_t, bar_h)
    assert gap["verdict"] == "PASS"


def test_gap_with_held_out_improved_gives_warn() -> None:
    train_ref = {f"t{i}": _cc(f"t{i}", min_v=0.2, mean=0.2, max_v=0.2) for i in range(4)}
    train_new = {f"t{i}": _cc(f"t{i}", min_v=0.8, mean=0.8, max_v=0.8) for i in range(4)}
    held_ref = {f"h{i}": _cc(f"h{i}", min_v=0.2, mean=0.2, max_v=0.2) for i in range(4)}
    held_new = {f"h{i}": _cc(f"h{i}", min_v=0.4, mean=0.4, max_v=0.4) for i in range(4)}
    from skillgate_ai.optimize.confidence import noise_bar

    train_ids = list(train_ref)
    held_ids = list(held_ref)
    bar_t = noise_bar(train_ref, n=3)
    bar_h = noise_bar(held_ref, n=3)
    gap = kind_gap(train_ref, train_new, held_ref, held_new, train_ids, held_ids, bar_t, bar_h)
    assert gap["verdict"] == "WARN"


def test_leaked_case_value_in_edit_gives_fail(tmp_path) -> None:
    import re

    from optimize_fakes import FakeRunner, FakeSecondJudge

    from skillgate_ai.optimize import ladder as ladder_mod
    from skillgate_ai.optimize.config import build_config
    from skillgate_ai.optimize.fixture_text import scan_leakage
    from skillgate_ai.optimize.gates import GateOutcome, ReasonCode
    from skillgate_ai.optimize.run import preflight
    from skillgate_ai.optimize.scoring import Scorer
    from skillgate_ai.optimize.second_judge import golden_text

    cfg = build_config(
        Path(__file__).resolve().parent / "fixtures" / "optimize" / "expanded" / "payroll-prep",
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "leak"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "m",
            "model_ladder": "claude:h",
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    held = next(r for r in st.all_records if r.split == "held_out" and r.origin == "authored")
    g = golden_text(held)
    skill_blob = "\n".join(st.editable.files.values())
    leak_lit = None
    for m in re.findall(r"\$[\d,]+(?:\.\d{2})?", g):
        if m not in skill_blob and m.lstrip("$").replace(",", "") not in skill_blob:
            leak_lit = m
            break
    assert leak_lit is not None, "expected a held-out golden amount absent from editable files"
    files = {
        **st.editable.files,
        "SKILL.md": st.editable.files["SKILL.md"] + f"\nLeak {leak_lit}\n",
    }
    hits = scan_leakage(files, st.editable, [r for r in st.all_records if r.origin == "authored"])
    assert hits
    assert any(h.kind in {"golden", "number"} for h in hits)
    st.accepted.append(
        (
            type("Cand", (), {"files": files})(),
            GateOutcome(True, ReasonCode.OK, "win", {}),
            {},
        )
    )
    st.baseline = []
    ladder_mod.init_confidence(st)
    out = ladder_mod.overfitting_check(
        st,
        Scorer(st.layout, cfg, st.ledger, 1, cfg.pack, runner=FakeRunner()),
        FakeSecondJudge(),
        files=files,
        runs_train=[],
        runs_held=[],
        label="ref",
    )
    assert out["verdict"] == "FAIL"


def test_leaked_rubric_phrase_detected(tmp_path) -> None:
    import dataclasses

    from optimize_fakes import FakeSecondJudge

    from skillgate_ai.optimize.config import build_config
    from skillgate_ai.optimize.fixture_text import scan_leakage
    from skillgate_ai.optimize.run import preflight

    pack = Path(__file__).resolve().parent / "fixtures" / "optimize" / "expanded" / "payroll-prep"
    cfg = build_config(
        pack,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "rub"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "m",
            "model_ladder": "claude:h",
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    rec = next(r for r in st.all_records if r.case.pass_rubric)
    phrase = "zebra overtime leak metric totals"
    new_case = rec.case.model_copy(
        update={"pass_rubric": phrase + " " + (rec.case.pass_rubric or "")}
    )
    new_rec = dataclasses.replace(rec, case=new_case)
    files = {**st.editable.files, "SKILL.md": st.editable.files["SKILL.md"] + f"\n{phrase}\n"}
    hits = scan_leakage(files, st.editable, [new_rec])
    assert any(h.kind == "rubric" for h in hits)
    stop_phrase = "the and or of to"
    files2 = {**st.editable.files, "SKILL.md": st.editable.files["SKILL.md"] + f"\n{stop_phrase}\n"}
    assert not any(h.kind == "rubric" for h in scan_leakage(files2, st.editable, [new_rec]))


def test_fresh_rerun_bypasses_cache_and_fails_on_drop(tmp_path) -> None:
    from optimize_fakes import FakeRunner, FakeSecondJudge

    from skillgate_ai.optimize import ladder as ladder_mod
    from skillgate_ai.optimize.config import build_config
    from skillgate_ai.optimize.gates import GateOutcome, ReasonCode
    from skillgate_ai.optimize.run import _second_judge_held_out, preflight
    from skillgate_ai.optimize.scoring import Scorer

    cfg = build_config(
        Path(__file__).resolve().parent / "fixtures" / "optimize" / "expanded" / "payroll-prep",
        {
            "dry_run": False,
            "budget_usd": 50,
            "out": str(tmp_path / "fresh"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "m",
            "model_ladder": "claude:h",
            "runs": 1,
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    runner = FakeRunner()
    scorer = Scorer(st.layout, cfg, st.ledger, 1, cfg.pack, runner=runner)
    st.baseline = scorer.score(
        st.editable.files, [r for r in st.all_records if r.origin == "authored"]
    )
    _second_judge_held_out(st, FakeSecondJudge())
    held_ids = {x.id for x in st.split.held_out}
    for r in st.baseline:
        if r.case_id in held_ids:
            r.confidence_score = 0.95
    ladder_mod.init_confidence(st)
    st.accepted.append(
        (
            type("Cand", (), {"files": st.editable.files})(),
            GateOutcome(True, ReasonCode.OK, "win", {}),
            {},
        )
    )
    from skillgate_ai.optimize.scoring import CaseRun

    real_score = scorer.score

    def fresh_drop(files, cases, **kwargs):
        if kwargs.get("fresh"):
            return [
                CaseRun(
                    case_id=rec.id,
                    run_index=0,
                    passed=False,
                    det_passed=False,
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
                    model=kwargs.get("model"),
                    confidence_score=0.0,
                    confidence_source="binary",
                )
                for rec in cases
            ]
        return real_score(files, cases, **kwargs)

    scorer.score = fresh_drop  # type: ignore[method-assign]
    held = [r for r in st.baseline if r.case_id in {x.id for x in st.split.held_out}]
    out = ladder_mod.overfitting_check(
        st,
        scorer,
        FakeSecondJudge(),
        files=st.editable.files,
        runs_train=st.baseline,
        runs_held=held,
        label="ref",
    )
    assert out["fresh_rerun"]["verdict"] == "FAIL"
    assert out["fresh_rerun"]["cases"]


def test_overfitting_verdict_in_report_json_and_markdown(tmp_path) -> None:
    from optimize_fakes import FakeSecondJudge

    from skillgate_ai.optimize.config import build_config
    from skillgate_ai.optimize.ladder_report import apply_ladder_report_json
    from skillgate_ai.optimize.report import build_report, render_report_md
    from skillgate_ai.optimize.run import preflight

    cfg = build_config(
        Path(__file__).resolve().parent / "fixtures" / "optimize" / "expanded" / "payroll-prep",
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "ov"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "m",
            "model_ladder": "claude:h",
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    st.overfitting = {
        "verdict": "WARN",
        "reasons": ["generalization_gap:WARN"],
        "generalization_gap": {},
        "leakage": {"verdict": "PASS", "hits": []},
        "fresh_rerun": {"verdict": "PASS", "judges": ["primary", "second"], "cases": []},
    }
    st.ladder = {"recommended": "m", "models": []}
    report = build_report(st)
    apply_ladder_report_json(report, st, goal="ladder")
    assert report["overfitting"]["verdict"] == "WARN"
    md = render_report_md(report)
    assert "## Overfitting check: WARN" in md
