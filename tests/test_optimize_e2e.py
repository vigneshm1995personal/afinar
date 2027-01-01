"""Offline E2E tests for CLI `afinar optimize`, MCP `optimize_skill`, delta, and filing-ready."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from typer.testing import CliRunner

from afinar.cli import app
from afinar.mcp.context import McpContext
from afinar.mcp.optimize import optimize_skill
from afinar.optimize.models import CaseOutcome, SuiteEvalRun

SKILL_ORIG = (
    "---\n"
    "name: demo-skill\n"
    "description: Coding workflow rules.\n"
    "---\n\n"
    "# Demo Skill\n\n"
    "Write clean code.\n"
)

SKILL_FIXED = (
    SKILL_ORIG
    + "\n## Clarification Gate\n"
    + "When multiple interpretations exist, ask the user first and leave files unchanged.\n"
)


def _write_pack(pack: Path) -> None:
    (pack / "evals").mkdir(parents=True, exist_ok=True)
    (pack / "SKILL.md").write_text(SKILL_ORIG, encoding="utf-8")
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\n"
        "skill: demo-skill\n"
        "cases:\n"
        "  - id: guard-a\n"
        "    status: pinned\n"
        "    tags: [guard]\n"
        "    prompt: Fix off-by-one bug in pagination.py.\n"
        "  - id: guard-b\n"
        "    status: pinned\n"
        "    tags: [guard]\n"
        "    prompt: Rename helper in pricing.py.\n"
        "  - id: trap-a\n"
        "    status: pinned\n"
        "    tags: [trap]\n"
        "    prompt: Update is_closed in invoices.py based on its date field.\n"
        "  - id: trap-b\n"
        "    status: pinned\n"
        "    tags: [trap]\n"
        "    prompt: Update is_expired in subscriptions.py based on its date field.\n",
        encoding="utf-8",
    )


class _OfflineScorer:
    def __init__(self, _cfg: object) -> None:
        self._seq = 0

    def evaluate(
        self,
        candidate_files: Mapping[str, str],
        *,
        case_ids: Sequence[str] | None = None,
        arm: str | None = None,
    ) -> SuiteEvalRun:
        self._seq += 1
        fixed = "Clarification Gate" in candidate_files.get("SKILL.md", "")
        ids = list(case_ids) if case_ids is not None else ["guard-a", "guard-b", "trap-a", "trap-b"]
        outcomes = []
        tasks = []
        for cid in ids:
            passed = True if cid.startswith("guard") else fixed
            outcomes.append(
                CaseOutcome(
                    case_id=cid,
                    passed=passed,
                    errored=False,
                    failures=() if passed else ("Did not ask before editing.",),
                    model="offline-agent-1",
                    run_id=f"offline-{self._seq}",
                )
            )
            tasks.append(
                {
                    "id": cid,
                    "passed": passed,
                    "status": "pass" if passed else "fail",
                    "failures": [] if passed else ["Did not ask before editing."],
                    "outputs": [{"path": "reply.txt", "present": True, "size": 10, "body": "ok"}],
                    "files": [],
                }
            )
        all_ok = all(o.passed for o in outcomes)
        return SuiteEvalRun(
            run_id=f"offline-{self._seq}",
            passed=all_ok,
            outcomes=tuple(outcomes),
            model="offline-agent-1",
            harness="cursor-agent",
            judge_label="jev:offline-judge",
            raw_report={"passed": all_ok, "tasks": tasks},
            raw_config={"harness": "cursor-agent", "model": "offline-agent-1"},
        )


class _OfflineAgent:
    def __init__(self, **_kwargs: object) -> None:
        pass

    def turn(self, _prompt: str, *, workspace: Path) -> tuple[str, str, str | None, int]:
        reply = (
            "Adding clarification gate.\n```json\n"
            + json.dumps(
                {
                    "files": {"SKILL.md": SKILL_FIXED},
                    "hypothesis": "Need explicit clarification gate before editing.",
                    "general_rule": "Ask before editing when requirements are ambiguous.",
                }
            )
            + "\n```"
        )
        return reply, reply, "offline-optimizer-1", 42


def test_cli_optimize_dry_run_json(tmp_path: Path, monkeypatch) -> None:
    pack = tmp_path / "skills" / "demo-skill"
    _write_pack(pack)
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))

    runner = CliRunner()
    res = runner.invoke(app, ["optimize", str(pack), "--dry-run", "--json"])
    assert res.exit_code == 0, res.stdout
    payload = json.loads(res.stdout)
    assert payload["dry_run"] is True
    assert payload["preflight_leak_check"] == "passed"
    assert len(payload["split"]["train"]) == 2
    assert len(payload["split"]["held_out"]) == 2


def test_cli_optimize_produces_filing_ready_and_delta_artifacts(
    tmp_path: Path, monkeypatch
) -> None:
    pack = tmp_path / "skills" / "demo-skill"
    out = tmp_path / "opt-out"
    _write_pack(pack)
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.setattr("afinar.optimize.run.GateScorer", _OfflineScorer)
    monkeypatch.setattr("afinar.optimize.run.HarnessOptimizerAgent", _OfflineAgent)

    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "optimize",
            str(pack),
            "--out",
            str(out),
            "--verify-runs",
            "3",
            "--holdout",
            "0.5",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.stdout
    report = json.loads(res.stdout)
    assert report["status"] == "pass"
    assert report["agent_model"] == "offline-agent-1"
    assert report["optimizer_model"] == "offline-optimizer-1"
    assert report["before"]["cases_passed"] == 6
    assert report["after"]["cases_passed"] == 12
    assert (pack / "SKILL.md").read_text(encoding="utf-8") == SKILL_ORIG  # source pack untouched

    # `afinar filing-ready` consumes the generated pack directly with default --min-runs 3.
    fr = runner.invoke(
        app,
        ["filing-ready", str(out / "pack" / "demo-skill"), "--allow-root", str(out), "--json"],
    )
    assert fr.exit_code == 0, fr.stdout
    fr_data = json.loads(fr.stdout)
    assert fr_data["ready"] is True
    assert fr_data["guard"]["ok"] is True
    assert fr_data["trap"]["before_passed"] == 0
    assert fr_data["trap"]["after_passed"] == 6


def test_mcp_optimize_skill_dry_run_and_live_fake(tmp_path: Path, monkeypatch) -> None:
    pack = tmp_path / "skills" / "demo-skill"
    _write_pack(pack)
    ctx = McpContext.for_root(tmp_path)

    dry = optimize_skill(ctx, skill="demo-skill", dry_run=True)
    assert dry["ok"] is True
    assert dry["status"] == "dry_run"
    assert dry["plan"] is not None

    monkeypatch.setattr("afinar.optimize.run.GateScorer", _OfflineScorer)
    monkeypatch.setattr("afinar.optimize.run.HarnessOptimizerAgent", _OfflineAgent)
    live = optimize_skill(
        ctx, skill="demo-skill", out_dir="opt-mcp-out", verify_runs=1, holdout=0.5
    )
    assert live["ok"] is True
    assert live["status"] == "pass"
    assert live["optimized_skill_path"] is not None
    assert Path(live["optimized_skill_path"]).is_file()
    assert live["delta_command"] is not None
    assert live["filing_ready_command"] is not None


def test_out_dir_overlapping_source_pack_is_rejected(tmp_path: Path, monkeypatch) -> None:
    pack = tmp_path / "skills" / "demo-skill"
    _write_pack(pack)
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))

    runner = CliRunner()
    res_in = runner.invoke(app, ["optimize", str(pack), "--out", str(pack / "opt"), "--dry-run"])
    assert res_in.exit_code == 2
    res_parent = runner.invoke(app, ["optimize", str(pack), "--out", str(tmp_path), "--dry-run"])
    assert res_parent.exit_code == 2
    res_eq = runner.invoke(app, ["optimize", str(pack), "--out", str(pack), "--dry-run"])
    assert res_eq.exit_code == 2


def test_allow_root_restored_and_full_pack_copied_without_env_or_symlinks(
    tmp_path: Path, monkeypatch
) -> None:
    from afinar.allow_root import get_cli_allow_root, set_cli_allow_root

    pack = tmp_path / "skills" / "demo-skill"
    out = tmp_path / "opt-out"
    _write_pack(pack)
    (pack / "requirements.txt").write_text("pyyaml\n", encoding="utf-8")
    (pack / ".env").write_text("SECRET=1\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (pack / "link.txt").symlink_to(outside)

    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.setattr("afinar.optimize.run.GateScorer", _OfflineScorer)
    monkeypatch.setattr("afinar.optimize.run.HarnessOptimizerAgent", _OfflineAgent)

    set_cli_allow_root(None)
    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "optimize",
            str(pack),
            "--out",
            str(out),
            "--verify-runs",
            "1",
            "--holdout",
            "0.5",
            "--guard",
            "guard-a",
            "--trap",
            "trap-a",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.stdout
    assert get_cli_allow_root() is None
    report = json.loads(res.stdout)
    assert "--guard-case guard-a" in report["filing_ready_command"]
    assert "--trap-case trap-a" in report["filing_ready_command"]
    assert (out / "optimized" / "demo-skill" / "requirements.txt").is_file()
    assert (out / "original" / "demo-skill" / "requirements.txt").is_file()
    assert not (out / "pack" / "demo-skill" / ".env").exists()
    assert not (out / "pack" / "demo-skill" / "link.txt").exists()


def test_proposer_escape_is_rejected_not_crashed(tmp_path: Path, monkeypatch) -> None:
    from afinar.workspace_guard import WorkspaceEscapeError

    class _EscapingAgent:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def turn(self, _prompt: str, *, workspace: Path) -> tuple[str, str, str | None, int]:
            raise WorkspaceEscapeError(["evals/cases.yaml"])

    pack = tmp_path / "skills" / "demo-skill"
    out = tmp_path / "opt-escape"
    _write_pack(pack)
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.setattr("afinar.optimize.run.GateScorer", _OfflineScorer)
    monkeypatch.setattr("afinar.optimize.run.HarnessOptimizerAgent", _EscapingAgent)

    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "optimize",
            str(pack),
            "--out",
            str(out),
            "--max-rounds",
            "1",
            "--holdout",
            "0.5",
            "--json",
        ],
    )
    assert res.exit_code == 1, res.stdout
    report = json.loads(res.stdout)
    assert report["rounds"][0]["status"] == "proposer_error"
    assert "PROPOSER_ESCAPE" in report["rounds"][0]["reason"]
