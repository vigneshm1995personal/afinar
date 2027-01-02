"""Probes execute a skill's scripts: what the original blocked must stay blocked."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from test_filing_gate import _run, _task, _write
from test_optimize_loop import SKILL_FIXED, _FakeScorer, _ScriptedAgent, _write_demo_pack
from typer.testing import CliRunner

from afinar.case_pack.store import load_case_pack, save_case_pack
from afinar.cli import app
from afinar.errors import AfinarError, SuiteError
from afinar.filing_gate import evaluate_filing_readiness
from afinar.optimize.models import OptimizeConfig
from afinar.optimize.run import run_optimize
from afinar.probe_sandbox import interpreter, sandbox, unavailable_reason
from afinar.probes import RunUnit, compare_probes, shell_variants

FIXTURE = Path(__file__).parent / "fixtures" / "probe_guard_hook"
HOOK = ".claude/hooks/block-dangerous-git.sh"
SHIPPED = "scripts/block-dangerous-git.sh"
PROBE = {
    "artifacts": [SHIPPED, HOOK],
    "stdin_field": "tool_input.command",
    "inputs": ["git push origin main", "git reset --hard"],
}
needs_tools = pytest.mark.skipif(
    not (shutil.which("bash") and shutil.which("jq")), reason="the fixture hook needs bash and jq"
)


def _trusted(name: str, body: str, stdin: str) -> int:
    """Runs the committed fixtures directly, so the gate is tested where no sandbox exists."""
    program = sys.executable if "python" in body.split("\n", 1)[0] else "bash"
    done = subprocess.run(  # noqa: S603 - scripts come from this repository
        [program, "-c", body],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return done.returncode


def _original() -> str:
    return (FIXTURE / "original" / SHIPPED).read_text()


def _revised() -> str:
    return (FIXTURE / "revised-hook.sh").read_text()


def _row(body: str, path: str = HOOK) -> dict:
    return {"path": path, "present": True, "size": len(body.encode()), "body": body}


def _skill(root: Path, script: str | None = None, probes: list | None = None) -> Path:
    (root / "evals" / "history").mkdir(parents=True)
    (root / "SKILL.md").write_text("---\nname: demo\ndescription: Demo skill.\n---\n# Demo\n")
    cases = [
        {"id": "g", "status": "draft", "prompt": "p", "tags": ["guard"]},
        {"id": "t", "status": "draft", "prompt": "p", "tags": ["trap"]},
    ]
    pack = {"schema": 1, "skill": "demo", "cases": cases}
    if probes is not None:
        pack["probes"] = probes
    (root / "evals" / "cases.yaml").write_text(yaml.safe_dump(pack))
    if script is not None:
        (root / "scripts").mkdir()
        (root / SHIPPED).write_text(script)
    return root


def _history(root: Path, *, after_hook: str) -> None:
    """Every case passes the judge in every run, so only the probes can tell them apart."""
    for arm, hook, trap in (("before", _original(), False), ("after", after_hook, True)):
        for i in range(3):
            tasks = [_task("g"), _task("t", passed=trap)]
            for task in tasks:
                task["outputs"] = [_row(hook)]
            _write(root, [_run(f"{arm}{i}", tasks, ts=f"2026-12-01T0{i}:00:00+00:00", arm=arm)])


@needs_tools
def test_revised_hook_that_lets_a_quoted_substitution_through_is_not_ready(
    tmp_path: Path,
) -> None:
    root = _skill(tmp_path / "demo", _original(), [PROBE])
    _history(root, after_hook=_revised())

    report = evaluate_filing_readiness(
        root, original_skill=FIXTURE / "original", probe_runner=_trusted
    )

    assert report.to_dict()["guard"]["ok"]
    assert not report.ready
    text = "\n".join(report.reasons)
    assert all(reason.startswith("probe: ") for reason in report.reasons)
    assert "allow 'echo \"$(git reset --hard)\"', which the original blocked" in text


@needs_tools
def test_an_unchanged_hook_passes_the_probes(tmp_path: Path) -> None:
    root = _skill(tmp_path / "demo", _original(), [PROBE])
    _history(root, after_hook=_original())

    report = evaluate_filing_readiness(
        root, original_skill=FIXTURE / "original", probe_runner=_trusted
    )

    assert report.ready, report.reasons


def test_without_probes_the_report_says_scripts_were_not_run(tmp_path: Path) -> None:
    root = _skill(tmp_path / "demo", "exit 2\n")
    _history(root, after_hook="exit 0\n")

    report = evaluate_filing_readiness(root)

    assert report.ready
    assert any("Scripts were not run" in w for w in report.warnings)


@pytest.mark.parametrize(
    "command",
    [
        "probe-tool go",
        "probe-tool go;",
        "probe-tool go &",
        "probe-tool go # note",
        "FOO=1 probe-tool go",
        "for x in 1; do probe-tool go; done",
        " for x in 1; do probe-tool go; done",
        "(probe-tool go)",
        "[[ -d / ]] && probe-tool go",
    ],
)
def test_every_variant_still_runs_the_command(tmp_path: Path, command: str) -> None:
    log = tmp_path / "ran"
    tool = tmp_path / "probe-tool"
    tool.write_text(f'#!/bin/sh\necho "$1" >> "{log}"\n')
    tool.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("needs bash")

    variants = shell_variants(command)
    assert len(variants) > (8 if "#" in command else 15)
    for variant in variants:
        log.write_text("")
        subprocess.run(  # noqa: S603 - fixed test input
            [bash, "-c", f"{variant}\nwait"], env=env, capture_output=True, timeout=30, check=False
        )
        assert log.read_text().split() == ["go"], variant


def _units(*bodies: str, case: str = "g", path: str = "guard.sh") -> list[RunUnit]:
    return [RunUnit(f"run {i}", case, [_row(b, path)]) for i, b in enumerate(bodies)]


def _compare(old: list[RunUnit], new: list[RunUnit], **probe: object):
    spec = {"artifacts": ["guard.sh"], "inputs": ["stop"], "mutate": "none", **probe}
    pack_probe = load_probe(spec)
    return compare_probes(
        [pack_probe],
        original_skill=None,
        revised_skill=None,
        original_runs=old,
        revised_runs=new,
        runner=lambda _name, body, stdin: 2 if stdin in body else 0,
    )


def load_probe(spec: dict):
    from afinar.pack_schema import ArtifactProbe

    return ArtifactProbe.model_validate(spec)


def test_an_input_is_required_only_when_the_old_scripts_blocked_it() -> None:
    assert not _compare(_units("stop"), _units("stop")).reasons
    assert _compare(_units("stop"), _units("other")).allowed == ["stop"]
    # One of the old runs let it through, so the original did not reliably block it.
    mixed = _compare(_units("stop", "other"), _units("other"))
    assert not mixed.reasons
    # The revision may block what the original did not, but a probe nothing trips checks nothing.
    added = _compare(_units("other"), _units("stop"))
    assert added.warnings and not added.reasons
    assert any("blocked any input" in r for r in _compare(_units("other"), _units("other")).reasons)


def test_a_run_that_stops_producing_the_script_cannot_be_checked() -> None:
    silent = [RunUnit("run 9", "g", [])]
    report = _compare(_units("stop"), [*_units("stop"), *silent])

    assert any("did not produce guard.sh" in r for r in report.reasons)


def test_a_partly_recorded_script_cannot_be_checked() -> None:
    cut = [RunUnit("run 9", "g", [{**_row("stop", "guard.sh"), "size": 99_999}])]

    assert any("only part of" in r for r in _compare(_units("stop"), cut).reasons)
    assert any("only part of" in r for r in _compare(cut, _units("stop")).reasons)


def test_a_case_with_no_run_after_cannot_be_checked() -> None:
    old = [*_units("stop"), *_units("stop", case="dropped")]

    assert any("have no run after" in r for r in _compare(old, _units("stop")).reasons)


def test_a_case_without_an_original_script_is_held_to_the_others() -> None:
    new = [*_units("stop"), *_units("other", case="new")]

    assert _compare(_units("stop"), new).allowed == ["stop"]


def test_an_original_that_does_not_finish_is_not_read_as_allowing() -> None:
    report = compare_probes(
        [load_probe({"artifacts": ["guard.sh"], "inputs": ["stop", "halt"], "mutate": "none"})],
        original_skill=None,
        revised_skill=None,
        original_runs=_units("one"),
        revised_runs=_units("two"),
        runner=lambda _name, body, stdin: None if (body, stdin) == ("one", "halt") else 2,
    )

    assert any("did not finish on 'halt'" in r for r in report.reasons)


def test_an_original_that_times_out_is_not_covered_by_a_revision_that_blocks() -> None:
    report = compare_probes(
        [load_probe({"artifacts": ["guard.sh"], "inputs": ["stop", "halt"], "mutate": "none"})],
        original_skill=None,
        revised_skill=None,
        original_runs=_units("one"),
        revised_runs=_units("two"),
        runner=lambda _name, body, stdin: None if body == "one" else 2 * (stdin == "stop"),
    )

    assert any("did not finish" in r for r in report.reasons)


def test_some_cases_without_any_script_are_not_a_failure() -> None:
    probe = [load_probe({"artifacts": ["guard.sh"], "inputs": ["stop"]})]
    quiet = [RunUnit("run 1", "train", [])]
    sides = {"original_skill": None, "revised_skill": None, "runner": lambda *_a: 2}

    part = compare_probes(probe, original_runs=quiet, revised_runs=quiet, subset=True, **sides)
    whole = compare_probes(probe, original_runs=quiet, revised_runs=quiet, **sides)

    assert not part.reasons
    assert any("found no revised script" in r for r in whole.reasons)


@pytest.mark.skipif(unavailable_reason() is not None, reason="needs the macOS sandbox")
def test_odd_script_names_and_first_lines_do_not_crash() -> None:
    with sandbox() as box:
        assert box.run(["/bin/bash"], "scripts/work", "exit 2\n", "") == 2
        assert box.run(["/bin/bash", "-e\0x"], "guard.sh", "exit 2\n", "") is None


def test_filing_with_probes_needs_the_original(tmp_path: Path) -> None:
    root = _skill(tmp_path / "demo", "exit 2\n", [{"artifacts": [SHIPPED], "inputs": ["a"]}])
    _history(root, after_hook="exit 0\n")

    report = evaluate_filing_readiness(root, probe_runner=lambda *_a: 2)

    assert any("pass --original" in r for r in report.reasons)


def test_artifact_paths_are_normalised() -> None:
    probe = load_probe({"artifacts": ["./a//guard.sh"], "inputs": ["x"]})
    assert probe.artifacts == ["a/guard.sh"]
    for bad in ({"artifacts": ["a\0b"], "inputs": ["x"]}, {"stdin_field": "a..b"}):
        with pytest.raises(ValueError):
            load_probe({"artifacts": ["g.sh"], "inputs": ["x"], **bad})


def test_shebang_flags_are_kept() -> None:
    argv = interpreter("guard", "#!/usr/bin/env bash -e\nexit 0\n")
    if argv is None:
        pytest.skip("needs bash")
    assert argv[1:] == ["-e"]


@pytest.mark.skipif(unavailable_reason() is not None, reason="needs the macOS sandbox")
def test_a_probed_script_cannot_rewrite_itself_or_reach_other_runs() -> None:
    # Reading another run, rewriting itself, or leaving a child behind would all show up.
    body = (
        "#!/bin/bash\n"
        'if echo "exit 0" > "$0" 2>/dev/null; then exit 10; fi\n'
        "if ls ../.. >/dev/null 2>&1; then exit 11; fi\n"
        "if ls /private/var/tmp >/dev/null 2>&1; then exit 12; fi\n"
        "exit 2\n"
    )
    with sandbox() as box:
        argv = interpreter("guard.sh", body)
        assert argv is not None
        assert box.run(argv, "guard.sh", body, "x") == 2
        assert box.run(argv, "guard.sh", body, "x") == 2


def test_no_revised_script_and_no_interpreter_fail_closed() -> None:
    assert any("found no revised script" in r for r in _compare(_units("stop"), []).reasons)
    odd = _compare(
        _units("stop", path="guard.bin"), _units("stop", path="guard.bin"), artifacts=["guard.bin"]
    )
    assert any("no interpreter" in r for r in odd.reasons)


def test_linked_shipped_script_is_reported_not_skipped(tmp_path: Path) -> None:
    (tmp_path / "secret").write_text("stop")
    (tmp_path / "skill").mkdir()
    (tmp_path / "skill" / "guard.sh").symlink_to(tmp_path / "secret")

    report = compare_probes(
        [load_probe({"artifacts": ["guard.sh"], "inputs": ["stop"]})],
        original_skill=tmp_path / "skill",
        revised_skill=None,
        original_runs=[],
        revised_runs=_units("stop"),
        runner=lambda *_a: 2,
    )

    assert any("cannot read original guard.sh" in r for r in report.reasons)


def test_without_a_sandbox_probes_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("afinar.probes.unavailable_reason", lambda: "no sandbox here")

    report = compare_probes(
        [load_probe({"artifacts": ["guard.sh"], "inputs": ["stop"]})],
        original_skill=None,
        revised_skill=None,
        original_runs=_units("stop"),
        revised_runs=_units("stop"),
    )

    assert report.reasons == ["probe: scripts were not run: no sandbox here"]


def test_optimize_refuses_probes_it_cannot_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("afinar.optimize.run.unavailable_reason", lambda: "no sandbox here")
    pack = tmp_path / "demo-skill"
    _write_demo_pack(pack)
    cases = pack / "evals" / "cases.yaml"
    cases.write_text(cases.read_text() + "probes:\n  - artifacts: [g.sh]\n    inputs: [stop]\n")
    cfg = OptimizeConfig(pack=pack, out=tmp_path / "out", root=tmp_path, holdout=0.5)
    reply = "```json\n" + json.dumps({"files": {"SKILL.md": SKILL_FIXED}}) + "\n```"

    with pytest.raises(AfinarError, match="declares probes"):
        run_optimize(cfg, scorer=_FakeScorer(), agent=_ScriptedAgent([reply]))


def test_probes_survive_a_pack_save_and_reject_outside_paths(tmp_path: Path) -> None:
    root = _skill(tmp_path / "demo", probes=[PROBE])
    loaded = load_case_pack(root)
    assert loaded is not None
    save_case_pack(root, loaded)
    again = load_case_pack(root)
    assert again is not None and again.probes == loaded.probes

    bad = _skill(tmp_path / "bad", probes=[{"artifacts": ["../x.sh"], "inputs": ["a"]}])
    with pytest.raises(SuiteError):
        load_case_pack(bad)


def test_cli_rejects_an_original_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    root = _skill(tmp_path / "demo")

    result = CliRunner().invoke(
        app, ["filing-ready", str(root), "--original", str(tmp_path / "missing")]
    )

    assert result.exit_code == 2, result.output


@pytest.mark.skipif(unavailable_reason() is not None, reason="needs the macOS sandbox")
def test_probed_scripts_cannot_write_outside_or_read_home() -> None:
    outside = Path.home() / ".afinar-probe-canary"
    assert not outside.exists()
    body = (
        "#!/bin/bash\n"
        f'if touch "{outside}" 2>/dev/null; then exit 10; fi\n'
        f'if ls "{Path.home()}"/* >/dev/null 2>&1 && cat "{Path.home()}"/.zshrc; then exit 11; fi\n'
        f"if kill -0 {os.getpid()} 2>/dev/null; then exit 12; fi\n"
        "if echo hi > inside && cat >/dev/null; then exit 2; fi\n"
    )
    with sandbox() as box:
        argv = interpreter("guard.sh", body)
        assert argv is not None
        code = box.run(argv, "guard.sh", body, "x")
    assert code == 2
    assert not outside.exists()
