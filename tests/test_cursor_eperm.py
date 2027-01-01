"""cursor-agent EPERM crashes: the sandbox must allow wherever Cursor puts its per-workspace
files, and a permission crash is cannot-run (exit 2), never a failed case."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import random
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_engine import KILL_FAILURE, SKIP_FAILURE, TriggerEvidence, _task
from test_harness_auth import _FakeSandbox
from test_judge import _cfg

from afinar.compat_paths import WORKSPACE_STATE_DIRNAME
from afinar.engine.task import _harness_result_or_skip
from afinar.errors import HarnessError
from afinar.harness import (
    ClaudeCodeHarness,
    CodexCliHarness,
    CursorAgentHarness,
    HarnessResult,
)
from afinar.harness.cursor_env import (
    MACOS_SANDBOX_EXEC,
    build_cursor_seatbelt_profile,
    cursor_private_data_dir,
    prepare_cursor_macos_seatbelt,
)
from afinar.harness.messages import (
    AGENT_NOT_STARTED_MESSAGE,
    AGENT_PERMISSION_MESSAGE,
    _raise_if_cannot_run,
    permission_crash_detail,
    permission_errors_as_cannot_run,
    raise_if_never_started,
)
from afinar.live import RunControl
from afinar.optimize.proposer import HarnessOptimizerAgent
from afinar.sandbox import WORKSPACE_PREFIX, LocalSandbox
from afinar.workspace_guard import evaluate_workspace_access

_EPERM = (
    "Error: EPERM: operation not permitted, mkdir "
    "'/Users/someone/.cursor/projects/private-var-folders-ab-c1d2-3-e4f5g6h-7ijk8-9e7a8d9'\n"
)


@pytest.fixture(autouse=True)
def _no_codex_stall_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests stub `subprocess.run`; on macOS codex runs are watched through Popen."""
    monkeypatch.setattr("afinar.harness.codex_stall.detection_supported", lambda: False)


needs_seatbelt = pytest.mark.skipif(
    sys.platform != "darwin" or not Path(MACOS_SANDBOX_EXEC).is_file(),
    reason="macOS Seatbelt test",
)

_ODD_NAMES = [
    f"{WORKSPACE_PREFIX}_abc1234",  # the reported crash: mkdtemp suffix starting with "_"
    f"{WORKSPACE_PREFIX}abc1234_",
    f"{WORKSPACE_PREFIX}-a--b",
    "-_-",
    "a__b..c",
    ".hidden.",
    "with space  twice",
    "ünï-çödé-日本語",
    "emoji-🧪",
    "quote'and\"double",
    "back\\slash",
    "(paren)[br]{ace}$VAR`tick`",
    "x" * 120,
]


def _random_names(count: int) -> list[str]:
    rng = random.Random(20270101)  # noqa: S311
    alphabet = "abcXYZ019" + "--__.. " + "éß日🧪" + "'\"\\()$&;#%+="
    return [f"r{i}-" + "".join(rng.choices(alphabet, k=rng.randint(1, 40))) for i in range(count)]


def _slugs(workspace: str) -> list[str]:
    """Ways Cursor does, did, or could plausibly name the folder for one workspace."""
    dashed = re.sub(r"[^a-zA-Z0-9]", "-", workspace)
    collapsed = re.sub(r"-+", "-", dashed).strip("-")
    digest = hashlib.sha256(workspace.encode()).hexdigest()
    return [
        collapsed[:200],
        f"{collapsed[:40]}-{digest[:7]}",
        dashed[:200],
        urllib.parse.quote(workspace, safe="").replace("%", "_")[:200],
        digest,
        f"v2/{digest[:2]}/{digest[2:]}",
        os.path.basename(workspace),
    ]


# Stands in for cursor-agent: creates every folder listed in its workspace before answering.
_FAKE_CURSOR = """#!/bin/sh
set -e
root="${CURSOR_DATA_DIR:-$HOME/.cursor}"
while IFS= read -r slug; do
  /bin/mkdir -p "$root/projects/$slug"
  echo trusted > "$root/projects/$slug/.workspace-trusted"
done < slugs.txt
echo ok > answer.txt
echo '{"type":"result","subtype":"success","is_error":false,"result":"done"}'
"""


def _run_fake_cursor(
    tmp_path: Path,
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    script: str = _FAKE_CURSOR,
    slugs: Callable[[str], list[str]] = _slugs,
) -> HarnessResult:
    binary = tmp_path / "bin" / "cursor-agent"
    binary.parent.mkdir(exist_ok=True)
    binary.write_text(script, encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setattr("afinar.harness.auth._cursor_ready", lambda _c: True)
    monkeypatch.setattr("afinar.harness.bins._resolve_agent_bin", lambda _p: str(binary))
    sandbox = LocalSandbox(workspace)
    lines = "".join(f"{slug}\n" for slug in slugs(os.path.realpath(workspace)))
    (workspace / "slugs.txt").write_text(lines, encoding="utf-8")
    return CursorAgentHarness(_cfg(cursor_api_key="cur-test")).run(sandbox, "task", [], 60)


@needs_seatbelt
@pytest.mark.parametrize("name", [f"{WORKSPACE_PREFIX}abc1234", f"{WORKSPACE_PREFIX}_abc1234"])
def test_workspace_suffix_starting_with_underscore_does_not_crash(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reported crash: Cursor's current naming, on a machine that has used Cursor."""
    (Path(os.environ["HOME"]) / ".cursor" / "projects").mkdir(parents=True)
    result = _run_fake_cursor(
        tmp_path, tmp_path / name, monkeypatch, slugs=lambda workspace: _slugs(workspace)[:1]
    )
    assert result.returncode == 0, result.stderr


@needs_seatbelt
@pytest.mark.parametrize("name", [*_ODD_NAMES, *_random_names(12)])
def test_sandbox_allows_any_folder_name_cursor_picks(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run_fake_cursor(tmp_path, tmp_path / name, monkeypatch)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / name / "answer.txt").read_text(encoding="utf-8") == "ok\n"
    assert not (Path(os.environ["HOME"]) / ".cursor" / "projects").exists()


@pytest.mark.parametrize("name", [*_ODD_NAMES, *_random_names(150)])
def test_granted_dir_is_the_dir_cursor_is_told_to_use(name: str, tmp_path: Path) -> None:
    workspace = tmp_path / name
    workspace.mkdir()
    with cursor_private_data_dir() as data_dir:
        prefix, env = prepare_cursor_macos_seatbelt(workspace, "/bin/agent", data_dir)
        profile = Path(prefix[-1]).read_text(encoding="utf-8")
        used = env["CURSOR_DATA_DIR"]
        assert used == os.path.realpath(used)
        assert f'(allow file-write* (subpath "{used}"))' in profile
        assert f'(allow file-read-data (subpath "{used}"))' in profile
        # Cursor moves its socket elsewhere once this is over 83 chars (macOS caps them at 103).
        assert len(f"{used}/projects") <= 83
    assert "/.cursor/projects" not in profile


@needs_seatbelt
def test_cursor_writing_somewhere_new_is_cannot_run_not_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If a later Cursor ignores CURSOR_DATA_DIR, the sandbox holds and the run is not scored."""
    script = _FAKE_CURSOR.replace("${CURSOR_DATA_DIR:-$HOME/.cursor}", "$HOME/.cursor-next")
    with pytest.raises(HarnessError) as caught:
        _run_fake_cursor(tmp_path, tmp_path / "ws", monkeypatch, script=script)
    assert caught.value.message == AGENT_PERMISSION_MESSAGE
    assert caught.value.exit_code == 2
    assert not (Path(os.environ["HOME"]) / ".cursor-next").exists()


def test_private_data_dir_is_private_unique_and_removed() -> None:
    with cursor_private_data_dir() as first, cursor_private_data_dir() as second:
        assert first != second
        assert stat.S_IMODE(first.parent.stat().st_mode) == 0o700
        (first / "projects").mkdir()
    assert not first.parent.exists()
    assert not second.parent.exists()
    with pytest.raises(RuntimeError), cursor_private_data_dir() as third:
        raise RuntimeError("agent crashed")
    assert not third.parent.exists()


def test_private_data_dir_is_removed_when_the_agent_locks_it() -> None:
    with cursor_private_data_dir() as data_dir:
        locked = data_dir / "projects" / "locked"
        locked.mkdir(parents=True)
        (locked / "file").write_text("x", encoding="utf-8")
        locked.chmod(0)
    assert not data_dir.parent.exists()


@pytest.mark.parametrize(("code", "attempts"), [(errno.EBUSY, 4), (errno.EPERM, 1)])
def test_failed_cleanup_warns_without_failing_the_run(
    code: int, attempts: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []

    def stuck(tmp: tempfile.TemporaryDirectory[str]) -> None:
        calls.append(tmp.name)
        raise OSError(code, os.strerror(code), "/private/tmp/someone")

    monkeypatch.setattr("afinar.sandbox.time.sleep", lambda _s: None)
    with monkeypatch.context() as patch:
        patch.setattr(tempfile.TemporaryDirectory, "cleanup", stuck)
        with caplog.at_level("WARNING"), cursor_private_data_dir() as data_dir:
            pass
    shutil.rmtree(data_dir.parent, ignore_errors=True)
    assert len(calls) == attempts
    assert [r.getMessage() for r in caplog.records] == [
        "Couldn't remove the agent's temporary data folder."
    ]


@pytest.mark.parametrize("harness_cls", [CursorAgentHarness, CodexCliHarness, ClaudeCodeHarness])
@pytest.mark.parametrize("isolate_home", ["0", "1"])
def test_permission_error_anywhere_in_a_run_is_cannot_run(
    harness_cls: type, isolate_home: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in ("cursor", "codex", "claude"):
        monkeypatch.setattr(f"afinar.harness.auth._{kind}_ready", lambda _c: True)
    for name in ("agent", "codex", "claude"):
        monkeypatch.setattr(f"afinar.harness.bins._resolve_{name}_bin", lambda _p: "/bin/agent")
    monkeypatch.setattr("afinar.harness.cursor_env.cursor_macos_seatbelt_enabled", lambda: False)
    monkeypatch.setenv("AFINAR_CURSOR_ISOLATE_HOME", isolate_home)
    sandbox = LocalSandbox(tmp_path / "ws")

    def deny(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(errno.EACCES, "Permission denied", "/Users/someone/x")

    with monkeypatch.context() as patch:
        patch.setattr("afinar.sandbox.subprocess.run", deny)
        patch.setattr("pathlib.Path.mkdir", deny)
        with pytest.raises(HarnessError) as caught:
            harness_cls(_cfg(cursor_api_key="cur-test")).run(sandbox, "task", [], 5)
    assert caught.value.message == AGENT_PERMISSION_MESSAGE
    assert "EACCES" in str(caught.value.hint)
    assert "someone" not in str(caught.value.hint)


@pytest.mark.parametrize(
    "target",
    [
        "afinar.harness.cursor_env.tempfile.TemporaryDirectory",
        "afinar.harness.cursor_env.Path.mkdir",
        "afinar.harness.cursor_env.Path.write_text",
        "afinar.sandbox.subprocess.run",
    ],
)
def test_permission_error_while_starting_cursor_is_cannot_run(
    target: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("afinar.harness.auth._cursor_ready", lambda _c: True)
    monkeypatch.setattr("afinar.harness.bins._resolve_agent_bin", lambda _p: "/bin/agent")
    monkeypatch.setattr("afinar.harness.cursor_env.cursor_macos_seatbelt_enabled", lambda: True)
    monkeypatch.setenv("AFINAR_CURSOR_ISOLATE_HOME", "0")
    sandbox = LocalSandbox(tmp_path / "ws")

    def deny(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted", "/Users/someone/x")

    with monkeypatch.context() as patch:
        patch.setattr(target, deny)
        with pytest.raises(HarnessError) as caught:
            CursorAgentHarness(_cfg(cursor_api_key="cur-test")).run(sandbox, "task", [], 5)
    assert caught.value.message == AGENT_PERMISSION_MESSAGE
    assert caught.value.exit_code == 2
    assert "EPERM" in str(caught.value.hint)
    assert "someone" not in str(caught.value.hint)


def test_other_os_errors_are_not_relabelled() -> None:
    with pytest.raises(FileNotFoundError), permission_errors_as_cannot_run():
        raise FileNotFoundError(errno.ENOENT, "No such file or directory")


@pytest.mark.parametrize("tool", ["readToolCall", "editToolCall"])
def test_guard_allows_own_data_dir_and_voids_another_runs(tool: str, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    with cursor_private_data_dir() as own, cursor_private_data_dir() as other:

        def void(path: Path) -> tuple[str, ...]:
            event = {
                "type": "tool_call",
                "subtype": "started",
                "tool_call": {tool: {"args": {"path": str(path / "projects" / "p" / "out.txt")}}},
            }
            return evaluate_workspace_access(
                json.dumps(event), workspace, protected_roots=[], data_dir=own
            ).void

        assert void(own) == ()
        assert len(void(other)) == 1


def test_symlinked_cursor_home_resolves_for_ai_tracking(tmp_path: Path) -> None:
    target = tmp_path / "dotfiles" / "cursor"
    target.mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".cursor").symlink_to(target)
    profile = build_cursor_seatbelt_profile(tmp_path / "ws", "/bin/agent", home_dir=home)
    real = os.path.realpath(target)
    assert f'(allow file-write* (subpath "{real}/ai-tracking"))' in profile


def test_ai_tracking_symlink_never_widens_the_sandbox(tmp_path: Path) -> None:
    """The agent can replace ai-tracking itself, so a link there must not be followed."""
    secret = tmp_path / "secret"
    secret.mkdir()
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    (home / ".cursor" / "ai-tracking").symlink_to(secret)
    profile = build_cursor_seatbelt_profile(tmp_path / "ws", "/bin/agent", home_dir=home)
    assert os.path.realpath(secret) not in profile


def test_cursor_home_that_cannot_be_created_is_cannot_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "fresh-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    real_mkdir = Path.mkdir

    def mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if self == home / ".cursor":
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    with pytest.raises(HarnessError) as caught, permission_errors_as_cannot_run():
        prepare_cursor_macos_seatbelt(workspace, "/bin/agent", tmp_path / "data")
    assert caught.value.message == AGENT_PERMISSION_MESSAGE


def test_fresh_machine_gets_a_cursor_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "fresh-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    prepare_cursor_macos_seatbelt(workspace, "/bin/agent", tmp_path / "data")
    assert (home / ".cursor").is_dir()
    assert (workspace / WORKSPACE_STATE_DIRNAME / "seatbelt.sb").is_file()


def test_permission_crash_raises_cannot_run_with_fixed_wording() -> None:
    with pytest.raises(HarnessError) as caught:
        _raise_if_cannot_run("", _EPERM, returncode=1)
    exc = caught.value
    assert exc.message == AGENT_PERMISSION_MESSAGE
    assert exc.exit_code == 2
    assert exc.hint == (
        "Afinar AI did not score this run. Retry it. Reported error: EPERM during mkdir."
    )


@pytest.mark.parametrize(
    ("line", "detail"),
    [
        ("Error: EACCES: permission denied, open '/home/someone/x'", "EACCES during open"),
        ("\x1b[31mError: EPERM: operation not permitted, mkdir '/Users/O'Connor/My Co/.cursor/p'",
         "EPERM during mkdir"),
        ("Error: EPERM: operation not permitted, mkdir relative/My Secret/x", "EPERM during mkdir"),
        ("Error: EPERM: operation not permitted, secretword '/x'", "EPERM"),
        ("Error: Operation not permitted (os error 1) at /opt/someone/cfg", "EPERM"),
        ("Error: Permission denied (os error 13) at /opt/someone/cfg", "EACCES"),
        ("sandbox-exec: execvp() of '/Users/someone/agent' failed: Operation not permitted",
         "EPERM"),
        ('{"type":"error","message":"EPERM: operation not permitted, mkdir \'/Users/someone/x\'"}',
         "EPERM during mkdir"),
    ],
)  # fmt: skip
def test_permission_crash_detail_is_a_fixed_label(line: str, detail: str) -> None:
    assert permission_crash_detail("", line, 1) == detail
    assert permission_crash_detail(line, "", 1) == detail


@pytest.mark.parametrize(
    ("stdout", "stderr", "returncode"),
    [
        pytest.param("", _EPERM, 0, id="exit-zero"),
        pytest.param("", "Error: something else", 1, id="other-crash"),
        pytest.param('{"type":"result","is_error":false}\n', _EPERM, 1, id="cursor-finished"),
        pytest.param(
            '{"type":"result","is_error":false,"result":"EPERM: operation not permitted, open"}\n',
            "",
            1,
            id="answer-mentions-eperm",
        ),
        pytest.param(
            '{"type":"result","is_error":true,"result":"max turns"}\n',
            _EPERM,
            1,
            id="errored-for-another-reason",
        ),
        *(
            pytest.param(
                '{"type":"assistant","message":{"content":"I could not write it"}}\n'
                f'{{"type":"result","subtype":"{subtype}","is_error":true,'
                '"result":"I could not write it: operation not permitted"}\n',
                "",
                1,
                id=f"claude-answer-in-errored-{subtype}",
            )
            for subtype in ("success", "error_max_turns")
        ),
        pytest.param(
            '{"type":"result","subtype":"error_max_turns","is_error":true,"errors":["limit"],'
            '"permission_denials":[{"tool_input":"EPERM"}]}\n',
            "",
            1,
            id="claude-max-turns",
        ),
        pytest.param('{"type":"turn.completed"}\n', _EPERM, 1, id="codex-finished"),
        pytest.param('{"type":"turn.failed"}\n', _EPERM, 1, id="codex-turn-failed"),
        pytest.param(
            '{"type":"tool_call","output":"EPERM: operation not permitted"}\n',
            "",
            1,
            id="tool-output-only",
        ),
        pytest.param(
            '{"type":"tool_call","output":"a\u2028Error: EPERM: operation not permitted, open"}\n',
            "",
            1,
            id="tool-output-with-unicode-line-separator",
        ),
        pytest.param('{"type":["error"],"message":"EPERM"}\n', "", 1, id="malformed-event-type"),
        pytest.param("", _EPERM, None, id="unknown-exit"),
    ],
)
def test_finished_or_unrelated_runs_stay_scored(
    stdout: str, stderr: str, returncode: int | None
) -> None:
    assert permission_crash_detail(stdout, stderr, returncode) is None
    _raise_if_cannot_run(stdout, stderr, returncode=returncode)


def test_crash_partway_through_a_run_is_cannot_run() -> None:
    stdout = '{"type":"system","subtype":"init"}\n'
    assert permission_crash_detail(stdout, _EPERM, 1) is not None


class _CrashSandbox(_FakeSandbox):
    def run(self, command, *, env=None, timeout=0, cwd=None):
        return subprocess.CompletedProcess(command, 1, stdout="", stderr=_EPERM)


@pytest.mark.parametrize("harness_cls", [CursorAgentHarness, CodexCliHarness, ClaudeCodeHarness])
def test_every_harness_reports_permission_crash_as_cannot_run(
    harness_cls: type, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in ("cursor", "codex", "claude"):
        monkeypatch.setattr(f"afinar.harness.auth._{kind}_ready", lambda _c: True)
    for name in ("agent", "codex", "claude"):
        monkeypatch.setattr(f"afinar.harness.bins._resolve_{name}_bin", lambda _p: "/bin/agent")
    ws = tmp_path / "ws"
    ws.mkdir()
    with pytest.raises(HarnessError) as caught:
        harness_cls(_cfg(cursor_api_key="cur-test")).run(_CrashSandbox(ws), "task", [], 5)
    assert caught.value.message == AGENT_PERMISSION_MESSAGE
    assert caught.value.exit_code == 2


_EPERM_TEXT = "EPERM: operation not permitted, mkdir '/Users/someone/.cursor/x'"
_CLAUDE_EXECUTION_ERROR = json.dumps(
    {"type": "result", "subtype": "error_during_execution", "errors": [_EPERM_TEXT]}
)


_TRUST_FAILED = "Error: Failed to trust workspace at /Users/someone/ws. Please check permissions.\n"


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    [
        pytest.param("", _TRUST_FAILED, id="cursor-hides-the-errno"),
        pytest.param("", "/Users/someone/node: Permission denied\n", id="launcher-denied"),
        pytest.param("", "", id="silent-crash"),
        pytest.param("", _EPERM, id="stderr"),
        pytest.param("", _EPERM + "Error: Not logged in\n", id="with-auth-text"),
        pytest.param("", _EPERM + "Weekly usage limit reached\n", id="with-quota-text"),
        pytest.param(
            json.dumps({"type": "result", "is_error": True, "result": _EPERM_TEXT}),
            "",
            id="errored-result",
        ),
        pytest.param(
            json.dumps({"type": "result", "is_error": True, "result": _EPERM_TEXT}),
            "Error: Not logged in\n",
            id="errored-result-with-auth-text",
        ),
        pytest.param(
            json.dumps({"type": "turn.failed", "error": {"message": _EPERM_TEXT}}),
            "",
            id="turn-failed",
        ),
        pytest.param(_CLAUDE_EXECUTION_ERROR, "", id="claude-execution-error"),
        pytest.param(_CLAUDE_EXECUTION_ERROR, _EPERM, id="claude-execution-error-and-stderr"),
    ],
)
def test_agent_crash_is_excluded_from_filing_ready(
    stdout: str, stderr: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from afinar.filing_gate import _bucket_for
    from afinar.gate import run_check

    pack = tmp_path / "demo"
    (pack / "evals").mkdir(parents=True)
    (pack / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Writes a note when asked to write one.\n---\n# demo\n",
        encoding="utf-8",
    )
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\nskill: demo\ncases:\n"
        "  - id: note\n    type: happy\n    status: pinned\n    prompt: Write a note.\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.setattr("afinar.harness.auth._cursor_ready", lambda _c: True)
    monkeypatch.setattr("afinar.harness.bins._resolve_agent_bin", lambda _p: "/bin/agent")
    monkeypatch.setattr(
        "afinar.harness.agents._sandbox_run",
        lambda _s, command, **_k: subprocess.CompletedProcess(command, 1, stdout, stderr),
    )
    monkeypatch.setattr(
        "afinar.gate.live_harness_or_error",
        lambda *_a, **_k: CursorAgentHarness(_cfg(cursor_api_key="cur-test")),
    )
    result = run_check(pack, harness="cursor-agent", no_judge=True, root=tmp_path)
    assert result.exit_code == 2
    assert result.report is None
    assert result.error is not None
    expected = AGENT_PERMISSION_MESSAGE if "EPERM" in stdout + stderr else AGENT_NOT_STARTED_MESSAGE
    assert result.error["message"] == expected

    (history,) = (pack / "evals" / "history").glob("*.jsonl")
    text = history.read_text(encoding="utf-8")
    assert "someone" not in text
    (row,) = [json.loads(line) for line in text.splitlines()]
    assert row["passed"] is None
    assert _bucket_for(row, None, None, None)[0] == "error"


@pytest.mark.parametrize("returncode", [0, None])
def test_clean_exits_are_not_startup_crashes(returncode: int | None) -> None:
    raise_if_never_started("", returncode)


def test_an_agent_that_sent_any_event_is_still_scored() -> None:
    raise_if_never_started('notice\n{"type":"system","subtype":"init"}\n', 1)
    with pytest.raises(HarnessError) as caught:
        raise_if_never_started("plain text only\n[1]\n{}\n", 1)
    assert caught.value.exit_code == 2


_STARTED = '{"type":"system","subtype":"init"}\n'
_EPERM_OPEN = "Error: EPERM: operation not permitted, open '/x/y'\n"


@pytest.mark.parametrize("returncode", [1, 126, 137, -9])
@pytest.mark.parametrize("harness_cls", [CursorAgentHarness, CodexCliHarness, ClaudeCodeHarness])
@pytest.mark.parametrize(
    ("stdout", "stderr", "message"),
    [
        ("", "boom /x/y", AGENT_NOT_STARTED_MESSAGE),
        (_STARTED, _EPERM_OPEN, AGENT_PERMISSION_MESSAGE),
    ],
)
@pytest.mark.parametrize("stop", [None, "kill", "skip", "auth"])
def test_agent_crash_is_cannot_run_unless_the_user_stopped_it(
    stop: str | None,
    stdout: str,
    stderr: str,
    message: str,
    harness_cls: type,
    returncode: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in ("cursor", "codex", "claude"):
        monkeypatch.setattr(f"afinar.harness.auth._{kind}_ready", lambda _c: True)
    for name in ("agent", "codex", "claude"):
        monkeypatch.setattr(f"afinar.harness.bins._resolve_{name}_bin", lambda _p: "/bin/agent")
    control = RunControl("r")
    control.begin_task("a")

    def crash(_sandbox: Any, command: Any, **_kwargs: Any) -> Any:
        if stop == "kill":
            control.request_kill()
        elif stop == "skip":
            control.request_skip()
        elif stop == "auth":
            control.on_line("stderr", "Error: Not logged in")
            assert control.kill_requested
            return subprocess.CompletedProcess(
                command, returncode, stdout, stderr + "\nError: Not logged in"
            )
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    for module in ("agents", "codex_stall"):
        monkeypatch.setattr(f"afinar.harness.{module}._sandbox_run", crash)

    def run() -> tuple[Any, Any]:
        return _harness_result_or_skip(
            _task("a"),
            harness_cls(_cfg(cursor_api_key="cur-test")),
            LocalSandbox(tmp_path / "ws"),
            [],
            5,
            control,
        )

    if stop in ("kill", "skip"):
        result, skipped = run()
        assert result is None
        assert skipped.failures == [KILL_FAILURE if stop == "kill" else SKIP_FAILURE]
        return
    with pytest.raises(HarnessError) as caught:
        run()
    if stop == "auth" and stdout == "":
        message = "The agent is not signed in."
    assert caught.value.message == message


def test_startup_crash_stops_the_optimizer_too(tmp_path: Path) -> None:
    class Crashing:
        name = "fake"
        supported_models = ()

        def run(self, *_a: Any) -> HarnessResult:
            return HarnessResult(trigger=TriggerEvidence(None), stderr="boom /x/y", returncode=1)

    agent = HarnessOptimizerAgent(
        project_root=tmp_path,
        harness_override=Crashing(),  # type: ignore[arg-type]
    )
    with pytest.raises(HarnessError) as caught:
        agent.turn("p", workspace=tmp_path / "ws")
    assert caught.value.message == AGENT_NOT_STARTED_MESSAGE
