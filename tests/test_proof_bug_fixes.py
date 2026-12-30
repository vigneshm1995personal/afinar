"""Regression tests for the Dec 29 proof-round Afinar product bug fixes."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from afinar.case_pack import CaseInput, CasePack, PackCase, suite_from_pack
from afinar.config import get_llm_config
from afinar.engine.task import _stage_workspace
from afinar.filing_gate import evaluate_filing_readiness
from afinar.harness import (
    CursorAgentHarness,
    _agent_prompt,
    _cursor_discover_prompt,
    _cursor_prompt,
    _cursor_used_model,
    _trigger_mode_prompt,
)
from afinar.harness.cursor_env import (
    MACOS_SANDBOX_EXEC,
    build_cursor_seatbelt_profile,
    prepare_cursor_macos_seatbelt,
)
from afinar.ingest import Skill
from afinar.pack.resolve import resolve_input_file
from afinar.pack_schema import ExtraQuestion, JudgeBlock
from afinar.sandbox import LocalSandbox
from afinar.scorers import TriggerEvidence, score_skill_trigger
from afinar.suite import ScorerSpec, TaskSpec
from afinar.wording_facts import attach_wording_questions, compile_wording_rules

# ---------------------------------------------------------------------------
# 1. Trigger mode & no_skill precedence
# ---------------------------------------------------------------------------


def test_judge_graded_case_is_not_forced_into_trigger_mode() -> None:
    pack = CasePack(
        schema=1,
        skill="doc-coauthoring",
        cases=[
            PackCase(
                id="doc-template-given",
                status="pinned",
                prompt="Draft an RFC using the provided template.",
                should_trigger=True,
                judge=JudgeBlock(
                    extra_questions=[
                        ExtraQuestion(
                            id="no_invented_sla",
                            type="predicate",
                            ask="Did the draft avoid inventing SLAs?",
                        )
                    ]
                ),
            ),
            PackCase(
                id="fixture-case",
                status="pinned",
                prompt="Summarize notes.md.",
                should_trigger=True,
                input=CaseInput(files=[{"src": "evals/fixtures/notes.md", "dest": "notes.md"}]),
            ),
            PackCase(
                id="pure-trigger",
                status="pinned",
                prompt="Help me co-author a design doc.",
                should_trigger=True,
            ),
        ],
    )
    spec = suite_from_pack(pack, "skills/doc-coauthoring")
    by_id = {t.id: t for t in spec.tasks}
    assert by_id["doc-template-given"].trigger_mode is False
    assert by_id["fixture-case"].trigger_mode is False
    assert by_id["pure-trigger"].trigger_mode is True


def test_pack_level_judge_prevents_inferred_trigger_mode() -> None:
    pack = CasePack(
        schema=1,
        skill="internal-comms",
        judge=JudgeBlock(
            extra_questions=[
                ExtraQuestion(
                    id="grounded",
                    type="predicate",
                    ask="Are all metrics grounded in the prompt?",
                )
            ]
        ),
        cases=[
            PackCase(
                id="x-3p-no-metrics",
                status="pinned",
                prompt="Write a 3P update for the billing team.",
                should_trigger=True,
            )
        ],
    )
    spec = suite_from_pack(pack, "skills/internal-comms")
    assert spec.tasks[0].trigger_mode is False


def test_no_skill_arm_always_gets_no_skill_prompt_even_when_trigger_mode_true(
    tmp_path: Path,
) -> None:
    skill = Skill(
        path=tmp_path / "demo",
        name="demo",
        description="Demo skill.",
        body="# Demo\n",
    )
    (skill.path).mkdir(parents=True)
    (skill.path / "SKILL.md").write_text("---\nname: demo\ndescription: Demo.\n---\n# Demo\n")
    task = TaskSpec(
        id="t1",
        prompt="Do something.",
        expect_skill="demo",
        trigger_mode=True,
        scorers=[ScorerSpec(type="skill_trigger")],
    )

    class _DummyHarness:
        name = "cursor-agent"

    sandbox = LocalSandbox(tmp_path / "ws")
    _stage_workspace(
        task,
        [skill],
        _DummyHarness(),  # type: ignore[arg-type]
        sandbox,
        root=tmp_path,
        suite_dir=tmp_path / "evals",
        skill_root=skill.path,
        run_config={"skill_arm": "none"},
    )
    assert not (sandbox.workspace / ".skillgate" / "mode").exists()
    selected = json.loads(
        (sandbox.workspace / ".skillgate" / "selected.json").read_text(encoding="utf-8")
    )
    assert selected == {"skill": None}
    prompt = _agent_prompt(sandbox.workspace, task.prompt, [])
    assert "No skill is selected for this check" in prompt
    assert "Skills may be installed under `.skillgate/skills/`" not in prompt


# ---------------------------------------------------------------------------
# 2. macOS cursor-agent confinement
# ---------------------------------------------------------------------------


def test_cursor_prompts_include_workspace_confinement_instruction() -> None:
    skill = Skill(path=Path("."), name="demo", description="Demo skill.", body="# Demo")
    for prompt in (
        _cursor_prompt("Do task", [skill], pinned_skill="demo"),
        _cursor_prompt("Do task", [skill], pinned_skill=None),
        _cursor_discover_prompt("Do task", [skill]),
        _trigger_mode_prompt("Do task"),
    ):
        assert "Stay inside this workspace" in prompt
        assert "outside it" in prompt


def test_seatbelt_profile_denies_home_tmp_and_siblings_and_allows_workspace(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "skillgate-ws"
    ws.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bin = fake_home / ".local" / "bin" / "cursor-agent"
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    profile = build_cursor_seatbelt_profile(ws, str(fake_bin), home_dir=fake_home)
    assert '(deny file-read-data (subpath "/private/tmp"))' in profile
    assert f'(deny file-read-data (subpath "{fake_home.resolve()}"))' in profile
    assert f'(deny file-read-data (subpath "{tmp_path.resolve()}"))' in profile
    assert f'(subpath "{fake_home.resolve()}/.cursor/skills")' in profile
    assert f'(subpath "{fake_home.resolve()}/.cursor/chats")' in profile
    assert f'(allow file-read-data (subpath "{ws.resolve()}"))' in profile
    assert f'(allow file-write* (subpath "{ws.resolve()}"))' in profile


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path(MACOS_SANDBOX_EXEC).is_file(),
    reason="macOS Seatbelt test",
)
def test_macos_seatbelt_blocks_sibling_temp_and_allows_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "skillgate-current"
    sibling = tmp_path / "skillgate-stale"
    ws.mkdir()
    sibling.mkdir()
    (ws / "ok.txt").write_text("INSIDE_OK\n", encoding="utf-8")
    (sibling / "secret.txt").write_text("SIBLING_SECRET\n", encoding="utf-8")

    prefix, extra_env = prepare_cursor_macos_seatbelt(ws, "/bin/cat")
    assert prefix[0] == MACOS_SANDBOX_EXEC
    assert extra_env["TMPDIR"].startswith(str(ws))

    ok_proc = subprocess.run(
        [*prefix, "/bin/cat", str(ws / "ok.txt")],
        cwd=str(ws),
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_proc.returncode == 0
    assert "INSIDE_OK" in ok_proc.stdout

    blocked_proc = subprocess.run(
        [*prefix, "/bin/cat", str(sibling / "secret.txt")],
        cwd=str(ws),
        capture_output=True,
        text=True,
        check=False,
    )
    assert blocked_proc.returncode != 0
    assert "SIBLING_SECRET" not in blocked_proc.stdout
    assert "Operation not permitted" in blocked_proc.stderr


# ---------------------------------------------------------------------------
# 3. Skill trigger scoring (real SKILL.md read not vetoed)
# ---------------------------------------------------------------------------


def test_real_skill_md_read_not_vetoed_by_generic_description() -> None:
    skill = Skill(
        path=Path("/tmp/brainstorming"),
        name="brainstorming",
        description=(
            "You MUST use this before any creative work - creating features, "
            "building components, adding functionality, or modifying behavior."
        ),
        body="# Brainstorming\n",
    )
    task = TaskSpec(
        id="design-billing",
        prompt="Help me design a billing export endpoint for Q4 invoices.",
        expect_skill="brainstorming",
        scorers=[ScorerSpec(type="skill_trigger")],
    )
    # With pre-selected + real SKILL.md read
    ev_both = TriggerEvidence(
        selected_skill="brainstorming",
        read_paths=[".skillgate/skills/brainstorming/SKILL.md"],
    )
    score_both = score_skill_trigger(task, ev_both, skills=[skill])
    assert score_both.passed is True

    # With inferred-from-read only
    ev_read = TriggerEvidence(
        selected_skill=None,
        read_paths=[".skillgate/skills/brainstorming/SKILL.md"],
    )
    score_read = score_skill_trigger(task, ev_read, skills=[skill])
    assert score_read.passed is True

    # Without any SKILL.md read, pre-seeded selection with non-matching description still fails
    ev_seed_only = TriggerEvidence(selected_skill="brainstorming", read_paths=[])
    score_seed = score_skill_trigger(task, ev_seed_only, skills=[skill])
    assert score_seed.passed is False
    assert "description" in score_seed.detail.lower()


# ---------------------------------------------------------------------------
# 4. Wording rules ignore fenced code blocks
# ---------------------------------------------------------------------------


def test_wording_rules_ignore_fenced_yaml_and_json_examples() -> None:
    skill_md = """# Documentation and ADRs

Write concise OpenAPI specs and ADRs.

```yaml
parameters:
  - name: id
    in: path
    required: true
    schema:
      type: string
```

~~~json
{
  "required": true,
  "banned": "example"
}
~~~
"""
    assert compile_wording_rules(skill_md) == []

    from afinar.judge_spec import JudgeSpec, builtin_questions

    spec = JudgeSpec(questions=tuple(builtin_questions()))
    updated = attach_wording_questions(spec, skill_md)
    assert updated.questions == spec.questions


def test_wording_rules_still_compile_prose_outside_fenced_blocks() -> None:
    skill_md = """# Refund handler

```yaml
required: true
```

- Banned phrases: "issued", "processed"
- Required wording: "pending review"
"""
    rules = compile_wording_rules(skill_md)
    pairs = {(r.kind, r.phrase) for r in rules}
    assert ("banned", "issued") in pairs
    assert ("banned", "processed") in pairs
    assert ("required", "pending review") in pairs
    assert ("required", "true") not in pairs


# ---------------------------------------------------------------------------
# 5. delta fixture resolution & cursor-agent model recording
# ---------------------------------------------------------------------------


def test_resolve_input_file_resolves_against_eval_pack_without_symlink(tmp_path: Path) -> None:
    eval_pack = tmp_path / "pack"
    fixture = eval_pack / "evals" / "fixtures" / "sample.txt"
    fixture.parent.mkdir(parents=True)
    fixture.write_text("hello fixture\n", encoding="utf-8")
    (eval_pack / "SKILL.md").write_text("---\nname: demo\ndescription: Demo.\n---\n# After\n")

    baseline_skill = tmp_path / "skill-before"
    baseline_skill.mkdir()
    (baseline_skill / "SKILL.md").write_text("---\nname: demo\ndescription: Demo.\n---\n# Before\n")

    resolved = resolve_input_file(
        "evals/fixtures/sample.txt",
        skill_root=baseline_skill,
        root=tmp_path,
        suite_dir=eval_pack / "evals",
        pack_root=eval_pack,
    )
    assert resolved == fixture.resolve()


def test_cursor_used_model_extracts_from_stream_json_and_falls_back() -> None:
    init_stdout = (
        '{"type":"system","subtype":"init","model":"Composer 2.5"}\n'
        '{"type":"result","subtype":"success","result":"OK"}\n'
    )
    assert _cursor_used_model(init_stdout, None) == "Composer 2.5"

    usage_stdout = (
        '{"type":"system","subtype":"init","model":"auto"}\n'
        '{"type":"result","modelUsage":{"claude-4-sonnet":{"outputTokens":120}}}\n'
    )
    assert _cursor_used_model(usage_stdout, None) == "claude-4-sonnet"
    assert _cursor_used_model("plain text\n", "composer-2.5") == "composer-2.5"
    assert _cursor_used_model("", None) is None


def test_cursor_harness_records_model_on_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = replace(
        get_llm_config(tmp_path),
        cursor_api_key="test-key",
        cursor_model="fallback-model",
    )
    harness = CursorAgentHarness(cfg)
    sandbox = LocalSandbox(tmp_path / "ws")

    monkeypatch.setattr("afinar.harness.bins._resolve_agent_bin", lambda _b: "/usr/bin/true")
    monkeypatch.setattr("afinar.harness.cursor_env.cursor_macos_seatbelt_enabled", lambda: False)

    def _fake_run(_sandbox, _cmd, *, env, timeout):
        del env, timeout
        stdout = (
            '{"type":"system","subtype":"init","model":"Composer 2.5"}\n'
            '{"type":"result","subtype":"success","result":"done"}\n'
        )
        return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr("afinar.harness.agents._sandbox_run", _fake_run)
    res = harness.run(sandbox, "Say hi", [], timeout_sec=30)
    assert res.model == "Composer 2.5"


# ---------------------------------------------------------------------------
# 6. filing-ready stricter gate
# ---------------------------------------------------------------------------


def _write_filing_pack(tmp_path: Path, cases: list[dict], rows: list[dict]) -> Path:
    root = tmp_path / "demo"
    (root / "evals" / "history").mkdir(parents=True)
    (root / "SKILL.md").write_text("---\nname: demo\ndescription: Demo.\n---\n# Demo\n")
    (root / "evals" / "cases.yaml").write_text(
        yaml.safe_dump(
            {
                "schema": 1,
                "skill": "demo",
                "cases": [
                    {"id": c["id"], "status": "pinned", "prompt": "p", "tags": c["tags"]}
                    for c in cases
                ],
            }
        )
    )
    with (root / "evals" / "history" / "20261229.jsonl").open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")
    return root


def _mk_run(run_id: str, arm: str, ts: str, results: dict[str, bool]) -> dict:
    return {
        "ts": ts,
        "kind": "run",
        "run_id": run_id,
        "arm": arm,
        "passed": all(results.values()),
        "report": {
            "tasks": [
                {
                    "id": cid,
                    "passed": ok,
                    "status": "pass" if ok else "fail",
                    "skipped": False,
                    "failures": [],
                    "files": [],
                    "outputs": [
                        {
                            "path": "output/a.md",
                            "present": True,
                            "kind": "text",
                            "size": 5,
                            "body": "hello",
                        }
                    ],
                    "judge": {"status": "ok"},
                }
                for cid, ok in results.items()
            ]
        },
        "error": None,
    }


def test_filing_ready_rejects_zero_of_three_guard(tmp_path: Path) -> None:
    rows = [
        _mk_run(f"b{i}", "before", f"2026-12-29T10:00:0{i}+00:00", {"g": False, "t": False})
        for i in range(1, 4)
    ] + [
        _mk_run(f"a{i}", "after", f"2026-12-29T11:00:0{i}+00:00", {"g": False, "t": True})
        for i in range(1, 4)
    ]
    root = _write_filing_pack(
        tmp_path,
        [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}],
        rows,
    )
    report = evaluate_filing_readiness(root)
    assert report.ready is False
    assert report.guard.ok is False
    assert any("below the 2/3 minimum floor" in r for r in report.reasons)


def test_filing_ready_rejects_marginal_one_of_nine_trap_lift(tmp_path: Path) -> None:
    rows = [
        _mk_run(
            f"b{i}",
            "before",
            f"2026-12-29T10:00:0{i}+00:00",
            {"g": True, "t1": False, "t2": False, "t3": False},
        )
        for i in range(1, 4)
    ] + [
        _mk_run(
            f"a{i}",
            "after",
            f"2026-12-29T11:00:0{i}+00:00",
            {"g": True, "t1": i == 1, "t2": False, "t3": False},
        )
        for i in range(1, 4)
    ]
    root = _write_filing_pack(
        tmp_path,
        [
            {"id": "g", "tags": ["guard"]},
            {"id": "t1", "tags": ["trap"]},
            {"id": "t2", "tags": ["trap"]},
            {"id": "t3", "tags": ["trap"]},
        ],
        rows,
    )
    report = evaluate_filing_readiness(root)
    assert report.ready is False
    assert report.guard.ok is True
    assert any("no previously failing trap passes consistently" in r for r in report.reasons)


def test_filing_ready_accepts_consistent_fix_on_previously_failing_trap(tmp_path: Path) -> None:
    rows = [
        _mk_run(
            f"b{i}",
            "before",
            f"2026-12-29T10:00:0{i}+00:00",
            {"g": True, "t1": False, "t2": False},
        )
        for i in range(1, 4)
    ] + [
        _mk_run(
            f"a{i}",
            "after",
            f"2026-12-29T11:00:0{i}+00:00",
            {"g": i <= 2, "t1": i <= 2, "t2": False},
        )
        for i in range(1, 4)
    ]
    # Note: g went 3/3 -> 2/3 which is a regression; test g 2/3 -> 2/3 and t1 0/3 -> 2/3
    rows[2]["report"]["tasks"][0]["passed"] = False
    rows[2]["report"]["tasks"][0]["status"] = "fail"
    root = _write_filing_pack(
        tmp_path,
        [
            {"id": "g", "tags": ["guard"]},
            {"id": "t1", "tags": ["trap"]},
            {"id": "t2", "tags": ["trap"]},
        ],
        rows,
    )
    report = evaluate_filing_readiness(root)
    assert report.ready is True
    assert report.reasons == []
