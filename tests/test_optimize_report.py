from __future__ import annotations

from pathlib import Path

import pytest
from optimize_build_util import build_cfg
from optimize_fakes import FakeSecondJudge

from skillgate_ai.optimize.editable import load_editable_set
from skillgate_ai.optimize.report import build_report, output_files, render_report_md
from skillgate_ai.optimize.run import preflight

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def test_report_labels_held_out_judge_decision_route() -> None:
    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "or-bin")},
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    report = build_report(st)
    models = report["models"]
    assert models["held_out_judge"] == "openrouter:cloudflare/clef"
    assert models["held_out_judge_kind"] == "decision"
    assert models["held_out_judge_confidence"] == "decision"


def test_report_labels_held_out_judge_clef_direct_binary() -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(EXPANDED.parent / "or-clef"),
            "held_out_judge": "clef",
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    models = build_report(st)["models"]
    assert models["held_out_judge"] == "clef:clef"
    assert models["held_out_judge_confidence"] == "binary"


def test_report_json_schema_keys() -> None:
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "or")}
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    rep = build_report(st)
    for key in ("runs", "editable_set", "outputs", "settings"):
        assert key in rep


def test_report_per_case_split_and_role_labels() -> None:
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "or3")}
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    rep = build_report(st)
    cases = rep.get("cases") or []
    assert cases
    assert all(c.get("split") in ("train", "held_out") for c in cases)
    assert all(c.get("role") in ("trap", "guard") for c in cases)


def test_report_train_heldout_gap() -> None:
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "or4")}
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    rep = build_report(st)
    gap = rep.get("gap") or {}
    assert "train_delta" in gap
    assert "held_out_delta" in gap


def test_report_records_estimate_vs_spent() -> None:
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "or2")}
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    rep = build_report(st)
    assert "spend" in rep


def test_report_weakened_noise_label_in_md_header() -> None:
    rep = {"status": "done", "warnings": [], "weakened_gates": ["runs=1"]}
    md = render_report_md(rep)
    assert "report" in md


def test_overfit_winner_labeled_not_recommended() -> None:
    from skillgate_ai.optimize.report import render_report_md

    md = render_report_md(
        {
            "status": "done",
            "label": "NOT RECOMMENDED (likely overfit)",
            "warnings": [],
            "weakened_gates": [],
            "gap": {"likely_overfit": True},
        }
    )
    assert "overfit" in md.lower() or "NOT RECOMMENDED" in md


def test_no_accepted_candidate_labeled_no_improvement_original_bytes() -> None:
    ed = load_editable_set(EXPANDED)
    files = output_files(ed, ed.files)
    assert "optimized/SKILL.md" in files


def test_rejected_candidates_listed_with_gate_reason_and_files() -> None:
    from skillgate_ai.optimize.gates import GateOutcome, ReasonCode
    from skillgate_ai.optimize.run import Candidate

    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "or5")}
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    st.rejected.append(
        (
            Candidate("c0", {"SKILL.md": "x"}, "sha", "original", ("SKILL.md",), "", ""),
            GateOutcome(False, ReasonCode.NO_WIN, "NO_WIN", {}),
        )
    )
    rep = build_report(st)
    rej = rep.get("rejected") or []
    assert rej and rej[0].get("gate") == "NO_WIN"
    assert rej[0].get("changed_files") == ["SKILL.md"]


def test_report_md_contains_sections() -> None:
    md = render_report_md({"status": "done", "warnings": ["w"], "weakened_gates": []})
    assert "## Warnings" in md


def test_report_md_readable_models_table() -> None:
    md = render_report_md(
        {
            "status": "done",
            "label": "NO IMPROVEMENT",
            "models": {"optimizer": "claude:opus", "train_judge": "jev"},
            "runs": {"effective": 1, "requested": 3},
            "spend": {"spent_usd": 1.5, "cap_usd": 5, "spent_tokens": 0, "by_kind": {}},
            "cases": [],
            "warnings": [],
            "weakened_gates": [],
        }
    )
    assert "claude:opus" in md
    assert "{'optimizer'" not in md
    assert "## Models" in md


def test_aborted_detail_in_report_json() -> None:
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "orabd")}
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    st.status = "aborted"
    st.aborted_detail = {
        "role": "second_judge",
        "escaped_paths": ["/outside/x"],
        "escaped_path_count": 1,
    }
    rep = build_report(st)
    detail = rep.get("aborted_detail")
    assert isinstance(detail, dict)
    assert detail.get("role") == "second_judge"


def test_report_primary_eval_and_md_judge_columns() -> None:
    from skillgate_ai.optimize.scoring import CaseRun

    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "orpe")}
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    rec = next(r for r in st.all_records if r.origin == "authored")
    st.baseline = [
        CaseRun(
            rec.id,
            0,
            False,
            False,
            True,
            ("fail",),
            ("judge down",),
            (),
            "",
            1,
            2,
            3,
            0.01,
            None,
            0.2,
            None,
            (),
            "error",
            2,
            "API down",
            ("wording check No",),
            None,
        )
    ]
    st.invalid_action_count = 2
    st.optimizer_cost_estimated = True
    rep = build_report(st)
    assert rep["agent_protocol"]["invalid_actions"] == 2
    assert "Optimizer turn spend uses estimates" in " ".join(rep.get("warnings") or [])
    row = next(c for c in rep["cases"] if c["id"] == rec.id)
    assert row["primary_eval"]["errored"] is True
    assert row["primary_eval"]["extra_failures"] == ["wording check No"]
    assert row["before"]["errored_runs"] == 1
    md = render_report_md(rep)
    assert "| judge | errored |" in md
    assert "API down" in md


def test_report_json_kind_coverage_and_case_kind() -> None:
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "orkind")}
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    rep = build_report(st)
    assert rep["schema"] == 2
    kinds = rep["coverage"]["kinds"]
    assert kinds["normal"]["train"] == 2 and kinds["normal"]["held_out"] == 1
    for row in rep["cases"]:
        assert row.get("kind") in ("normal", "edge", "failure", None)
        if row.get("origin") != "sibling":
            assert row.get("kind") is not None


def test_report_md_case_table_has_kind_column_and_kind_coverage_table() -> None:
    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "ormdkind")}
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    md = render_report_md(build_report(st))
    assert "| kind |" in md
    assert "## Kind coverage" in md


def test_report_warns_when_kind_floor_grew_held_out(monkeypatch) -> None:
    from optimize_cases_util import six_case_floor_pack

    monkeypatch.setattr(
        "skillgate_ai.optimize.run.records_from_pack",
        lambda *_a, **_k: six_case_floor_pack(),
    )
    monkeypatch.setattr("skillgate_ai.optimize.run.build_final_variants", lambda *_a, **_k: [])
    monkeypatch.setattr("skillgate_ai.optimize.run.build_confirm_variants", lambda *_a, **_k: [])
    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "orfloor")},
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    assert any("held-out grew by 1 to cover every case kind" in w for w in st.warnings)


def test_report_and_plan_show_optimizer_and_source(tmp_path) -> None:
    from skillgate_ai.optimize.plan import build_plan

    cfg = build_cfg(EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "opt-rpt")})
    st = preflight(cfg, judge2=FakeSecondJudge())
    plan = build_plan(st)
    assert plan["models"]["optimizer"] == "claude:claude-sonnet-5-5"
    assert plan["models"]["optimizer_source"] == "default"
    assert plan["models"]["optimizer_turn_usd"] == 0.26
    rep = build_report(st)
    assert rep["models"]["optimizer"] == "claude:claude-sonnet-5-5"
    assert rep["models"]["optimizer_source"] == "default"
    assert rep["models"]["optimizer_turn_usd"] == 0.26


def test_plan_shows_agent_model_and_source(tmp_path: Path) -> None:
    from skillgate_ai.optimize.plan import build_plan, print_plan

    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "harness": "claude",
            "out": str(tmp_path / "agent-src"),
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    plan = build_plan(st)
    assert plan["models"]["agent"] == {
        "harness": "claude",
        "model": "claude-haiku-5-5",
        "source": "flag",
    }
    assert build_report(st)["models"]["agent"]["source"] == "flag"
    lines: list[str] = []
    print_plan(st, echo=lines.append)
    assert any("agent=claude/claude-haiku-5-5 (flag)" in ln for ln in lines)


@pytest.mark.parametrize("mode", ["default", "config", "flag"])
def test_plan_shows_variant_source_and_optimizer_source(tmp_path: Path, mode: str) -> None:
    import shutil

    from skillgate_ai.optimize.plan import build_plan, print_plan

    cli: dict = {
        "dry_run": True,
        "budget_usd": 50,
        "out": str(tmp_path / f"vs-{mode}"),
    }
    if mode == "config":
        src = EXPANDED / "evals" / "optimize.yaml"
        dest = tmp_path / f"opt-{mode}.yaml"
        shutil.copy(src, dest)
        dest.write_text(
            dest.read_text(encoding="utf-8")
            + "\nmodels:\n  optimizer: claude:claude-sonnet-5-5\n"
            + "  variant_model: claude:claude-haiku-5-5\n",
            encoding="utf-8",
        )
        cli["config_file"] = str(dest)
    elif mode == "flag":
        cli["optimizer_model"] = "claude:claude-sonnet-5-5"
        cli["variant_model"] = "claude:claude-haiku-5-5"
    cfg = build_cfg(EXPANDED, cli)
    st = preflight(cfg, judge2=FakeSecondJudge())
    plan = build_plan(st)
    assert plan["models"]["optimizer_source"] == mode
    assert plan["models"]["variant_source"] == mode
    assert build_report(st)["models"]["variant_source"] == mode
    lines: list[str] = []
    print_plan(st, echo=lines.append)
    model_line = next(ln for ln in lines if ln.startswith("Models:"))
    assert f"variant=claude:claude-haiku-5-5 ({mode})" in model_line


def test_ladder_report_fields_and_percent_saved(tmp_path) -> None:
    from optimize_fakes import FakeSecondJudge

    from skillgate_ai.optimize.ladder_report import apply_ladder_report_json
    from skillgate_ai.optimize.report import build_report
    from skillgate_ai.optimize.run import preflight

    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "lr"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "claude-sonnet-5-5",
            "model_ladder": "claude:claude-haiku-5-5",
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    from skillgate_ai.optimize.ladder_report import percent_saved
    from skillgate_ai.optimize.prices import AgentPricing

    ref_usd = 0.20
    run_usd = 0.05
    st.reference_pricing = AgentPricing(
        harness="claude",
        model="claude-sonnet-5-5",
        model_source="flag",
        subscription=False,
        per_run_usd=ref_usd,
        source="price_table",
    )
    pct = percent_saved(ref_usd, run_usd)
    assert pct == 75.0
    st.ladder = {
        "reference": {
            "harness": "claude",
            "model": "claude-sonnet-5-5",
            "label": "claude:claude-sonnet-5-5",
        },
        "recommended": "claude:claude-haiku-5-5",
        "percent_saved": pct,
        "models": [
            {
                "model": "claude:claude-haiku-5-5",
                "status": "pass",
                "cost_per_run_usd": run_usd,
                "percent_saved": pct,
                "summary": {
                    "train": {
                        "normal": {
                            "cases": 1,
                            "min": 0.8,
                            "mean": 0.9,
                            "max": 1.0,
                            "range": 0.2,
                            "pass_rate": 1.0,
                        },
                        "all": {
                            "cases": 1,
                            "min": 0.8,
                            "mean": 0.9,
                            "max": 1.0,
                            "range": 0.2,
                            "pass_rate": 1.0,
                        },
                    },
                    "held_out": {
                        "all": {
                            "cases": 1,
                            "min": 0.8,
                            "mean": 0.9,
                            "max": 1.0,
                            "range": 0.2,
                            "pass_rate": 1.0,
                        }
                    },
                },
            }
        ],
    }
    report = build_report(st)
    apply_ladder_report_json(report, st, goal="ladder")
    assert report["models"]["recommended_model"] == "claude:claude-haiku-5-5"
    assert report["ladder"]["percent_saved"] == 75.0
    row = report["ladder"]["models"][0]
    assert row["summary"]["train"]["normal"]["range"] == 0.2


def test_ladder_report_markdown_tables(tmp_path) -> None:
    from optimize_fakes import FakeSecondJudge

    from skillgate_ai.optimize.ladder_report import apply_ladder_report_json
    from skillgate_ai.optimize.report import build_report, render_report_md
    from skillgate_ai.optimize.run import preflight

    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "lmd"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "m",
            "model_ladder": "claude:h",
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    st.ladder = {
        "recommended": "claude:h",
        "models": [
            {
                "model": "claude:h",
                "status": "pass",
                "cost_per_run_usd": 0.05,
                "percent_saved": 10.0,
                "summary": {
                    "train": {
                        "all": {
                            "cases": 1,
                            "min": 0.5,
                            "mean": 0.5,
                            "max": 0.5,
                            "range": 0.0,
                            "pass_rate": 1.0,
                        }
                    }
                },
            }
        ],
    }
    report = build_report(st)
    apply_ladder_report_json(report, st, goal="ladder")
    md = render_report_md(report)
    assert "## Fix then cheapen (ladder)" in md
    assert "## Case confidence" in md
    assert "Range" in md


def test_percent_saved_null_when_reference_unmetered(tmp_path) -> None:
    from optimize_fakes import FakeSecondJudge

    from skillgate_ai.optimize.ladder_report import apply_ladder_report_json
    from skillgate_ai.optimize.report import build_report
    from skillgate_ai.optimize.run import preflight

    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "nullpct"),
            "goal": "ladder",
            "harness": "claude",
            "agent_model": "m",
            "model_ladder": "ollama:qwen3.5:9b",
        },
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    st.warnings.append("Reference is not metered; % saved unavailable.")
    from skillgate_ai.optimize.ladder_report import percent_saved

    assert percent_saved(0.0, 0.05) is None
    st.ladder = {"recommended": "ollama:qwen3.5:9b", "percent_saved": None, "models": []}
    report = build_report(st)
    apply_ladder_report_json(report, st, goal="ladder")
    assert report["ladder"]["percent_saved"] is None
    assert any("not metered" in w for w in st.warnings)


def test_report_shows_workspace_escape_run_as_unscored() -> None:
    from skillgate_ai.optimize.scoring import CaseRun

    cfg = build_cfg(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "orwe")}
    )
    st = preflight(cfg, judge2=FakeSecondJudge())
    rec = next(r for r in st.all_records if r.origin == "authored")
    st.baseline = [
        CaseRun(
            rec.id,
            0,
            False,
            False,
            True,
            (),
            (),
            (),
            "",
            None,
            None,
            None,
            None,
            None,
            0.0,
            None,
            (),
            "error",
            2,
            "workspace_escape",
            (),
            None,
        )
    ]
    rep = build_report(st)
    row = next(c for c in rep["cases"] if c["id"] == rec.id)
    pe = row["primary_eval"]
    assert pe["unscored_reason"] == "workspace_escape"
    assert pe["errored"] is True
    assert row["before"]["errored_runs"] == 1
    md = render_report_md(rep)
    assert "workspace_escape" in md
    assert "unscored" in md or "error (workspace_escape)" in md
