from __future__ import annotations

from pathlib import Path

from afinar.engine.verdict import _run_outcome_judge
from afinar.harness import HarnessResult
from afinar.scorers import RunArtifacts, TriggerEvidence
from afinar.suite import FileCopy, TaskSpec
from afinar.workspace_outputs import snapshot_workspace


class _RecordingJudge:
    name = "recording"

    def __init__(self) -> None:
        self.kwargs: dict = {}

    def judge(self, goal: str, artifacts: list, transcript_tail: str, **kwargs: object) -> dict:
        del goal, artifacts, transcript_tail
        self.kwargs = dict(kwargs)
        return {"status": "skip", "passed": None}

    def explain_fail(self, reasons: list[str], **kwargs: object) -> None:
        del reasons, kwargs
        return None


def test_run_outcome_judge_passes_supplied_inputs(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "diff.txt").write_text("Diff: 3 files changed", encoding="utf-8")
    baseline = snapshot_workspace(ws)
    task = TaskSpec(
        id="pr-given",
        prompt="Summarize the diff",
        expect_skill="demo",
        files=[FileCopy(src="evals/fixtures/diff.txt", dest="diff.txt")],
        scorers=[],
    )
    rec = _RecordingJudge()
    trigger = TriggerEvidence(selected_skill="demo")
    _run_outcome_judge(
        task,
        RunArtifacts(workspace=ws, trigger=trigger),
        HarnessResult(trigger=trigger, transcript="", spans=[]),
        [],
        "claude",
        judge=rec,
        file_baseline=baseline,
    )
    supplied = rec.kwargs["supplied_inputs"]
    assert supplied["prompt"] == "Summarize the diff"
    assert supplied["files"][0]["text"] == "Diff: 3 files changed"


def test_run_outcome_judge_excludes_goldens_from_supplied_inputs(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "diff.txt").write_text("Diff: 3 files changed", encoding="utf-8")
    (ws / "want.txt").write_text("golden", encoding="utf-8")
    baseline = snapshot_workspace(ws)
    task = TaskSpec(
        id="pr-given",
        prompt="Summarize the diff",
        expect_skill="demo",
        files=[
            FileCopy(src="evals/fixtures/diff.txt", dest="diff.txt"),
            FileCopy(src="evals/goldens/want.txt", dest="want.txt"),
        ],
        scorers=[],
    )
    rec = _RecordingJudge()
    trigger = TriggerEvidence(selected_skill="demo")
    _run_outcome_judge(
        task,
        RunArtifacts(workspace=ws, trigger=trigger),
        HarnessResult(trigger=trigger, transcript="", spans=[]),
        [],
        "claude",
        judge=rec,
        file_baseline=baseline,
    )
    paths = [row["path"] for row in rec.kwargs["supplied_inputs"]["files"]]
    assert "want.txt" not in paths
