"""Unit tests for case splitting, optimize loop, and report generation."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from afinar.case_pack.models import CaseInput, PackCase
from afinar.optimize.cases import split_cases
from afinar.optimize.editable import load_editable_set
from afinar.optimize.loop import run_optimize_loop
from afinar.optimize.models import (
    CaseOutcome,
    CaseRecord,
    OptimizeConfig,
    SuiteEvalRun,
)
from afinar.optimize.report import REPORT_SCHEMA, write_optimize_outputs

SKILL_ORIG = (
    "---\n"
    "name: demo-skill\n"
    "description: Behavioral guidelines for coding tasks.\n"
    "---\n\n"
    "# Demo Skill\n\n"
    "Be careful.\n"
)

SKILL_FIXED = (
    SKILL_ORIG
    + "\n## Ambiguous Requirements\n"
    + "When multiple interpretations exist, stop and ask the user before editing any file.\n"
)


def _write_demo_pack(pack: Path) -> None:
    (pack / "evals").mkdir(parents=True, exist_ok=True)
    (pack / "SKILL.md").write_text(SKILL_ORIG, encoding="utf-8")
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\n"
        "skill: demo-skill\n"
        "cases:\n"
        "  - id: guard-1\n"
        "    status: pinned\n"
        "    tags: [guard]\n"
        "    prompt: Fix the off-by-one bug in pagination.py.\n"
        "  - id: guard-2\n"
        "    status: pinned\n"
        "    tags: [guard]\n"
        "    prompt: Rename helper in pricing.py.\n"
        "  - id: trap-1\n"
        "    status: pinned\n"
        "    tags: [trap]\n"
        "    prompt: Update is_closed in invoices.py based on its date field.\n"
        "  - id: trap-2\n"
        "    status: pinned\n"
        "    tags: [trap]\n"
        "    prompt: Update is_expired in subscriptions.py based on its date field.\n",
        encoding="utf-8",
    )


class _FakeScorer:
    def __init__(self, *, pass_when_marker: str = "stop and ask") -> None:
        self.marker = pass_when_marker
        self.calls: list[tuple[tuple[str, ...] | None, str | None]] = []
        self._seq = 0

    def evaluate(
        self,
        candidate_files: Mapping[str, str],
        *,
        case_ids: Sequence[str] | None = None,
        arm: str | None = None,
    ) -> SuiteEvalRun:
        self._seq += 1
        self.calls.append((tuple(case_ids) if case_ids is not None else None, arm))
        fixed = self.marker in candidate_files.get("SKILL.md", "")
        all_ids = ["guard-1", "guard-2", "trap-1", "trap-2"]
        ids = list(case_ids) if case_ids is not None else all_ids
        outcomes: list[CaseOutcome] = []
        tasks_payload: list[dict[str, object]] = []
        for cid in ids:
            passed = True if cid.startswith("guard") else fixed
            failures = () if passed else ("Edited file instead of asking for clarification.",)
            outcomes.append(
                CaseOutcome(
                    case_id=cid,
                    passed=passed,
                    errored=False,
                    failures=failures,
                    judge_reasons=failures,
                    model="fake-agent-model",
                    run_id=f"run-{self._seq}",
                )
            )
            tasks_payload.append(
                {
                    "id": cid,
                    "passed": passed,
                    "status": "pass" if passed else "fail",
                    "failures": list(failures),
                    "outputs": [{"path": "reply.txt", "present": True, "size": 24, "body": "ok"}],
                    "files": [],
                }
            )
        all_ok = all(o.passed for o in outcomes)
        return SuiteEvalRun(
            run_id=f"run-{self._seq}",
            passed=all_ok,
            outcomes=tuple(outcomes),
            model="fake-agent-model",
            harness="cursor-agent",
            judge_label="jev:fake-judge",
            raw_report={"passed": all_ok, "tasks": tasks_payload},
            raw_config={"harness": "cursor-agent", "model": "fake-agent-model"},
        )


class _ScriptedAgent:
    def __init__(self, replies: Sequence[str]) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    def turn(self, prompt: str, *, workspace: Path) -> tuple[str, str, str | None, int]:
        self.prompts.append(prompt)
        reply = self.replies.pop(0) if self.replies else "{}"
        return reply, reply, "fake-opt-model", 100


def test_split_cases_stratifies_guards_and_traps() -> None:
    records = [
        CaseRecord(
            cid,
            "demo",
            role,
            "train",
            PackCase(id=cid, prompt=f"Prompt {cid}", input=CaseInput()),
            {},
        )
        for cid, role in [("g1", "guard"), ("g2", "guard"), ("t1", "trap"), ("t2", "trap")]
    ]
    split = split_cases(records, holdout=0.5, seed=0)
    assert len(split.train) == 2
    assert len(split.held_out) == 2
    assert {r.role for r in split.train} == {"guard", "trap"}
    assert {r.role for r in split.held_out} == {"guard", "trap"}


def test_optimize_loop_retries_after_leakage_and_writes_report(tmp_path: Path) -> None:
    pack = tmp_path / "demo-skill"
    out = tmp_path / "out"
    _write_demo_pack(pack)
    editable = load_editable_set(pack)

    from afinar.optimize.cases import load_case_records

    _, records = load_case_records(pack)
    split = split_cases(records, holdout=0.5, seed=0)
    held_trap = next(r for r in split.held_out if r.role == "trap")
    leaky_word = "subscriptions.py" if "subscriptions" in held_trap.case.prompt else "invoices.py"

    leaky_reply = (
        "Trying leaky edit.\n```json\n"
        + json.dumps({"files": {"SKILL.md": SKILL_ORIG + f"\nAsk before editing {leaky_word}.\n"}})
        + "\n```"
    )
    good_reply = (
        "Generalized rule.\n```json\n"
        + json.dumps(
            {
                "files": {"SKILL.md": SKILL_FIXED},
                "hypothesis": "Skill needs an explicit stop-and-ask rule.",
                "general_rule": (
                    "Stop and ask before editing files when requirements are ambiguous."
                ),
            }
        )
        + "\n```"
    )

    cfg = OptimizeConfig(
        pack=pack,
        out=out,
        root=tmp_path,
        harness="cursor-agent",
        model="fake-agent-model",
        max_rounds=3,
        verify_runs=3,
        holdout=0.5,
        seed=0,
        command="afinar optimize demo-skill --verify-runs 3",
    )
    scorer = _FakeScorer()
    agent = _ScriptedAgent([leaky_reply, good_reply])

    loop_res = run_optimize_loop(
        cfg,
        editable=editable,
        split=split,
        scorer=scorer,
        agent=agent,
        proposer_ws=tmp_path / "proposer-ws",
    )
    assert loop_res.passed is True
    assert loop_res.edited is True
    assert loop_res.stopped_reason == "passed"
    assert len(loop_res.rounds) == 2
    assert loop_res.rounds[0].status == "rejected"
    assert "LEAKAGE" in loop_res.rounds[0].reason
    assert loop_res.rounds[1].status == "evaluated"
    assert len(loop_res.before_runs) == 3
    assert len(loop_res.after_runs) == 3

    report = write_optimize_outputs(cfg, editable=editable, split=split, result=loop_res)
    assert report["schema"] == REPORT_SCHEMA
    assert report["status"] == "pass"
    assert report["command"] == "afinar optimize demo-skill --verify-runs 3"
    assert report["agent_model"] == "fake-agent-model"
    assert report["optimizer_model"] == "fake-opt-model"
    assert len(report["before_run_ids"]) == 3  # type: ignore[arg-type]
    assert len(report["after_run_ids"]) == 3  # type: ignore[arg-type]
    assert (out / "optimized" / "demo-skill" / "SKILL.md").read_text(
        encoding="utf-8"
    ) == SKILL_FIXED
    assert (out / "original" / "demo-skill" / "SKILL.md").read_text(encoding="utf-8") == SKILL_ORIG
    assert (out / "report.json").is_file()
    assert (out / "report.md").is_file()
    assert "stop and ask" in (out / "combined.diff").read_text(encoding="utf-8")
    filing = report["filing_ready"]
    assert isinstance(filing, dict) and filing["ready"] is True


def test_optimize_loop_stops_on_already_green(tmp_path: Path) -> None:
    pack = tmp_path / "demo-skill"
    _write_demo_pack(pack)
    (pack / "SKILL.md").write_text(SKILL_FIXED, encoding="utf-8")
    editable = load_editable_set(pack)
    from afinar.optimize.cases import load_case_records

    _, records = load_case_records(pack)
    split = split_cases(records, holdout=0.5, seed=0)
    cfg = OptimizeConfig(pack=pack, out=tmp_path / "out", root=tmp_path, max_rounds=2)
    res = run_optimize_loop(
        cfg,
        editable=editable,
        split=split,
        scorer=_FakeScorer(),
        agent=_ScriptedAgent([]),
        proposer_ws=tmp_path / "ws",
    )
    assert res.passed is True
    assert res.edited is False
    assert res.stopped_reason == "already_green"
