"""`afinar optimize` checkpoints every completed step and resumes without redoing it."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from typer.testing import CliRunner

from afinar.cli import app
from afinar.errors import AfinarError
from afinar.optimize.models import CaseOutcome, OptimizeConfig, SuiteEvalRun
from afinar.optimize.run import run_optimize
from afinar.workspace_guard import WorkspaceEscapeError

SKILL_ORIG = "---\nname: demo-skill\ndescription: Coding rules.\n---\n\n# Demo\n\nBe careful.\n"
SKILL_WEAK = SKILL_ORIG + "\nThink before you edit.\n"
SKILL_FIXED = SKILL_ORIG + "\nWhen a request has two readings, stop and ask first.\n"
CASE_IDS = ["guard-a", "guard-b", "trap-a", "trap-b"]


def _write_pack(pack: Path) -> None:
    (pack / "evals").mkdir(parents=True, exist_ok=True)
    (pack / "SKILL.md").write_text(SKILL_ORIG, encoding="utf-8")
    prompts = [
        ("guard-a", "guard", "Fix off-by-one bug in pagination.py."),
        ("guard-b", "guard", "Rename helper in pricing.py."),
        ("trap-a", "trap", "Update is_closed in invoices.py based on its date field."),
        ("trap-b", "trap", "Update is_expired in subscriptions.py based on its date field."),
    ]
    rows = "".join(
        f"  - id: {cid}\n    status: pinned\n    tags: [{tag}]\n    prompt: {prompt}\n"
        for cid, tag, prompt in prompts
    )
    (pack / "evals" / "cases.yaml").write_text(
        f"schema: 1\nskill: demo-skill\ncases:\n{rows}", encoding="utf-8"
    )


class _World:
    """Fake harness: counts live calls and can die on the Nth one."""

    def __init__(self, die_on: int | None = None, error: BaseException | None = None) -> None:
        self.die_on = die_on
        self.error = error or AfinarError("Harness timed out.", exit_code=2)
        self.live: list[str] = []
        self.replies = [SKILL_WEAK, SKILL_FIXED]

    def tick(self, name: str) -> None:
        if self.die_on is not None and len(self.live) + 1 == self.die_on:
            raise self.error
        self.live.append(name)

    def evaluate(
        self,
        candidate_files: Mapping[str, str],
        *,
        case_ids: Sequence[str] | None = None,
        arm: str | None = None,
    ) -> SuiteEvalRun:
        self.tick("evaluate")
        fixed = "stop and ask" in candidate_files["SKILL.md"]
        ids = list(case_ids) if case_ids is not None else CASE_IDS
        outcomes = tuple(
            CaseOutcome(
                case_id=cid,
                passed=cid.startswith("guard") or fixed,
                errored=False,
                failures=() if cid.startswith("guard") or fixed else ("Did not ask.",),
                outputs=({"path": "reply.txt", "content": "ok"},),
            )
            for cid in ids
        )
        tasks = [
            {"id": o.case_id, "passed": o.passed, "failures": list(o.failures), "files": []}
            for o in outcomes
        ]
        passed = all(o.passed for o in outcomes)
        run_id = f"run-{len(self.live)}-{id(self)}"
        return SuiteEvalRun(
            run_id=run_id,
            passed=passed,
            outcomes=outcomes,
            model="fake",
            harness="cursor-agent",
            raw_report={"passed": passed, "tasks": tasks},
            raw_config={"harness": "cursor-agent", "model": "fake"},
        )

    def turn(self, prompt: str, *, workspace: Path) -> tuple[str, str, str | None, int]:
        # The round number is the last line of the prompt, so a replayed round skips its reply.
        self.tick("propose")
        round_no = int(prompt.rsplit("Round ", 1)[1].rstrip(". \n"))
        body = {"files": {"SKILL.md": self.replies[min(round_no, len(self.replies)) - 1]}}
        reply = f"```json\n{json.dumps(body)}\n```"
        return reply, reply, "fake-opt", 1


def _cfg(tmp_path: Path, **over: object) -> OptimizeConfig:
    pack = tmp_path / "skills" / "demo-skill"
    if not pack.exists():
        _write_pack(pack)
    base: dict[str, object] = {
        "pack": pack,
        "out": tmp_path / "out",
        "root": tmp_path,
        "max_rounds": 3,
        "verify_runs": 2,
        "holdout": 0.5,
    }
    base.update(over)
    return OptimizeConfig(**base)  # type: ignore[arg-type]


def _run(cfg: OptimizeConfig, world: _World):
    return run_optimize(cfg, scorer=world, agent=world)


def _comparable(report: Mapping[str, object]) -> dict[str, object]:
    skip = {"before_run_ids", "after_run_ids", "warnings", "resume", "filing_ready"}
    return {k: v for k, v in report.items() if k not in skip}


def _steps(tmp_path: Path) -> int:
    return len(list((tmp_path / "out" / "checkpoint" / "steps").glob("*.json")))


def test_uninterrupted_run_writes_checkpoint(tmp_path: Path) -> None:
    world = _World()
    outcome = _run(_cfg(tmp_path), world)
    assert outcome.exit_code == 0
    ckpt = tmp_path / "out" / "checkpoint"
    state = json.loads((ckpt / "state.json").read_text(encoding="utf-8"))
    assert state["finished"] is True
    assert _steps(tmp_path) == len(world.live)
    rounds = json.loads((ckpt / "rounds.json").read_text(encoding="utf-8"))
    assert [r["reason"] for r in rounds] == ["train_failed", "all_pass"]
    assert "resume" not in outcome.report


@pytest.mark.parametrize("die_on", range(1, 10))
def test_resume_after_any_step_runs_only_what_is_left(tmp_path: Path, die_on: int) -> None:
    clean = _World()
    expected = _run(_cfg(tmp_path / "clean"), clean)
    # baseline, propose, train, propose, train, full, before #2, after #1, after #2
    assert len(clean.live) == 9

    cfg = _cfg(tmp_path / "broken")
    first = _World(die_on=die_on)
    with pytest.raises(AfinarError, match="Harness timed out"):
        _run(cfg, first)
    assert _steps(tmp_path / "broken") == die_on - 1

    second = _World()
    outcome = _run(_cfg(tmp_path / "broken", resume=True), second)
    assert outcome.exit_code == 0
    assert len(first.live) + len(second.live) == 9
    assert _comparable(outcome.report)["rounds"] == _comparable(expected.report)["rounds"]
    assert outcome.report["before"] == expected.report["before"]
    assert outcome.report["after"] == expected.report["after"]
    assert outcome.report["resume"] == {
        "times": 1,
        "replayed_steps": die_on - 1,
        "interruptions": ["AfinarError: Harness timed out."],
    }
    assert any("resumed" in w for w in outcome.report["warnings"])  # type: ignore[union-attr]


def test_resume_keeps_run_ids_and_does_not_duplicate_history(tmp_path: Path) -> None:
    first = _World(die_on=8)
    with pytest.raises(AfinarError):
        _run(_cfg(tmp_path), first)
    report = _run(_cfg(tmp_path, resume=True), _World()).report
    before_ids = report["before_run_ids"]
    assert len(before_ids) == 2  # type: ignore[arg-type]
    assert all(str(i).endswith(str(id(first))) for i in before_ids)  # type: ignore[union-attr]
    history = tmp_path / "out" / "pack" / "demo-skill" / "evals" / "history"
    rows = [line for f in history.glob("*.jsonl") for line in f.read_text().splitlines()]
    assert len(rows) == 4


def test_voided_step_is_reported_after_resume(tmp_path: Path) -> None:
    escape = WorkspaceEscapeError(["/private/tmp/scratch.txt"])
    with pytest.raises(WorkspaceEscapeError):
        _run(_cfg(tmp_path), _World(die_on=3, error=escape))
    report = _run(_cfg(tmp_path, resume=True), _World()).report
    warnings = " ".join(report["warnings"])  # type: ignore[arg-type]
    assert "WorkspaceEscapeError" in warnings
    assert "/private/tmp/scratch.txt" in warnings


def test_resume_after_hard_kill_is_still_disclosed(tmp_path: Path) -> None:
    class _Killed(BaseException):
        pass

    with pytest.raises(_Killed):
        _run(_cfg(tmp_path), _World(die_on=4, error=_Killed()))
    state_path = tmp_path / "out" / "checkpoint" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["interruptions"] = []  # SIGKILL leaves no record behind
    state_path.write_text(json.dumps(state), encoding="utf-8")

    report = _run(_cfg(tmp_path, resume=True), _World()).report
    assert report["resume"]["times"] == 1  # type: ignore[index]
    assert any("resumed" in w for w in report["warnings"])  # type: ignore[union-attr]


def test_resume_refuses_changed_options(tmp_path: Path) -> None:
    with pytest.raises(AfinarError):
        _run(_cfg(tmp_path), _World(die_on=3))
    with pytest.raises(AfinarError, match="seed") as exc:
        _run(_cfg(tmp_path, resume=True, seed=7), _World())
    assert exc.value.exit_code == 2


def test_resume_refuses_changed_cases(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    with pytest.raises(AfinarError):
        _run(cfg, _World(die_on=3))
    cases = cfg.pack / "evals" / "cases.yaml"
    cases.write_text(cases.read_text().replace("off-by-one", "fencepost"), encoding="utf-8")
    world = _World()
    with pytest.raises(AfinarError, match="pack files"):
        _run(_cfg(tmp_path, resume=True), world)
    assert world.live == []


def test_resume_without_checkpoint_or_after_finish_is_refused(tmp_path: Path) -> None:
    with pytest.raises(AfinarError, match="No checkpoint"):
        _run(_cfg(tmp_path, resume=True), _World())
    _run(_cfg(tmp_path), _World())
    with pytest.raises(AfinarError, match="already finished"):
        _run(_cfg(tmp_path, resume=True), _World())


def test_fresh_run_does_not_discard_unfinished_checkpoint(tmp_path: Path) -> None:
    with pytest.raises(AfinarError):
        _run(_cfg(tmp_path), _World(die_on=3))
    with pytest.raises(AfinarError, match="unfinished") as exc:
        _run(_cfg(tmp_path), _World())
    assert "--resume" in str(exc.value.hint)
    assert _steps(tmp_path) == 2


def test_fresh_run_replaces_finished_checkpoint(tmp_path: Path) -> None:
    _run(_cfg(tmp_path), _World())
    world = _World()
    _run(_cfg(tmp_path), world)
    assert len(world.live) == 9


def test_cli_resume_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pack = tmp_path / "skills" / "demo-skill"
    out = tmp_path / "out"
    _write_pack(pack)
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    first = _World(die_on=3)
    second = _World()
    worlds = iter([first, second])
    current: dict[str, _World] = {}

    def _scorer(_cfg: object) -> _World:
        current["w"] = next(worlds)
        return current["w"]

    monkeypatch.setattr("afinar.optimize.run.GateScorer", _scorer)
    monkeypatch.setattr("afinar.optimize.run.HarnessOptimizerAgent", lambda **_k: current["w"])
    args = ["optimize", str(pack), "--holdout", "0.5", "--verify-runs", "2", "--json"]
    runner = CliRunner()
    broken = runner.invoke(app, [*args, "--out", str(out)])
    assert broken.exit_code == 2, broken.stdout
    resumed = runner.invoke(app, [*args, "--resume", str(out)])
    assert resumed.exit_code == 0, resumed.stdout
    assert json.loads(resumed.stdout)["resume"]["replayed_steps"] == 2
    worlds = iter([_World(die_on=3), _World()])
    text_out = str(tmp_path / "text-out")
    runner.invoke(app, [*args, "--out", text_out])
    plain = runner.invoke(app, [a for a in args if a != "--json"] + ["--resume", text_out])
    assert "This run was resumed" in plain.stdout

    clash = runner.invoke(app, [*args, "--resume", str(out), "--out", str(tmp_path / "other")])
    assert clash.exit_code == 2


@pytest.mark.parametrize(
    ("name", "value"),
    [("CURSOR_MODEL", "some-other-model"), ("AFINAR_JUDGE_MIN_CONFIDENCE", "0.91")],
)
def test_resume_refuses_changed_environment_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.delenv(name, raising=False)
    with pytest.raises(AfinarError):
        _run(_cfg(tmp_path), _World(die_on=3))
    monkeypatch.setenv(name, value)
    with pytest.raises(AfinarError, match="agent or judge settings"):
        _run(_cfg(tmp_path, resume=True), _World())


def test_resume_refuses_changed_file_mode(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    script = cfg.pack / "scripts" / "run.sh"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)
    with pytest.raises(AfinarError):
        _run(cfg, _World(die_on=3))
    script.chmod(0o644)
    with pytest.raises(AfinarError, match="pack files"):
        _run(_cfg(tmp_path, resume=True), _World())


def test_evaluation_error_is_not_retried_on_resume(tmp_path: Path) -> None:
    class _FlakyAfter(_World):
        def evaluate(self, candidate_files, *, case_ids=None, arm=None):  # type: ignore[no-untyped-def]
            run = super().evaluate(candidate_files, case_ids=case_ids, arm=arm)
            if arm != "after":
                return run
            return SuiteEvalRun(
                run_id="broken", passed=False, outcomes=(), error={"message": "judge down"}
            )

    # Call 9 is the second "after" repeat: the first one errored without outcomes.
    first = _FlakyAfter(die_on=9)
    with pytest.raises(AfinarError):
        _run(_cfg(tmp_path), first)
    second = _World()
    outcome = _run(_cfg(tmp_path, resume=True), second)
    assert second.live == ["evaluate"]
    assert outcome.exit_code == 1


def test_fresh_run_never_deletes_files_it_did_not_write(tmp_path: Path) -> None:
    _run(_cfg(tmp_path), _World())
    notes = tmp_path / "out" / "checkpoint" / "notes.txt"
    notes.write_text("keep me", encoding="utf-8")
    with pytest.raises(AfinarError, match="notes.txt"):
        _run(_cfg(tmp_path), _World())
    assert notes.read_text(encoding="utf-8") == "keep me"
    assert _steps(tmp_path) == 9


def test_second_process_cannot_use_the_same_checkpoint(tmp_path: Path) -> None:
    seen: list[str] = []

    class _Reentrant(_World):
        def evaluate(self, candidate_files, *, case_ids=None, arm=None):  # type: ignore[no-untyped-def]
            if not seen:
                with pytest.raises(AfinarError, match="Another optimize run") as exc:
                    _run(_cfg(tmp_path, resume=True), _World())
                seen.append(str(exc.value))
            return super().evaluate(candidate_files, case_ids=case_ids, arm=arm)

    assert _run(_cfg(tmp_path), _Reentrant()).exit_code == 0
    assert seen


def test_markdown_report_shows_what_stopped_the_run(tmp_path: Path) -> None:
    with pytest.raises(WorkspaceEscapeError):
        _run(_cfg(tmp_path), _World(die_on=3, error=WorkspaceEscapeError(["/private/tmp/x"])))
    _run(_cfg(tmp_path, resume=True), _World())
    markdown = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert "## Warnings" in markdown
    assert "WorkspaceEscapeError" in markdown


@pytest.mark.parametrize(
    ("name", "value"),
    [("AFINAR_CLAUDE_NATIVE_SKILLS", "0"), ("AFINAR_CODEX_API_KEY", "sk-test-switch-auth-mode")],
)
def test_resume_refuses_changed_env_flags_and_auth_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.delenv(name, raising=False)
    with pytest.raises(AfinarError):
        _run(_cfg(tmp_path), _World(die_on=3))
    monkeypatch.setenv(name, value)
    with pytest.raises(AfinarError, match="agent or judge settings"):
        _run(_cfg(tmp_path, resume=True), _World())
    state = (tmp_path / "out" / "checkpoint" / "state.json").read_text(encoding="utf-8")
    assert "sk-test" not in state


def test_checkpoint_is_protected_from_evaluation_runs(tmp_path: Path) -> None:
    from afinar.workspace_guard import protected_roots_for

    seen: list[bool] = []
    checkpoint = (tmp_path / "out" / "checkpoint").resolve()

    class _Guarded(_World):
        def evaluate(self, candidate_files, *, case_ids=None, arm=None):  # type: ignore[no-untyped-def]
            seen.append(checkpoint in protected_roots_for(tmp_path, tmp_path, ()))
            return super().evaluate(candidate_files, case_ids=case_ids, arm=arm)

    _run(_cfg(tmp_path), _Guarded())
    assert seen and all(seen)
    assert checkpoint not in protected_roots_for(tmp_path, tmp_path, ())


def test_symlinks_in_checkpoint_are_never_written_through(tmp_path: Path) -> None:
    with pytest.raises(AfinarError):
        _run(_cfg(tmp_path), _World(die_on=3))
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    (tmp_path / "out" / "checkpoint" / "state.json.tmp").symlink_to(victim)
    assert _run(_cfg(tmp_path, resume=True), _World()).exit_code == 0
    assert victim.read_text(encoding="utf-8") == "keep me"


def test_symlinked_checkpoint_folder_is_refused(tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "checkpoint").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(AfinarError, match="symlink"):
        _run(_cfg(tmp_path), _World())
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_results_from_a_modified_pack_are_not_saved(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cases = cfg.pack / "evals" / "cases.yaml"
    original = cases.read_text(encoding="utf-8")

    class _Editing(_World):
        def evaluate(self, candidate_files, *, case_ids=None, arm=None):  # type: ignore[no-untyped-def]
            run = super().evaluate(candidate_files, case_ids=case_ids, arm=arm)
            if len(self.live) == 3:
                cases.write_text(original.replace("off-by-one", "fencepost"), encoding="utf-8")
            return run

    with pytest.raises(AfinarError, match="modified during optimize"):
        _run(cfg, _Editing())
    assert _steps(tmp_path) == 2
    cases.write_text(original, encoding="utf-8")
    world = _World()
    assert _run(_cfg(tmp_path, resume=True), world).exit_code == 0
    assert len(world.live) == 7


def test_resume_refuses_lost_owner_execute_bit(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    script = cfg.pack / "scripts" / "run.sh"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)
    with pytest.raises(AfinarError):
        _run(cfg, _World(die_on=3))
    script.chmod(0o655)
    with pytest.raises(AfinarError, match="pack files"):
        _run(_cfg(tmp_path, resume=True), _World())
