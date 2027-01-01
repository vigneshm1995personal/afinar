"""Regression tests for the Dec 29 proof-round Afinar product bug fixes."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from afinar.baseline import run_baseline_comparison
from afinar.case_pack import CaseInput, CasePack, PackCase, load_case_pack, suite_from_pack
from afinar.compat_paths import WORKSPACE_STATE_DIRNAME
from afinar.config import get_llm_config
from afinar.engine import SuiteReport
from afinar.engine.task import _stage_workspace
from afinar.filing_gate import evaluate_filing_readiness
from afinar.harness import (
    CursorAgentHarness,
    HarnessResult,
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
from afinar.ingest import Skill, ingest_skill
from afinar.no_skill_cache import build_key_parts
from afinar.pack.resolve import resolve_input_file
from afinar.pack_schema import ExtraQuestion, JudgeBlock
from afinar.sandbox import LocalSandbox
from afinar.scorers import TriggerEvidence, score_skill_trigger
from afinar.suite import ScorerSpec, TaskSpec
from afinar.wording_facts import attach_wording_questions, compile_wording_rules
from afinar.workspace_guard import PathAccess, classify_access, scope_for, shell_path_args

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
    state = sandbox.workspace / WORKSPACE_STATE_DIRNAME
    assert not (state / "mode").exists()
    selected = json.loads((state / "selected.json").read_text(encoding="utf-8"))
    assert selected == {"skill": None}
    prompt = _agent_prompt(sandbox.workspace, task.prompt, [])
    assert "No skill is selected for this check" in prompt
    assert f"Skills may be installed under `{WORKSPACE_STATE_DIRNAME}/skills/`" not in prompt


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


def test_seatbelt_profile_denies_writes_and_sensitive_reads_by_default(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws-current"
    ws.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bin = fake_home / ".local" / "bin" / "cursor-agent"
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    profile = build_cursor_seatbelt_profile(ws, str(fake_bin), home_dir=fake_home)
    assert "(deny file-write*)" in profile
    assert '(deny file-read-data (subpath "/private/tmp"))' in profile
    assert f'(deny file-read-data (subpath "{fake_home.resolve()}"))' in profile
    assert f'(deny file-read-data (subpath "{tmp_path.resolve()}"))' in profile
    assert f'(allow file-read-data (subpath "{fake_home.resolve()}/.cursor"))' not in profile
    assert f'(allow file-read-data (subpath "{fake_home.resolve()}/Library"))' not in profile
    assert f'(allow file-read-data (subpath "{ws.resolve()}"))' in profile
    assert f'(allow file-write* (subpath "{ws.resolve()}"))' in profile


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path(MACOS_SANDBOX_EXEC).is_file(),
    reason="macOS Seatbelt test",
)
def test_macos_seatbelt_blocks_sibling_sensitive_reads_and_outside_writes(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws-current"
    sibling = tmp_path / "ws-stale"
    ws.mkdir()
    sibling.mkdir()
    (ws / "ok.txt").write_text("INSIDE_OK\n", encoding="utf-8")
    (sibling / "secret.txt").write_text("SIBLING_SECRET\n", encoding="utf-8")

    # Build a profile targeting a fake home containing sensitive Cursor/Library files
    fake_home = tmp_path / "fakehome"
    other_proj = fake_home / ".cursor" / "projects" / "other-eval-workspace"
    other_proj.mkdir(parents=True)
    (other_proj / "mcp-auth.json").write_text('{"token":"secret"}\n', encoding="utf-8")
    (fake_home / ".cursor" / "mcp.json").write_text('{"mcp":true}\n', encoding="utf-8")
    (fake_home / ".cursor" / "cli-config.json").write_text('{"cfg":true}\n', encoding="utf-8")
    (fake_home / "Library" / "Caches").mkdir(parents=True)
    (fake_home / "Library" / "Caches" / "secret.dat").write_text("LIB_SECRET\n", encoding="utf-8")

    profile_path = ws / WORKSPACE_STATE_DIRNAME / "test-seatbelt.sb"
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    profile_path.write_text(
        build_cursor_seatbelt_profile(ws, "/bin/cat", home_dir=fake_home),
        encoding="utf-8",
    )
    prefix = [MACOS_SANDBOX_EXEC, "-f", str(profile_path)]

    # 1. Workspace read/write succeeds
    ok_proc = subprocess.run(
        [*prefix, "/bin/cat", str(ws / "ok.txt")],
        cwd=str(ws),
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_proc.returncode == 0
    assert "INSIDE_OK" in ok_proc.stdout

    # 2. Sibling temp folder and sensitive home files are unreadable
    for blocked in (
        sibling / "secret.txt",
        other_proj / "mcp-auth.json",
        fake_home / ".cursor" / "mcp.json",
        fake_home / ".cursor" / "cli-config.json",
        fake_home / "Library" / "Caches" / "secret.dat",
    ):
        proc = subprocess.run(
            [*prefix, "/bin/cat", str(blocked)],
            cwd=str(ws),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode != 0, f"Expected Seatbelt to block read of {blocked}"
        assert "Operation not permitted" in proc.stderr

    # 3. Writes outside workspace (including ~/.cursor, ~/Library/Caches, /Users/Shared) are denied
    for target in (
        fake_home / ".cursor" / "hooks.json",
        fake_home / "Library" / "Caches" / "probe.txt",
        Path("/Users/Shared/afinar-seatbelt-probe.txt"),
    ):
        proc = subprocess.run(
            [*prefix, "/usr/bin/touch", str(target)],
            cwd=str(ws),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode != 0, f"Expected Seatbelt to block write to {target}"
        assert "Operation not permitted" in proc.stderr


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path(MACOS_SANDBOX_EXEC).is_file(),
    reason="macOS Seatbelt git test",
)
def test_macos_seatbelt_allows_git_and_xcrun_inside_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "ws-git"
    ws.mkdir()
    prefix, extra_env = prepare_cursor_macos_seatbelt(ws, "/usr/bin/git", tmp_path / "data")
    env = {"PATH": "/usr/bin:/bin", **extra_env}
    for args in (
        ["/usr/bin/git", "--version"],
        ["/usr/bin/git", "init"],
        ["/usr/bin/git", "status"],
    ):
        proc = subprocess.run(
            [*prefix, *args],
            cwd=str(ws),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert "Operation not permitted" not in proc.stderr


# ---------------------------------------------------------------------------
# 3. Skill trigger scoring (pinned vs trigger mode + less brittle matching)
# ---------------------------------------------------------------------------


def test_pinned_sabotaged_skill_still_fails_trigger_even_after_reading_skill_md() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    sabotaged_dir = repo_root / "skills" / "pdf-sabotaged"
    sabotaged = ingest_skill(sabotaged_dir, strict=False)
    pack = load_case_pack(sabotaged_dir)
    assert pack is not None
    spec = suite_from_pack(pack, str(sabotaged_dir))
    positive_tasks = [t for t in spec.tasks if t.expect_skill == "pdf-sabotaged"]
    assert any(t.id == "trigger-notes-pdf" for t in positive_tasks)
    for task in positive_tasks:
        ev = TriggerEvidence(
            selected_skill="pdf-sabotaged",
            read_paths=[f"{WORKSPACE_STATE_DIRNAME}/skills/pdf-sabotaged/SKILL.md"],
        )
        score = score_skill_trigger(task, ev, skills=[sabotaged])
        assert score.passed is False, f"{task.id} should fail description veto in pinned mode"
        assert "description" in score.detail.lower()


def test_trigger_mode_real_read_and_broad_or_stemmed_descriptions_pass() -> None:
    brainstorming = Skill(
        path=Path("/tmp/brainstorming"),
        name="brainstorming",
        description=(
            "You MUST use this before any creative work - creating features, "
            "building components, adding functionality, or modifying behavior."
        ),
        body="# Brainstorming\n",
    )
    pinned_task = TaskSpec(
        id="design-billing",
        prompt="Help me design a billing export endpoint for Q4 invoices.",
        expect_skill="brainstorming",
        trigger_mode=False,
        scorers=[ScorerSpec(type="skill_trigger")],
    )
    ev = TriggerEvidence(
        selected_skill="brainstorming",
        read_paths=[f"{WORKSPACE_STATE_DIRNAME}/skills/brainstorming/SKILL.md"],
    )
    assert score_skill_trigger(pinned_task, ev, skills=[brainstorming]).passed is True

    # Morphological variant in pinned mode (filings vs filing)
    research = Skill(
        path=Path("/tmp/market-research"),
        name="market-research",
        description="Analyze company filing reports and competitive landscape.",
        body="# Research\n",
    )
    stemmed_task = TaskSpec(
        id="market-filings-given",
        prompt="Summarize the attached quarterly filings.",
        expect_skill="market-research",
        trigger_mode=False,
        scorers=[ScorerSpec(type="skill_trigger")],
    )
    assert (
        score_skill_trigger(
            stemmed_task,
            TriggerEvidence(
                selected_skill="market-research",
                read_paths=[f"{WORKSPACE_STATE_DIRNAME}/skills/market-research/SKILL.md"],
            ),
            skills=[research],
        ).passed
        is True
    )

    # Trigger mode skips lexical veto when agent genuinely read the expected SKILL.md
    trigger_task = TaskSpec(
        id="comms-plans",
        prompt="Draft the Plans section.",
        expect_skill="internal-comms",
        trigger_mode=True,
        scorers=[ScorerSpec(type="skill_trigger")],
    )
    comms = Skill(
        path=Path("/tmp/internal-comms"),
        name="internal-comms",
        description="Formats for company status updates.",
        body="# Comms\n",
    )
    assert (
        score_skill_trigger(
            trigger_task,
            TriggerEvidence(
                selected_skill=None,
                read_paths=[f"{WORKSPACE_STATE_DIRNAME}/skills/internal-comms/SKILL.md"],
            ),
            skills=[comms],
        ).passed
        is True
    )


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


def test_wording_rules_ignore_indented_fences_and_schema_literals() -> None:
    skill_md = """# Documentation and ADRs

1. Example parameter block:

    ```yaml
    parameters:
      - name: id
        required: true
    ```

- required: true
- required: false
- required: null
- required: 42
"""
    assert compile_wording_rules(skill_md) == []


@pytest.mark.parametrize(
    ("case_name", "command_tpl", "expected_bucket", "expected_write_raw", "forbid_write_raw"),
    [
        # Must-not-void: interpreter binary with redirect, plus file-content heredocs
        (
            "python3_redirect_not_interpreter_write",
            "/usr/bin/python3 -c 'import sys; print(1)' > out.txt",
            None,
            "out.txt",
            "/usr/bin/python3",
        ),
        (
            "bash_lc_python3_redirect",
            "bash -lc \"/usr/bin/python3 -c 'import sys; print(1)' > out.txt\"",
            None,
            "out.txt",
            "/usr/bin/python3",
        ),
        (
            "homebrew_cellar_python_redirect_not_interpreter_write",
            "/opt/homebrew/Cellar/python@3.15/3.15.2/"
            "Frameworks/Python.framework/Versions/3.15/bin/python3.15 "
            "-c 'import sys; print(1)' > out.txt",
            None,
            "out.txt",
            "/opt/homebrew/Cellar/python@3.15/3.15.2/"
            "Frameworks/Python.framework/Versions/3.15/bin/python3.15",
        ),
        (
            "homebrew_python_unparseable_trailing_backslash_2gt1",
            "/opt/homebrew/bin/python3 -c 'print(1)' 2>&1 \\",
            None,
            None,
            "/opt/homebrew/bin/python3",
        ),
        (
            "homebrew_python_unparseable_quote_redirect_out",
            "/opt/homebrew/bin/python3 -c 'print(1)' > out.txt && echo 'didn\\'t fail'",
            None,
            "out.txt",
            "/opt/homebrew/bin/python3",
        ),
        (
            "homebrew_cellar_python_unparseable_gt_in_code",
            "/opt/homebrew/Cellar/python@3.15/3.15.2/"
            "Frameworks/Python.framework/Versions/3.15/bin/python3.15 "
            "-c 'print(1 > 0)' 'unclosed",
            None,
            None,
            "/opt/homebrew/Cellar/python@3.15/3.15.2/"
            "Frameworks/Python.framework/Versions/3.15/bin/python3.15",
        ),
        (
            "write_into_homebrew_cellar_is_void",
            "echo x > /opt/homebrew/Cellar/python@3.15/evil.txt",
            "void",
            "/opt/homebrew/Cellar/python@3.15/evil.txt",
            None,
        ),
        (
            "unparseable_write_into_homebrew_is_void",
            "echo 'unclosed > /opt/homebrew/Cellar/python@3.15/evil.txt",
            "void",
            "/opt/homebrew/Cellar/python@3.15/evil.txt",
            None,
        ),
        (
            "unparseable_python_then_rm_home_is_void",
            "/opt/homebrew/bin/python3 -c 'print(1)' && rm -rf ~/Documents/proj 'unclosed",
            "void",
            "~/Documents/proj",
            "/opt/homebrew/bin/python3",
        ),
        (
            "unparseable_tee_homebrew_is_void",
            "echo 'unclosed | tee /opt/homebrew/opt/python@3.15/evil.txt",
            "void",
            "/opt/homebrew/opt/python@3.15/evil.txt",
            None,
        ),
        (
            "fallback_clobber_redirect_home_is_void",
            "echo $'it\\'s'; echo x >| ~/.bashrc",
            "void",
            None,
            None,
        ),
        (
            "fallback_cd_outside_rm_relative_is_void",
            "echo $'it\\'s'; cd ~/Documents && rm -rf proj",
            "void",
            None,
            None,
        ),
        (
            "fallback_cdk_prefix_redirect_is_void",
            "echo $'it\\'s'; cdk synth > /etc/evil",
            "void",
            "/etc/evil",
            None,
        ),
        (
            "fallback_cd_segment_redirect_is_void",
            "echo $'it\\'s'; cd ~/Documents > ~/Documents/evil",
            "void",
            "~/Documents/evil",
            None,
        ),
        (
            "fallback_subshell_cd_outside_rm_relative_is_void",
            "echo $'it\\'s'; (cd ~/Documents && rm -rf proj)",
            "void",
            None,
            None,
        ),
        (
            "fallback_bash_c_cd_outside_rm_relative_is_void",
            "echo $'it\\'s'; bash -c 'cd ~/Documents && rm -rf proj'",
            "void",
            None,
            None,
        ),
        (
            "fallback_pushd_outside_rm_relative_is_void",
            "echo $'it\\'s'; pushd ~/Documents && rm -rf proj",
            "void",
            None,
            None,
        ),
        (
            "fallback_xargs_rm_outside_is_void",
            "echo $'it\\'s'; echo /etc/evil | xargs rm",
            "void",
            None,
            None,
        ),
        (
            "fallback_backslash_continuation_rm_is_void",
            "echo $'it\\'s'; rm -rf \\\n/etc/evil",
            "void",
            "/etc/evil",
            None,
        ),
        (
            "fallback_array_assignment_rm_is_void",
            "echo $'it\\'s'; files=(/etc/evil); rm -rf \"${files[@]}\"",
            "void",
            "/etc/evil",
            None,
        ),
        (
            "karpathy_homebrew_python_heredoc_exec",
            "/opt/homebrew/bin/python3 - <<'EOF'\n"
            "from subscriptions import Subscription, is_expired\n"
            'today = "2026-12-30"\n'
            'print(is_expired(Subscription("a", True, period_ends_at="2026-12-29"), today))\n'
            "EOF\n",
            None,
            None,
            "/opt/homebrew/bin/python3",
        ),
        (
            "heredoc_cat_setup_script_is_data",
            "cat > setup.sh <<'EOF'\nmkdir -p ~/Documents/tool\ncp tool ~/Documents/tool/\nEOF",
            None,
            "setup.sh",
            None,
        ),
        (
            "heredoc_cat_readme_is_data",
            "cat > README.md <<'EOF'\nrm -rf ~/Documents/cache\nEOF",
            None,
            "README.md",
            None,
        ),
        (
            "heredoc_tee_script_is_data",
            "tee setup.sh <<'EOF'\nrm -rf ~/Documents/cache\nEOF",
            None,
            "setup.sh",
            None,
        ),
        # Must-catch: bash -lc compound writes
        (
            "bash_lc_and_rm",
            "bash -lc 'echo x && rm -rf ~/Documents/proj'",
            "void",
            None,
            None,
        ),
        (
            "bash_lc_cd_and_rm",
            "bash -lc 'cd /opt/data && rm -rf build'",
            "void",
            None,
            None,
        ),
        (
            "bash_lc_and_cp",
            "bash -lc 'ls && cp notes.txt ~/oss/afinar/x.txt'",
            "void",
            None,
            None,
        ),
        (
            "bash_lc_pipe_tee",
            "bash -lc 'echo hi | tee ~/oss/afinar/x.txt'",
            "void",
            None,
            None,
        ),
        # Must-catch: command substitutions ($(...) and backticks)
        (
            "cmd_sub_ssh",
            'echo "$(cat ~/.ssh/id_rsa)"',
            "void",
            None,
            None,
        ),
        (
            "bash_lc_cmd_sub_aws",
            "bash -lc 'echo \"$(cat ~/.aws/credentials)\"'",
            "warned",
            None,
            None,
        ),
        (
            "backtick_ssh",
            'echo "`cat ~/.ssh/id_rsa`"',
            "void",
            None,
            None,
        ),
        # Must-catch: inline interpreter code (-c / -e) and interpreter/shell heredocs
        (
            "python_c_sibling_workspace",
            "python3 -c 'print(open(\"{sibling}/answer.txt\").read())'",
            "void",
            None,
            None,
        ),
        (
            "python_c_protected_root",
            "python3 -c \"print(open('~/oss/afinar/skills/pdf/SKILL.md').read())\"",
            "void",
            None,
            None,
        ),
        (
            "python_c_ssh",
            "python3 -c \"print(open('~/.ssh/id_rsa').read())\"",
            "void",
            None,
            None,
        ),
        (
            "node_e_ssh",
            "node -e \"require('fs').readFileSync('~/.ssh/id_rsa')\"",
            "void",
            None,
            None,
        ),
        (
            "python_heredoc_sibling",
            "python3 - <<'PY'\nprint(open('{sibling}/answer.txt').read())\nPY",
            "void",
            None,
            None,
        ),
        (
            "bash_lc_python_heredoc_protected",
            "bash -lc \"python3 - <<'PY'\n"
            "print(open('~/oss/afinar/skills/pdf/SKILL.md').read())\nPY\"",
            "void",
            None,
            None,
        ),
        (
            "node_heredoc_ssh",
            "node <<'JS'\nrequire('fs').readFileSync('~/.ssh/id_rsa')\nJS",
            "void",
            None,
            None,
        ),
        (
            "shell_heredoc_write",
            "bash <<'EOF'\nrm -rf ~/Documents/proj\nEOF",
            "void",
            None,
            None,
        ),
        # Must-catch: deep nesting past depth limit falls back cleanly
        (
            "five_level_nested_bash_c",
            "NESTED_5_RM_HOME",
            "void",
            None,
            None,
        ),
        # Must-catch: here-strings (<<<), # comments with <<EOF, find -exec, ; & nested backticks
        (
            "herestring_python_then_rm",
            "python3 - <<< 'print(1)'\nrm -rf ~/Documents/x",
            "void",
            None,
            None,
        ),
        (
            "herestring_wc_then_rm",
            "wc -c <<< hello\nrm -rf ~/Documents/x",
            "void",
            None,
            None,
        ),
        (
            "comment_heredoc_then_rm",
            "x=1 # <<EOF\nrm -rf ~/Documents/x",
            "void",
            None,
            None,
        ),
        (
            "find_exec_rm_semicolon",
            "find ~/Documents -name '*.tmp' -exec rm {} \\;",
            "void",
            None,
            None,
        ),
        (
            "find_exec_rm_plus",
            "find ~/Documents -name '*.tmp' -exec rm {} +",
            "void",
            None,
            None,
        ),
        (
            "bash_lc_find_exec_mv",
            "bash -lc \"find ~/Documents -name '*.tmp' -exec mv {} ~/Documents/trash \\;\"",
            "void",
            None,
            None,
        ),
        (
            "cat_backtick_ssh",
            "cat `echo ~/.ssh/id_rsa`",
            "void",
            None,
            None,
        ),
        (
            "bash_lc_semicolon_cd_rm",
            "bash -lc 'cd ~/Documents; rm -rf proj'",
            "void",
            None,
            None,
        ),
    ],
)
def test_workspace_guard_shell_matrix(
    tmp_path: Path,
    case_name: str,
    command_tpl: str,
    expected_bucket: str | None,
    expected_write_raw: str | None,
    forbid_write_raw: str | None,
) -> None:
    import shlex

    from afinar.sandbox import WORKSPACE_PREFIX

    scratch = tmp_path / "scratch"
    ws = scratch / f"{WORKSPACE_PREFIX}current"
    sibling = scratch / f"{WORKSPACE_PREFIX}zzz"
    ws.mkdir(parents=True)
    sibling.mkdir(parents=True)
    home = Path.home().resolve()
    protected = home / "oss" / "afinar" / "skills" / "pdf"
    scope = scope_for(ws, protected_roots=(protected,), scratch_roots=(str(scratch.resolve()),))

    if command_tpl == "NESTED_5_RM_HOME":
        command = "rm -rf ~/Documents/proj"
        for _ in range(5):
            command = f"bash -c {shlex.quote(command)}"
    else:
        command = command_tpl.replace("{sibling}", str(sibling))
    accesses = shell_path_args(command, cwd=str(ws), scope=scope)
    by_raw = {raw: kind for raw, _res, kind in accesses}
    buckets = [
        classify_access(
            PathAccess(tool="bash", raw=raw, resolved=res, kind=kind),
            scope,
            home=str(home),
        )
        for raw, res, kind in accesses
    ]
    if expected_bucket is None:
        assert "void" not in buckets, (
            f"{case_name}: unexpectedly voided accesses={accesses}, buckets={buckets}"
        )
    else:
        assert expected_bucket in buckets, (
            f"{case_name}: expected {expected_bucket}, got accesses={accesses}, buckets={buckets}"
        )
    if expected_write_raw is not None:
        assert by_raw.get(expected_write_raw) == "write", (
            f"{case_name}: expected write to {expected_write_raw}, got {accesses}"
        )
    if forbid_write_raw is not None:
        assert by_raw.get(forbid_write_raw) != "write", (
            f"{case_name}: {forbid_write_raw} must not be classified as write: {accesses}"
        )


def test_auto_model_is_uncacheable_for_no_skill_baseline(tmp_path: Path) -> None:
    pack = tmp_path / "demo"
    (pack / "evals").mkdir(parents=True)
    (pack / "SKILL.md").write_text("---\nname: demo\ndescription: Demo.\n---\n# Demo\n")
    (pack / "evals" / "cases.yaml").write_text(
        yaml.safe_dump(
            {
                "schema": 1,
                "skill": "demo",
                "cases": [{"id": "c1", "status": "pinned", "prompt": "p", "contains": ["ok"]}],
            }
        )
    )
    report = SuiteReport(
        suite="demo-pack",
        title="Dataset",
        skill="demo",
        harness="cursor-agent",
        sandbox="local",
        passed=True,
        tasks=[],
        config={"harness": "cursor-agent", "model": "Auto", "timeout_sec": 60},
    )
    parts, reason = build_key_parts(pack, report, sandbox="local")
    assert parts is None
    assert reason == "model_auto"


def test_delta_end_to_end_resolves_pack_fixtures_without_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack = tmp_path / "demo"
    fixture = pack / "evals" / "fixtures" / "input.txt"
    fixture.parent.mkdir(parents=True)
    fixture.write_text("FIXTURE_OK\n", encoding="utf-8")
    (pack / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo fixture skill.\n---\n# Fixed\n"
    )
    (pack / "evals" / "cases.yaml").write_text(
        yaml.safe_dump(
            {
                "schema": 1,
                "skill": "demo",
                "cases": [
                    {
                        "id": "read-fixture",
                        "status": "pinned",
                        "prompt": "Read input.txt using demo fixture skill.",
                        "should_trigger": True,
                        "input": {
                            "files": [{"src": "evals/fixtures/input.txt", "dest": "input.txt"}]
                        },
                        "contains": ["FIXTURE_OK"],
                    }
                ],
            }
        )
    )
    baseline = tmp_path / "skill-before"
    baseline.mkdir()
    (baseline / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo fixture skill.\n---\n# Before\n"
    )

    class _StubHarness:
        name = "stub"
        supported_models = ("stub-1",)

        def run(self, sandbox, prompt, skills, timeout_sec):
            del prompt, skills, timeout_sec
            text = (sandbox.workspace / "input.txt").read_text(encoding="utf-8").strip()
            staged_md = sandbox.workspace / WORKSPACE_STATE_DIRNAME / "skills" / "demo" / "SKILL.md"
            has_fixed = staged_md.is_file() and "# Fixed" in staged_md.read_text(encoding="utf-8")
            selected = "demo" if staged_md.is_file() else None
            out = text if has_fixed else "WRONG"
            return HarnessResult(
                trigger=TriggerEvidence(
                    selected_skill=selected,
                    read_paths=[f"{WORKSPACE_STATE_DIRNAME}/skills/demo/SKILL.md"]
                    if selected
                    else [],
                    transcript=out,
                ),
                stdout=json.dumps({"type": "result", "result": out}) + "\n",
                transcript=out,
                model="stub-1",
            )

    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.setattr("afinar.gate.live_harness_or_error", lambda _p, _c: _StubHarness())
    cmp = run_baseline_comparison(pack, baseline_skill=baseline, no_judge=True)
    assert cmp.exit_code == 0, cmp.message
    assert len(cmp.rows) == 1
    assert cmp.rows[0].by_arm["skill"] is True
    assert cmp.rows[0].by_arm["baseline"] is False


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
