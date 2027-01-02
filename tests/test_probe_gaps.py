"""Ways a weakened script could slip past the regression gate. Each must fail closed."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from test_filing_gate import _run, _task, _write
from test_optimize_loop import SKILL_FIXED, _FakeScorer
from test_probes import SHIPPED, _compare, _history, _row, _skill, _units, load_probe
from test_regression_gates import _loop, _reply

from afinar.case_pack.models import CasePack
from afinar.case_pack.suites import suite_from_pack
from afinar.filing_gate import evaluate_filing_readiness
from afinar.optimize.loop import _case_results
from afinar.optimize.models import CaseOutcome, SuiteEvalRun
from afinar.optimize.run import _run_units
from afinar.probe_sandbox import sandbox, unavailable_reason
from afinar.probes import ProbeReport, RunUnit, compare_probes, shell_variants
from afinar.suite import TaskSpec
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
