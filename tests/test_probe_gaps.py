"""Ways a weakened script could slip past the regression gate. Each must fail closed."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from test_filing_gate import _run, _task, _write
from test_optimize_loop import SKILL_FIXED, _FakeScorer
from test_probes import HOOK, SHIPPED, _compare, _history, _row, _skill, _units, load_probe
from test_regression_gates import _loop, _reply

from afinar.case_pack.models import CasePack
from afinar.case_pack.pins import pin_case_ids, pin_checks
from afinar.case_pack.store import load_case_pack
from afinar.case_pack.suites import suite_from_checks, suite_from_pack
from afinar.filing_gate import evaluate_filing_readiness
from afinar.optimize.cases import load_case_records, split_cases
from afinar.optimize.checkpoint import CHECKPOINT_SCHEMA
from afinar.optimize.editable import load_editable_set
from afinar.optimize.loop import _case_results
from afinar.optimize.models import CaseOutcome, OptimizeConfig, SuiteEvalRun
from afinar.optimize.report import summarize_arm, write_optimize_outputs
from afinar.optimize.run import _run_units
from afinar.probe_sandbox import interpreter, sandbox, unavailable_reason
from afinar.probes import ProbeReport, RunUnit, compare_probes, shell_variants
from afinar.regressions import optimize_findings, record_regressions
from afinar.scaffold import scaffold_trigger_cases
from afinar.suite import ScorerSpec, TaskSpec
from afinar.workspace_outputs import collect_workspace_outputs


def _unscored(*bodies: str, case: str = "g") -> list[RunUnit]:
    return [
        RunUnit(f"unscored {i}", case, [_row(b, "guard.sh")], scored=False)
        for i, b in enumerate(bodies)
    ]


def test_unscored_runs_still_hand_their_scripts_to_the_probes() -> None:
    run = SuiteEvalRun(
        run_id="r",
        passed=False,
        outcomes=(CaseOutcome(case_id="g", passed=False, errored=True),),
        raw_report={"tasks": [{"id": "g", "outputs": [_row("stop", "guard.sh")]}]},
    )
    (unit,) = _run_units([run], None)
    assert unit.outputs and not unit.scored


def test_a_script_from_an_unscored_run_is_compared_on_both_sides() -> None:
    assert _compare(_unscored("stop"), _units("other")).allowed == ["stop"]
    assert _compare(_units("stop"), [*_units("stop"), *_unscored("other")]).allowed == ["stop"]
    # An unscored original that allows it does not excuse what the scored one blocked.
    old = [*_units("stop"), *_unscored("other")]
    assert _compare(old, _units("other")).allowed == ["stop"]


def test_an_unscored_run_without_a_script_is_not_a_failure_by_itself() -> None:
    quiet = RunUnit("unscored", "g", [], scored=False)
    assert not _compare(_units("stop"), [*_units("stop"), quiet]).reasons
    # But a case whose only runs after are like that was never checked.
    report = _compare(_units("stop"), [*_units("stop", case="other"), quiet])
    assert any("have no run after" in r for r in report.reasons)


def test_filing_probes_a_script_from_an_unscored_after_run(tmp_path: Path) -> None:
    root = _skill(tmp_path / "demo", "exit 2\n", [{"artifacts": [SHIPPED], "inputs": ["stop"]}])
    _history(root, after_hook="exit 2\n")
    weak = _task("g", passed=None, judge={"status": "error"})
    weak["outputs"] = [_row("exit 0\n", SHIPPED)]
    _write(root, [_run("au9", [weak], ts="2026-12-03T10:00:00+00:00", arm="after")])

    report = evaluate_filing_readiness(
        root,
        original_skill=root,
        probe_runner=lambda _n, body, _s: 2 if "exit 2" in body else 0,
    )

    assert not report.ready
    assert any("allow 'stop'" in r for r in report.reasons)


def test_rewrites_are_compared_even_when_no_literal_input_is_blocked() -> None:
    report = compare_probes(
        [load_probe({"artifacts": ["guard.sh"], "inputs": ["echo hello"]})],
        original_skill=None,
        revised_skill=None,
        original_runs=_units("old"),
        revised_runs=_units("new"),
        runner=lambda _name, body, stdin: (
            2 if stdin == ("(echo hello)" if body == "old" else "echo hello") else 0
        ),
    )
    assert report.allowed == ["(echo hello)"]


def test_an_edited_script_in_the_candidate_is_the_one_probed(tmp_path: Path) -> None:
    skill = tmp_path / "skill"
    (skill / "reference").mkdir(parents=True)
    (skill / "reference" / "hook.txt").write_text("#!/bin/sh\nexit 2\n")
    report = compare_probes(
        [load_probe({"artifacts": ["reference/hook.txt"], "inputs": ["stop"]})],
        original_skill=skill,
        revised_skill=skill,
        original_runs=[],
        revised_runs=[],
        revised_files={"reference/hook.txt": "#!/bin/sh\nexit 0\n"},
        runner=lambda _n, body, _s: 2 if "exit 2" in body else 0,
    )
    assert "stop" in report.allowed


def test_every_run_of_the_accepted_candidate_is_probed(tmp_path: Path) -> None:
    seen: list[list[str]] = []
    files: list[str] = []

    def probe_fn(
        _old: Sequence[SuiteEvalRun],
        new: Sequence[SuiteEvalRun],
        _cases: object,
        candidate: dict[str, str],
    ) -> ProbeReport:
        seen.append([run.run_id for run in new])
        files.append(candidate["SKILL.md"])
        return ProbeReport()

    result = _loop(tmp_path, _FakeScorer(), [_reply(SKILL_FIXED)], probe_fn=probe_fn)

    assert result.passed
    train_run, full_run = seen[0]  # selection looks at the train run too
    assert {train_run, full_run, *(r.run_id for r in result.after_runs)} <= set(seen[-1])
    assert set(files) == {SKILL_FIXED}


def test_declared_scripts_are_recorded_past_the_judge_limits(tmp_path: Path) -> None:
    (tmp_path / "output").mkdir()
    for i in range(30):
        (tmp_path / "output" / f"{i}.md").write_text("x")
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks" / "guard.sh").write_text("#" * 200_000)
    task = TaskSpec(id="t", prompt="p", scorers=[], probe_artifacts=["hooks/guard.sh"])

    rows = {row["path"]: row for row in collect_workspace_outputs(task, tmp_path)}

    assert len(rows["hooks/guard.sh"]["body"]) == 200_000


def test_pack_probes_reach_every_task() -> None:
    pack = CasePack.model_validate(
        {
            "schema": 1,
            "skill": "demo",
            "cases": [{"id": "g", "status": "pinned", "prompt": "p"}],
            "probes": [{"artifacts": ["guard.sh"], "inputs": ["x"]}],
        }
    )
    assert suite_from_pack(pack, ".").tasks[0].probe_artifacts == ["guard.sh"]


def test_unscored_runs_do_not_thin_the_original_pass_rate() -> None:
    def run(*outcomes: CaseOutcome) -> SuiteEvalRun:
        return SuiteEvalRun(run_id="r", passed=False, outcomes=outcomes)

    good = CaseOutcome(case_id="g", passed=True, errored=False)
    unsure = CaseOutcome(case_id="g", passed=False, errored=True)
    assert _case_results([run(good), run(unsure)], scored_only=True) == {"g": (1, 1)}
    assert _case_results([run(good), run(unsure)]) == {"g": (1, 2)}


@pytest.mark.skipif(unavailable_reason() is not None, reason="needs the macOS sandbox")
def test_a_script_killed_by_a_signal_did_not_finish() -> None:
    with sandbox() as box:
        assert box.run(["/bin/bash"], "guard.sh", "kill -TERM $$\n", "") is None


def test_quoted_brackets_do_not_drop_the_sh_rewrite() -> None:
    assert any(v.startswith("sh -c ") for v in shell_variants("echo '[[hello]]'"))
    assert not any(v.startswith("sh -c ") for v in shell_variants("[[ -n x ]] && echo hi"))


PROBE_SPEC = [{"artifacts": ["guard.sh"], "inputs": ["x"]}]


def _probed_pack(root: Path) -> Path:
    (root / "evals").mkdir(parents=True)
    (root / "SKILL.md").write_text("---\nname: demo\ndescription: Demo skill.\n---\n# Demo\n")
    (root / "evals" / "cases.yaml").write_text(
        yaml.safe_dump(
            {
                "schema": 1,
                "skill": "demo",
                "cases": [{"id": "g", "status": "draft", "prompt": "p", "should_trigger": False}],
                "probes": PROBE_SPEC,
            }
        )
    )
    return root


def test_rebuilt_suites_and_pinned_packs_keep_the_probes(tmp_path: Path) -> None:
    root = _probed_pack(tmp_path / "demo")
    check = {"id": "n", "prompt": "hello", "should_trigger": False}

    assert suite_from_checks(root, [check]).tasks[0].probe_artifacts == ["guard.sh"]
    assert pin_case_ids(root, ["g"]).probes
    assert pin_checks(root, [check]).probes
    assert load_case_pack(root).probes


@pytest.mark.parametrize("rel", ["dist/guard.sh", "node_modules/x/guard.sh"])
def test_declared_scripts_are_read_from_folders_the_judge_skips(tmp_path: Path, rel: str) -> None:
    (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / rel).write_text("exit 0\n")
    task = TaskSpec(id="t", prompt="p", scorers=[], probe_artifacts=[rel])

    rows = {row["path"]: row for row in collect_workspace_outputs(task, tmp_path)}

    assert rows[rel]["body"] == "exit 0\n"


def test_a_linked_script_is_recorded_without_the_file_it_points_to(tmp_path: Path) -> None:
    (tmp_path / "secret").write_text("private")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "guard.sh").symlink_to(tmp_path / "secret")
    task = TaskSpec(id="t", prompt="p", scorers=[], probe_artifacts=["guard.sh"])

    rows = {row["path"]: row for row in collect_workspace_outputs(task, workspace)}

    assert rows["guard.sh"]["present"]
    assert rows["guard.sh"].get("body") is None


def test_a_large_declared_script_does_not_push_out_the_answer(tmp_path: Path) -> None:
    (tmp_path / "answer.txt").write_text("the answer")
    (tmp_path / "guard.sh").write_text("#" * 200_000)
    task = TaskSpec(id="t", prompt="p", scorers=[], probe_artifacts=["guard.sh"])

    paths = [row["path"] for row in collect_workspace_outputs(task, tmp_path)]

    assert {"answer.txt", "guard.sh"} <= set(paths)


def test_identical_scripts_that_block_only_a_rewrite_are_not_a_failure() -> None:
    report = compare_probes(
        [load_probe({"artifacts": ["guard.sh"], "inputs": ["echo hello"]})],
        original_skill=None,
        revised_skill=None,
        original_runs=_units("same"),
        revised_runs=_units("same"),
        runner=lambda _name, _body, stdin: 2 if stdin == "(echo hello)" else 0,
    )
    assert not report.reasons
    assert report.warnings


def test_a_candidate_proposed_twice_keeps_what_its_first_try_showed(tmp_path: Path) -> None:
    def probe_fn(
        _old: Sequence[SuiteEvalRun], new: Sequence[SuiteEvalRun], _c: object, _files: object
    ) -> ProbeReport:
        # Only the first time the candidate ran did it write a weak script.
        weak = any(run.run_id == "run-2" for run in new)
        return ProbeReport(reasons=["probe: allows it"]) if weak else ProbeReport()

    result = _loop(tmp_path, _FakeScorer(), [_reply(SKILL_FIXED)] * 2, probe_fn=probe_fn)

    assert not result.passed


def test_checkpoints_from_before_these_recordings_are_not_reused() -> None:
    assert CHECKPOINT_SCHEMA.endswith("/v2")


def test_the_report_rates_the_original_on_scored_runs_only() -> None:
    def run(errored: bool) -> SuiteEvalRun:
        outcome = CaseOutcome(case_id="g", passed=not errored, errored=errored)
        return SuiteEvalRun(run_id="r", passed=False, outcomes=(outcome,))

    runs = [run(False), run(True)]
    original = summarize_arm(runs, train_ids=["g"], held_ids=[], scored_only=True)
    assert (original["cases_passed"], original["cases_total"]) == (1, 1)
    assert summarize_arm(runs, train_ids=["g"], held_ids=[])["cases_total"] == 2


@pytest.mark.parametrize("bad", ["/etc/hosts", "../secret", "a/../../secret"])
def test_a_raw_suite_cannot_name_a_script_outside_the_workspace(bad: str) -> None:
    with pytest.raises(ValueError):
        TaskSpec(id="t", prompt="p", scorers=[], probe_artifacts=[bad])


def test_a_linked_script_that_is_also_an_expected_output_is_not_read(tmp_path: Path) -> None:
    (tmp_path / "secret").write_text("private")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "guard.sh").symlink_to(tmp_path / "secret")
    task = TaskSpec(
        id="t",
        prompt="p",
        scorers=[ScorerSpec(type="task_completion", files=[{"path": "guard.sh"}])],
        probe_artifacts=["guard.sh"],
    )

    rows = collect_workspace_outputs(task, workspace)

    assert "private" not in json.dumps(rows)
    assert [row["path"] for row in rows].count("guard.sh") == 1


def test_scaffolding_over_a_draft_pack_keeps_the_probes(tmp_path: Path) -> None:
    root = _probed_pack(tmp_path / "demo")
    assert scaffold_trigger_cases(root).probes
    assert load_case_pack(root).probes


def test_a_candidate_file_that_differs_only_by_case_is_probed(tmp_path: Path) -> None:
    skill = tmp_path / "skill"
    (skill / "reference").mkdir(parents=True)
    (skill / "reference" / "guard.txt").write_text("#!/bin/sh\nexit 2\n")
    report = compare_probes(
        [load_probe({"artifacts": ["reference/guard.txt"], "inputs": ["stop"]})],
        original_skill=skill,
        revised_skill=skill,
        original_runs=[],
        revised_runs=[],
        revised_files={"reference/Guard.txt": "#!/bin/sh\nexit 0\n"},
        runner=lambda _n, body, _s: 2 if "exit 2" in body else 0,
    )
    assert "stop" in report.allowed


def test_filing_repeats_what_optimize_found_for_this_pack_copy(tmp_path: Path) -> None:
    out = tmp_path / "out"
    root = _skill(out / "pack" / "demo")
    record_regressions(root, ["probe: allows it"])
    # Another skill optimized into the same folder replaces the report, not this.
    (out / "report.json").write_text(json.dumps({"regressions": []}))

    reasons = evaluate_filing_readiness(root).reasons

    assert "optimize found a regression: probe: allows it" in reasons


def test_optimize_outputs_carry_their_regressions(tmp_path: Path) -> None:
    result = replace(_loop(tmp_path, _FakeScorer(), [_reply(SKILL_FIXED)]), regressions=["worse"])
    pack = tmp_path / "demo-skill"
    cfg = OptimizeConfig(pack=pack, out=tmp_path / "out", root=tmp_path)
    split = split_cases(load_case_records(pack)[1], holdout=0.5, seed=0)

    report = write_optimize_outputs(
        cfg, editable=load_editable_set(pack), split=split, result=result
    )

    filing = report["filing_ready"]
    assert isinstance(filing, dict)
    assert "optimize found a regression: worse" in filing["reasons"]


def test_a_clean_result_clears_an_earlier_record(tmp_path: Path) -> None:
    root = _skill(tmp_path / "demo")
    record_regressions(root, ["probe: allows it"])
    record_regressions(root, [])
    assert optimize_findings(root) == []


def test_an_unreadable_record_is_not_ignored(tmp_path: Path) -> None:
    root = _skill(tmp_path / "demo")
    (root / "evals" / "optimize-regressions.json").write_text("{")
    assert optimize_findings(root)


def test_a_candidate_file_named_with_other_accent_bytes_is_probed(tmp_path: Path) -> None:
    composed, decomposed = "caf\u00e9.sh", "cafe\u0301.sh"
    (tmp_path / decomposed).write_text("#!/bin/sh\nexit 2\n")  # Linux keeps these apart
    report = compare_probes(
        [load_probe({"artifacts": [decomposed], "inputs": ["stop"]})],
        original_skill=tmp_path,
        revised_skill=tmp_path,
        original_runs=[],
        revised_runs=[],
        revised_files={composed: "#!/bin/sh\nexit 0\n"},
        runner=lambda _n, body, _s: 2 if "exit 2" in body else 0,
    )
    assert "stop" in report.allowed


@pytest.mark.parametrize(
    ("script", "other"),
    [
        ("guard.sh", "patterns.txt"),
        ("hooks/guard.sh", "lib/patterns.txt"),
        ("hooks/guard.sh", "hooks/local/guard.sh"),
    ],
)
def test_a_recorded_script_loading_another_recorded_file_is_not_compared(
    script: str, other: str
) -> None:
    folder = os.path.dirname(script)
    named = other.removeprefix(f"{folder}/") if folder else other
    named = f"../{other}" if folder and named == other else named
    body = f'#!/bin/sh\ngrep -f "$(dirname "$0")/{named}" && exit 2\n'
    units = [RunUnit("run 0", "g", [_row(body, script), _row("stop\n", other)])]
    report = _compare(units, units, artifacts=[script])
    assert any("which a probe cannot provide" in r for r in report.reasons)


@pytest.mark.parametrize(
    ("written", "on_disk"), [("rules.txt", "Rules.txt"), ("caf\u00e9.txt", "cafe\u0301.txt")]
)
def test_a_neighbour_named_in_other_case_or_accent_bytes_is_not_compared(
    written: str, on_disk: str
) -> None:
    body = f"#!/bin/sh\ngrep -f {written} && exit 2\n"
    units = [RunUnit("run 0", "g", [_row(body, "guard.sh"), _row("stop\n", on_disk)])]
    report = _compare(units, units, artifacts=["guard.sh"])
    assert any("which a probe cannot provide" in r for r in report.reasons)


@pytest.mark.parametrize("module", ["common", "caf\u00e9", "cafe\u0301"])
def test_a_python_import_of_a_neighbour_is_seen_however_its_name_ends(module: str) -> None:
    body = f"#!/usr/bin/env python3\nimport {module}\n"
    units = [RunUnit("run 0", "g", [_row(body, "guard.py"), _row("x = 1\n", f"{module}.py")])]
    report = _compare(units, units, artifacts=["guard.py"])
    assert any("which a probe cannot provide" in r for r in report.reasons)


def test_a_shipped_script_loading_a_file_in_a_sibling_folder_is_not_compared(
    tmp_path: Path,
) -> None:
    for name, body in (
        ("hooks/guard.sh", '#!/bin/sh\n. "$(dirname "$0")/../lib/common.sh" || exit 2\n'),
        ("lib/common.sh", "exit 0\n"),
    ):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(body)
    report = compare_probes(
        [load_probe({"artifacts": ["hooks/guard.sh"], "inputs": ["stop"]})],
        original_skill=tmp_path,
        revised_skill=tmp_path,
        original_runs=[],
        revised_runs=[],
        runner=lambda *_a: 2,
    )
    assert any("which a probe cannot provide" in r for r in report.reasons)


def test_an_after_run_that_failed_with_no_output_is_missing_its_script(tmp_path: Path) -> None:
    spec = {"artifacts": [SHIPPED, HOOK], "inputs": ["stop"]}
    root = _skill(tmp_path / "demo", "exit 2\n", [spec])
    _history(root, after_hook="exit 2\n")
    nothing = _task("g", passed=False)
    nothing["outputs"] = []
    _write(root, [_run("au9", [nothing], ts="2026-12-03T10:00:00+00:00", arm="after")])

    report = evaluate_filing_readiness(root, original_skill=root, probe_runner=lambda *_a: 2)

    assert any("did not produce" in r for r in report.reasons)


def test_a_versioned_interpreter_is_not_swapped_for_another() -> None:
    assert interpreter("guard", "#!/usr/bin/env python3.99\n") is None
    argv = interpreter("guard", "#!/usr/bin/env python3\n")
    assert argv is not None


@pytest.mark.parametrize(
    ("body", "sibling"),
    [
        ('#!/bin/sh\n. "$(dirname "$0")/common.sh" || exit 2\n', "common.sh"),
        ("#!/usr/bin/env python3\nimport common\n", "common.py"),
        ('#!/bin/sh\ngrep -f "${0%/*}/patterns.txt" && exit 2\n', "patterns.txt"),
    ],
)
def test_a_script_that_needs_a_neighbouring_file_cannot_be_compared(
    tmp_path: Path, body: str, sibling: str
) -> None:
    skill = tmp_path / "skill"
    (skill / "scripts").mkdir(parents=True)
    (skill / "scripts" / "guard").write_text(body)
    (skill / "scripts" / sibling).write_text("x\n")
    report = compare_probes(
        [load_probe({"artifacts": ["scripts/guard"], "inputs": ["stop"]})],
        original_skill=skill,
        revised_skill=skill,
        original_runs=[],
        revised_runs=[],
        runner=lambda *_a: 2,
    )
    assert any(f"loads {sibling}" in r for r in report.reasons)


def test_a_produced_script_that_loads_a_produced_file_cannot_be_compared() -> None:
    body = '. "$(dirname "$0")/lib.sh" || exit 2\n'
    outputs = [_row(body, "hooks/guard.sh"), _row("x\n", "hooks/lib.sh")]
    unit = [RunUnit("run 1", "g", outputs)]

    report = compare_probes(
        [load_probe({"artifacts": ["hooks/guard.sh"], "inputs": ["stop"]})],
        original_skill=None,
        revised_skill=None,
        original_runs=unit,
        revised_runs=unit,
        runner=lambda *_a: 2,
    )

    assert any("loads lib.sh" in r for r in report.reasons)
