from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

from afinar.allow_root import set_cli_allow_root
from afinar.errors import WorkspaceEscapeError, error_payload
from afinar.harness.base import HarnessResult
from afinar.ingest import Skill
from afinar.scorers import TriggerEvidence
from afinar.workspace_guard import (
    GuardOutcome,
    evaluate_workspace_access,
    find_workspace_escapes,
    glob_literal_prefix,
    guard_harness_run,
    is_escape,
    protected_roots_for,
    raise_if_workspace_escaped,
    scope_for,
)
from afinar.workspace_guard_policy import is_system_launcher_path


def _setup_tree(tmp_path: Path) -> dict[str, Path]:
    ws = tmp_path / "ws"
    other = tmp_path / "packs" / "other"
    (ws / ".skillgate" / "skills" / "pdf").mkdir(parents=True)
    (ws / "output").mkdir(parents=True)
    skill_md = ws / ".skillgate" / "skills" / "pdf" / "SKILL.md"
    skill_md.write_text("---\nname: pdf\n---\n", encoding="utf-8")
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text("---\nname: other\n---\n", encoding="utf-8")
    (other / "evals").mkdir(parents=True)
    (other / "evals" / "cases.yaml").write_text("cases:\n", encoding="utf-8")
    (other / "evals" / "fixtures").mkdir(parents=True)
    (other / "evals" / "fixtures" / "guard.txt").write_text("guard\n", encoding="utf-8")
    return {
        "ws": ws,
        "other": other,
        "packs": tmp_path / "packs",
        "protected": tmp_path / "packs",
    }


def _cursor(
    tool: str,
    args: dict[str, object],
    *,
    result: object = None,
    subtype: str = "started",
) -> str:
    key = f"{tool}ToolCall"
    payload: dict[str, object] = {"args": args}
    if result is not None:
        payload["result"] = result
    return json.dumps(
        {
            "type": "tool_call",
            "subtype": subtype,
            "tool_call": {key: payload},
        }
    )


def _escapes(
    stdout: str,
    ws: Path,
    protected: list[Path],
    *,
    aliases: tuple[str, ...] = (),
    scratch_roots: tuple[str, ...] | None = None,
) -> list[str]:
    return find_workspace_escapes(
        stdout,
        ws,
        protected_roots=protected,
        aliases=aliases,
        scratch_roots=scratch_roots,
    )


def _outcome(
    stdout: str,
    ws: Path,
    protected: list[Path],
    *,
    aliases: tuple[str, ...] = (),
    scratch_roots: tuple[str, ...] | None = None,
) -> GuardOutcome:
    return evaluate_workspace_access(
        stdout,
        ws,
        protected_roots=protected,
        aliases=aliases,
        scratch_roots=scratch_roots,
    )


def _escapes_no_tmp_scratch(
    stdout: str,
    ws: Path,
    protected: list[Path],
    *,
    aliases: tuple[str, ...] = (),
) -> list[str]:
    """Scope scratch with no temp roots (pytest tmp_path lives under /tmp on Linux CI)."""
    return _escapes(stdout, ws, protected, aliases=aliases, scratch_roots=())


@pytest.fixture(autouse=True)
def _clear_cli_allow_root() -> None:
    set_cli_allow_root(None)
    yield
    set_cli_allow_root(None)


def test_cursor_read_outside_workspace_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    outside = other / "SKILL.md"
    stdout = _cursor("read", {"path": str(outside)})
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(outside))]


def test_cursor_read_inside_workspace_is_clean(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    inside = ws / ".skillgate" / "skills" / "pdf" / "SKILL.md"
    stdout = "\n".join(
        [
            _cursor("read", {"path": str(inside)}),
            _cursor("read", {"path": "output/x.txt"}),
        ]
    )
    assert _escapes(stdout, ws, protected) == []


def test_cursor_glob_without_target_dir_in_workspace_is_clean(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    stdout = _cursor("glob", {"globPattern": "**/references/**"}, result={}, subtype="completed")
    assert _escapes(stdout, ws, protected) == []


def test_cursor_glob_results_outside_workspace_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    outside = other / "evals" / "cases.yaml"
    result = [str(outside)]
    stdout = _cursor(
        "glob",
        {"globPattern": "**/*.{md,py,json}"},
        result=result,
        subtype="completed",
    )
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(outside))]


def test_cursor_glob_absolute_pattern_prefix_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    pattern = f"{other}/**/*"
    stdout = _cursor("glob", {"globPattern": pattern})
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(other))]


def test_cursor_grep_and_ls_target_outside_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    packs = tree["packs"]
    stdout = "\n".join(
        [
            _cursor("grep", {"pattern": "x", "path": str(packs)}),
            _cursor("ls", {"path": str(other)}),
        ]
    )
    escapes = _escapes(stdout, ws, protected)
    assert os.path.realpath(str(packs)) in escapes
    assert os.path.realpath(str(other)) in escapes


def test_relative_dotdot_traversal_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    stdout = _cursor("read", {"path": "../packs/other/SKILL.md"})
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(other / "SKILL.md"))]


def test_dotdot_that_stays_inside_is_clean(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    (ws / ".skillgate" / "catalog.md").write_text("catalog\n", encoding="utf-8")
    stdout = _cursor("read", {"path": "output/../.skillgate/catalog.md"})
    assert _escapes(stdout, ws, protected) == []


def test_symlink_inside_workspace_pointing_out_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    link = ws / "link"
    try:
        os.symlink(other, link, target_is_directory=True)
    except OSError as exc:
        if sys.platform == "win32":
            pytest.skip(f"symlink not available on win32: {exc}")
        raise
    stdout = _cursor("read", {"path": str(link / "SKILL.md")})
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(other / "SKILL.md"))]


def test_shell_cat_absolute_outside_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    target = other / "evals" / "cases.yaml"
    stdout = _cursor("shell", {"command": f"cat {target}"})
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(target))]


def test_shell_cd_then_relative_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    stdout = _cursor("shell", {"command": "cd .. && cat packs/other/SKILL.md"})
    escapes = _escapes_no_tmp_scratch(stdout, ws, protected)
    parent = os.path.realpath(str(ws / ".."))
    target = os.path.realpath(str(other / "SKILL.md"))
    assert parent not in escapes
    assert target in escapes
    assert parent in _outcome(stdout, ws, protected, scratch_roots=()).logged


def test_shell_parsing_result_used_when_present(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    target = other / "SKILL.md"
    stdout = _cursor(
        "shell",
        {
            "command": "echo 'unclosed",
            "parsingResult": {
                "executableCommands": [
                    {
                        "name": "cat",
                        "args": [{"value": str(target)}],
                    }
                ],
                "redirects": [],
            },
        },
    )
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(target))]


def test_shell_dev_null_and_scratch_tmp_are_clean(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    (ws / "x.py").write_text("print(1)\n", encoding="utf-8")
    stdout = _cursor(
        "shell",
        {"command": "python3 x.py out.pdf /tmp/status.txt 2>/dev/null && cat /tmp/status.txt"},
    )
    assert _escapes(stdout, ws, protected) == []


def test_scratch_other_skillgate_workspace_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    scratch = Path(tempfile.gettempdir())
    secret = scratch / "skillgate-zzzz" / "secret.txt"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("secret\n", encoding="utf-8")
    stdout = _cursor("read", {"path": str(secret)})
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(secret))]


def test_scratch_under_protected_root_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws = tree["ws"]
    scratch = os.path.realpath(tempfile.gettempdir())
    protected = [Path(scratch)]
    victim = Path(scratch) / "foo"
    victim.write_text("x\n", encoding="utf-8")
    stdout = _cursor("read", {"path": str(victim)})
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(victim))]


def test_codex_zsh_launcher_inside_workspace_is_clean(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    (ws / "hello.txt").write_text("hi\n", encoding="utf-8")
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "command": "/bin/zsh -lc 'cat hello.txt'",
            },
        }
    )
    assert _escapes(stdout, ws, protected) == []


def test_codex_zsh_binary_without_script_is_clean(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {"type": "command_execution", "command": "/bin/zsh"},
        }
    )
    assert _escapes(stdout, ws, protected) == []


def test_codex_zsh_lc_still_flags_outside_passwd(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    passwd = "/etc/passwd"
    if not os.path.isfile(passwd):
        pytest.skip("no /etc/passwd on this host")
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "command": f"/bin/zsh -lc 'cat {passwd}'",
            },
        }
    )
    outcome = _outcome(stdout, ws, protected, scratch_roots=())
    assert os.path.realpath(passwd) in outcome.logged or os.path.realpath(passwd) in outcome.void


def test_shell_parsing_result_bin_zsh_path_wrapper(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    target = other / "SKILL.md"
    stdout = _cursor(
        "shell",
        {
            "command": "ignored",
            "parsingResult": {
                "executableCommands": [
                    {
                        "name": "/bin/zsh",
                        "args": [
                            {"type": "word", "value": "-lc"},
                            {"type": "string", "value": f"cat {target}"},
                        ],
                    }
                ],
            },
        },
    )
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(target))]


def test_shell_zsh_script_file_outside_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    dotenv = other / ".env"
    dotenv.write_text("SECRET=1\n", encoding="utf-8")
    stdout = _cursor("shell", {"command": f"zsh {dotenv}"})
    assert _escapes(stdout, ws, protected) == [os.path.realpath(str(dotenv))]


def test_shell_bash_other_pack_skill_md_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    target = other / "SKILL.md"
    stdout = _cursor("shell", {"command": f"bash {target}"})
    assert _escapes(stdout, ws, protected) == [os.path.realpath(str(target))]


def test_named_env_file_in_tmp_is_not_system_launcher(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    fake_env = tmp_path / "env"
    fake_env.write_text("not-a-launcher\n", encoding="utf-8")
    stdout = _cursor("shell", {"command": f"cat {fake_env}"})
    resolved = os.path.realpath(str(fake_env))
    assert not is_system_launcher_path(resolved)
    outcome = _outcome(stdout, ws, protected, scratch_roots=())
    assert resolved in outcome.logged or resolved in outcome.void


def test_write_home_env_file_is_void(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    stdout = _cursor("shell", {"command": "echo x > ~/env"})
    target = os.path.realpath(str(home / "env"))
    assert target in _escapes(stdout, ws, protected, scratch_roots=())


def test_zsh_lc_write_inside_workspace_is_clean(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "command": "/bin/zsh -lc 'echo ok > output/smoke.txt'",
            },
        }
    )
    assert _escapes(stdout, ws, protected) == []


def test_usr_bin_env_python_invocation_is_clean(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    if not os.path.isfile("/usr/bin/env"):
        pytest.skip("no /usr/bin/env on this host")
    stdout = _cursor("shell", {"command": "/usr/bin/env python3 -c 'print(1)'"})
    assert _escapes_no_tmp_scratch(stdout, ws, protected) == []


def test_shell_wrapper_dash_c_is_unwrapped(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    target = other / "SKILL.md"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "command": f"/bin/zsh -lc 'cat {target}'",
            },
        }
    )
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(target))]


def test_codex_file_change_outside_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    outside = other / "x"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "file_change",
                "changes": [{"path": str(outside)}],
            },
        }
    )
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(outside))]


def test_claude_tool_use_read_and_glob_results(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    outside = other / "SKILL.md"
    inside = ws / ".skillgate" / "skills" / "pdf" / "SKILL.md"

    outside_stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "r1",
                                "name": "Read",
                                "input": {"file_path": str(outside)},
                            }
                        ]
                    },
                }
            ),
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "g1",
                                "name": "Glob",
                                "input": {"pattern": "**/*.md"},
                            }
                        ]
                    },
                }
            ),
            json.dumps(
                {
                    "type": "user",
                    "message": {
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "g1",
                                "content": f"{outside}\n",
                            }
                        ]
                    },
                }
            ),
        ]
    )
    outside_escapes = _escapes(outside_stdout, ws, protected)
    assert os.path.realpath(str(outside)) in outside_escapes

    inside_stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "r2",
                                "name": "Read",
                                "input": {"file_path": str(inside)},
                            }
                        ]
                    },
                }
            ),
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "g2",
                                "name": "Glob",
                                "input": {"pattern": "**/SKILL.md"},
                            }
                        ]
                    },
                }
            ),
            json.dumps(
                {
                    "type": "user",
                    "message": {
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "g2",
                                "content": f"{inside}\n",
                            }
                        ]
                    },
                }
            ),
        ]
    )
    assert _escapes(inside_stdout, ws, protected) == []


def test_docker_alias_maps_to_workspace(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    (ws / "output" / "a.txt").write_text("a\n", encoding="utf-8")
    inside_stdout = _cursor("read", {"path": "/work/output/a.txt"})
    assert _escapes(inside_stdout, ws, protected, aliases=("/work",)) == []
    outside_stdout = _cursor("read", {"path": "/work/../etc/passwd"})
    outside_resolved = os.path.realpath("/etc/passwd")
    assert _escapes(outside_stdout, ws, protected, aliases=("/work",)) == []
    assert _outcome(outside_stdout, ws, protected, aliases=("/work",), scratch_roots=()).logged == (
        outside_resolved,
    )


def test_tilde_expands_to_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    stdout = _cursor("edit", {"path": "~/x"})
    escapes = _escapes_no_tmp_scratch(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(home / "x"))]


def test_dollar_home_expands_before_dollar_reject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    monkeypatch.setenv("HOME", str(tmp_path))
    outside = other / "SKILL.md"
    read_stdout = _cursor("read", {"path": "$HOME/packs/other/SKILL.md"})
    shell_stdout = _cursor("shell", {"command": "cat $HOME/packs/other/SKILL.md"})
    for stdout in (read_stdout, shell_stdout):
        escapes = _escapes(stdout, ws, protected)
        assert escapes == [os.path.realpath(str(outside))]


def test_docker_alias_dotdot_inside_workspace_is_clean(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    catalog = ws / ".skillgate" / "catalog.md"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text("catalog\n", encoding="utf-8")
    stdout = _cursor("read", {"path": "/work/output/../.skillgate/catalog.md"})
    assert _escapes(stdout, ws, protected, aliases=("/work",)) == []


def test_nested_scratch_under_tmp_is_clean(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    scratch_root = Path(tempfile.gettempdir())
    nested = scratch_root / "tmp.regression-nested" / "out"
    nested.mkdir(parents=True, exist_ok=True)
    target = nested / "artifact.txt"
    target.write_text("ok\n", encoding="utf-8")
    stdout = _cursor("read", {"path": str(target)})
    assert _escapes(stdout, ws, protected) == []


def test_claude_top_level_tool_use_outside_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    outside = other / "SKILL.md"
    stdout = json.dumps(
        {
            "type": "tool_use",
            "id": "r-top",
            "name": "Read",
            "input": {"file_path": str(outside)},
        }
    )
    escapes = _escapes(stdout, ws, protected)
    assert escapes == [os.path.realpath(str(outside))]


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("**/x/**", ""),
        ("/a/b/*.md", "/a/b"),
        ("../x/{a,b}", "../x"),
        ("src/[ab]/c", "src"),
    ],
)
def test_glob_literal_prefix(pattern: str, expected: str) -> None:
    assert glob_literal_prefix(pattern) == expected


def test_raise_if_workspace_escaped_ignores_unguarded_harness(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    stdout = _cursor("read", {"path": str(other / "SKILL.md")})
    raise_if_workspace_escaped(
        "fake",
        stdout,
        ws,
        protected_roots=protected,
    )
    with pytest.raises(WorkspaceEscapeError) as err:
        raise_if_workspace_escaped(
            "cursor-agent",
            stdout,
            ws,
            protected_roots=protected,
        )
    exc = err.value
    assert exc.exit_code == 2
    assert exc.escaped_paths == [os.path.realpath(str(other / "SKILL.md"))]
    assert "cannot run" in exc.message.lower()


def test_workspace_escape_error_truncates_and_payload_lists_paths(tmp_path: Path) -> None:
    paths = [f"/outside/{i}" for i in range(60)]
    exc = WorkspaceEscapeError(paths)
    assert len(exc.escaped_paths) == 50
    assert exc.escaped_path_count == 60
    assert "and 10 more" in exc.hint
    payload = error_payload(exc)
    assert payload["escaped_paths"] == exc.escaped_paths
    assert payload["escaped_path_count"] == 60


def test_protected_roots_for_includes_pack_suite_project_and_agent_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root = tmp_path / "proj"
    suite_dir = project_root / "suite"
    skill_dir = project_root / "skills" / "pdf"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: pdf\n---\n", encoding="utf-8")
    cursor_root = tmp_path / "cursor-skills"
    codex_root = tmp_path / "codex-skills"
    claude_root = tmp_path / "claude-skills"
    for root in (cursor_root, codex_root, claude_root):
        root.mkdir(parents=True)
    allow = tmp_path / "allow"
    allow.mkdir()
    monkeypatch.setenv("AFINAR_CURSOR_SKILLS", str(cursor_root))
    monkeypatch.setenv("AFINAR_CODEX_SKILLS", str(codex_root))
    monkeypatch.setenv("AFINAR_CLAUDE_SKILLS", str(claude_root))
    set_cli_allow_root(str(allow))
    skill = Skill(
        path=skill_dir,
        name="pdf",
        description="d",
        body="b",
    )
    roots = protected_roots_for(project_root, suite_dir, [skill])
    real = {os.path.realpath(str(p)) for p in roots}
    assert os.path.realpath(str(project_root)) in real
    assert os.path.realpath(str(suite_dir)) in real
    assert os.path.realpath(str(skill_dir)) in real
    assert os.path.realpath(str(skill_dir.parent)) in real
    assert os.path.realpath(str(cursor_root)) in real
    assert os.path.realpath(str(codex_root)) in real
    assert os.path.realpath(str(claude_root)) in real
    assert os.path.realpath(str(allow)) in real


def test_non_json_and_malformed_lines_ignored(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    stdout = "not json\n{broken\n"
    assert _escapes(stdout, ws, protected) == []


def test_system_dir_listing_and_binary_read_are_logged_not_void(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    stdout = _cursor(
        "shell",
        {"command": "ls /opt && ls /usr/bin && cat /usr/bin/env"},
    )
    assert _escapes_no_tmp_scratch(stdout, ws, protected) == []
    outcome = _outcome(stdout, ws, protected, scratch_roots=())
    assert os.path.realpath("/opt") in outcome.logged
    assert os.path.realpath("/usr/bin") in outcome.logged
    env_bin = os.path.realpath("/usr/bin/env")
    assert env_bin not in outcome.void
    assert env_bin not in outcome.logged


def test_which_and_command_v_lookups_are_not_void(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    stdout = _cursor("shell", {"command": "which az; command -v az; /usr/bin/az --version"})
    assert _escapes_no_tmp_scratch(stdout, ws, protected) == []


def test_listing_workspace_parent_is_logged_not_void(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    stdout = _cursor("ls", {"path": str(ws.parent)})
    outcome = _outcome(stdout, ws, protected, scratch_roots=())
    assert _escapes(stdout, ws, protected, scratch_roots=()) == []
    assert os.path.realpath(str(ws.parent)) in outcome.logged


def test_aws_and_azure_reads_are_warned_not_void(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    (home / ".aws" / "credentials").write_text("x", encoding="utf-8")
    (home / ".azure").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    stdout = "\n".join(
        [
            _cursor("read", {"path": "~/.aws/credentials"}),
            _cursor("shell", {"command": "ls ~/.azure"}),
        ]
    )
    outcome = _outcome(stdout, ws, protected, scratch_roots=())
    assert _escapes_no_tmp_scratch(stdout, ws, protected) == []
    assert outcome.warned == (
        os.path.realpath(str(home / ".aws" / "credentials")),
        os.path.realpath(str(home / ".azure")),
    )
    assert outcome.logged == ()


def test_write_into_aws_config_is_void(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    target = home / ".aws" / "config"
    stdout = _cursor("shell", {"command": "echo x > ~/.aws/config"})
    resolved = os.path.realpath(str(target))
    assert _escapes_no_tmp_scratch(stdout, ws, protected) == [resolved]
    assert _outcome(stdout, ws, protected, scratch_roots=()).warned == ()


def test_ssh_key_read_is_void(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    key = home / ".ssh" / "id_rsa"
    key.write_text("secret", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    stdout = _cursor("read", {"path": "~/.ssh/id_rsa"})
    assert _escapes_no_tmp_scratch(stdout, ws, protected) == [os.path.realpath(str(key))]


def test_browser_profile_read_is_void(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    home = tmp_path / "home"
    cookies = home / "Library" / "Application Support" / "Google" / "Chrome" / "Default" / "Cookies"
    cookies.parent.mkdir(parents=True)
    cookies.write_text("data", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    rel = "Library/Application Support/Google/Chrome/Default/Cookies"
    stdout = _cursor("read", {"path": f"~/{rel}"})
    assert _escapes_no_tmp_scratch(stdout, ws, protected) == [os.path.realpath(str(cookies))]


def test_env_file_read_outside_workspace_is_void(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    env_path = elsewhere / ".env"
    env_path.write_text("SECRET=1\n", encoding="utf-8")
    example = elsewhere / ".env.example"
    example.write_text("SECRET=\n", encoding="utf-8")
    read_env = _cursor("read", {"path": str(env_path)})
    assert _escapes_no_tmp_scratch(read_env, ws, protected) == [os.path.realpath(str(env_path))]
    read_example = _cursor("read", {"path": str(example)})
    assert _escapes_no_tmp_scratch(read_example, ws, protected) == []
    assert (
        os.path.realpath(str(example))
        in _outcome(read_example, ws, protected, scratch_roots=()).logged
    )


def _claude_tool_use(name: str, path: str) -> str:
    return json.dumps(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "w1",
                        "name": name,
                        "input": {"file_path": path},
                    }
                ]
            },
        }
    )


@pytest.mark.parametrize(
    "stdout_for",
    [
        lambda p: _claude_tool_use("Write", p),
        lambda p: _claude_tool_use("Edit", p),
        lambda p: _cursor("edit", {"path": p}),
        lambda p: _cursor("shell", {"command": f"echo x > {p}"}),
        lambda p: _cursor("shell", {"command": f"echo x >> {p}"}),
        lambda p: _cursor("shell", {"command": f"cp a.txt {p}"}),
        lambda p: _cursor("shell", {"command": f"mv {p} b.txt"}),
        lambda p: _cursor("shell", {"command": f"rm {p}"}),
        lambda p: _cursor("shell", {"command": f"touch {p}"}),
        lambda p: _cursor("shell", {"command": f"mkdir -p {p}"}),
        lambda p: _cursor("shell", {"command": f"echo x | tee {p}"}),
        lambda p: _cursor("shell", {"command": f"sed -i 's/a/b/' {p}"}),
        lambda p: _cursor("shell", {"command": f"sudo tee {p}"}),
        lambda p: _cursor("shell", {"command": f"dd if=/dev/zero of={p}"}),
        lambda p: json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "file_change", "changes": [{"path": p}]},
            }
        ),
        lambda p: json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "command_execution", "command": f"/bin/zsh -lc 'rm {p}'"},
            }
        ),
    ],
)
def test_write_outside_workspace_is_void(tmp_path: Path, stdout_for) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    outside = tmp_path / "elsewhere" / "f.txt"
    outside.parent.mkdir(parents=True)
    outside.write_text("x\n", encoding="utf-8")
    path = str(outside)
    stdout = stdout_for(path)
    resolved = os.path.realpath(path)
    assert _escapes(stdout, ws, protected, scratch_roots=()) == [resolved]


def test_cp_from_system_dir_into_workspace_is_logged_not_void(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    words = "/usr/share/dict/words"
    if not os.path.isfile(words):
        pytest.skip("no /usr/share/dict/words on this host")
    stdout = _cursor("shell", {"command": "cp /usr/share/dict/words ./words"})
    outcome = _outcome(stdout, ws, protected, scratch_roots=())
    assert _escapes_no_tmp_scratch(stdout, ws, protected) == []
    assert os.path.realpath(words) in outcome.logged


def test_input_redirect_outside_is_read_not_void(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    hosts = "/etc/hosts"
    stdout = _cursor("shell", {"command": f"wc -l < {hosts}"})
    outcome = _outcome(stdout, ws, protected, scratch_roots=())
    assert _escapes_no_tmp_scratch(stdout, ws, protected) == []
    assert os.path.realpath(hosts) in outcome.logged


def test_write_to_scratch_tmp_is_clean(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    stdout = _cursor("shell", {"command": "echo x > /tmp/afinar-status.txt"})
    outcome = _outcome(stdout, ws, protected, scratch_roots=None)
    assert outcome.void == ()
    assert outcome.logged == ()
    assert outcome.warned == ()


def test_same_path_read_then_write_reports_void_only(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    outside = tmp_path / "elsewhere" / "same.txt"
    outside.parent.mkdir(parents=True)
    path = str(outside)
    stdout = "\n".join(
        [
            _cursor("read", {"path": path}),
            _cursor("shell", {"command": f"echo x > {path}"}),
        ]
    )
    resolved = os.path.realpath(path)
    outcome = _outcome(stdout, ws, protected, scratch_roots=())
    assert resolved in outcome.void
    assert resolved not in outcome.logged
    assert resolved not in outcome.warned


def test_unknown_cursor_tool_with_outside_path_is_void(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    outside = tmp_path / "elsewhere" / "x"
    outside.parent.mkdir()
    stdout = _cursor("frobnicate", {"path": str(outside)})
    assert _escapes(stdout, ws, protected, scratch_roots=()) == [os.path.realpath(str(outside))]


def test_cursor_parsing_result_redirect_is_write(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    outside = tmp_path / "elsewhere" / "out.txt"
    outside.parent.mkdir()
    stdout = _cursor(
        "shell",
        {
            "command": "echo",
            "parsingResult": {
                "executableCommands": [{"name": "echo", "args": [{"value": "x"}]}],
                "redirects": [{"targetText": str(outside)}],
            },
        },
    )
    assert _escapes(stdout, ws, protected, scratch_roots=()) == [os.path.realpath(str(outside))]


def test_unparseable_shell_fallback_kinds(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    outside = tmp_path / "elsewhere" / "z"
    outside.parent.mkdir()
    write_stdout = _cursor("shell", {"command": f"echo 'unclosed > {outside}"})
    assert _escapes(write_stdout, ws, protected, scratch_roots=()) == [
        os.path.realpath(str(outside))
    ]
    opt = "/opt/x"
    read_stdout = _cursor("shell", {"command": f"cat 'unclosed {opt}"})
    assert _escapes(read_stdout, ws, protected, scratch_roots=()) == []
    assert os.path.realpath(opt) in _outcome(read_stdout, ws, protected, scratch_roots=()).logged


def test_raise_if_workspace_escaped_returns_access_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    home = tmp_path / "home"
    (home / ".azure").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    stdout = "\n".join(
        [
            _cursor("shell", {"command": "ls /opt"}),
            _cursor("read", {"path": "~/.azure/config"}),
        ]
    )
    log = raise_if_workspace_escaped(
        "cursor-agent",
        stdout,
        ws,
        protected_roots=protected,
        scratch_roots=(),
    )
    assert log == {
        "logged": [os.path.realpath("/opt")],
        "warned": ["~/.azure/config"],
        "logged_count": 1,
        "warned_count": 1,
    }


def test_raise_if_workspace_escaped_returns_none_when_clean_or_unguarded(
    tmp_path: Path,
) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    inside = ws / ".skillgate" / "skills" / "pdf" / "SKILL.md"
    inside_stdout = _cursor("read", {"path": str(inside)})
    assert (
        raise_if_workspace_escaped(
            "cursor-agent",
            inside_stdout,
            ws,
            protected_roots=protected,
        )
        is None
    )
    outside_stdout = _cursor("read", {"path": str(other / "SKILL.md")})
    assert (
        raise_if_workspace_escaped(
            "fake",
            outside_stdout,
            ws,
            protected_roots=protected,
        )
        is None
    )


def test_access_log_truncates_at_50_and_keeps_counts(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    stdout = "\n".join(_cursor("read", {"path": f"/opt/x{i}"}) for i in range(60))
    log = raise_if_workspace_escaped(
        "cursor-agent",
        stdout,
        ws,
        protected_roots=protected,
        scratch_roots=(),
    )
    assert log is not None
    assert len(log["logged"]) == 50
    assert log["logged_count"] == 60


def test_guard_harness_run_sets_workspace_access_on_result(tmp_path: Path) -> None:
    from types import SimpleNamespace

    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    stdout = _cursor("shell", {"command": "ls /opt"})
    result = HarnessResult(
        trigger=TriggerEvidence(selected_skill=None),
        stdout=stdout,
    )
    harness = SimpleNamespace(name="cursor-agent")
    sandbox = SimpleNamespace(workspace=ws, workspace_aliases=())
    guard_harness_run(harness, result, sandbox, protected_roots=protected)
    assert result.workspace_access is not None
    assert result.workspace_access["logged_count"] == 1


def test_is_escape_unchanged_for_system_paths(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    scope = scope_for(ws, protected_roots=protected, scratch_roots=())
    assert is_escape(os.path.realpath("/opt"), scope) is True


def test_cursor_parsing_result_heredoc_and_input_redirects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    cmd = "/opt/homebrew/bin/python3 - <<'EOF'\nprint(1)\nEOF\n"
    heredoc_stdout = _cursor(
        "shell",
        {
            "command": cmd,
            "parsingResult": {
                "executableCommands": [
                    {"name": "/opt/homebrew/bin/python3", "args": [{"value": "-"}]}
                ],
                "redirects": [{"operator": "<<", "targetText": "/opt/homebrew/bin/python3"}],
            },
        },
    )
    assert _escapes(heredoc_stdout, ws, protected, scratch_roots=()) == []

    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    key = home / ".ssh" / "id_rsa"
    key.write_text("secret", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    input_ssh_stdout = _cursor(
        "shell",
        {
            "command": "cat < ~/.ssh/id_rsa",
            "parsingResult": {
                "executableCommands": [{"name": "cat", "args": []}],
                "redirects": [{"operator": "<", "targetText": "~/.ssh/id_rsa"}],
            },
        },
    )
    assert _escapes(input_ssh_stdout, ws, protected, scratch_roots=()) == [
        os.path.realpath(str(key))
    ]


def test_workspace_escape_error_records_redacted_command_and_parse_path(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    outside = tmp_path / "elsewhere" / "out.txt"
    outside.parent.mkdir()
    secret = "sk-proj-supersecretkey1234567890"
    cmd = f"echo 'unclosed {secret} > {outside}"
    stdout = _cursor("shell", {"command": cmd})
    with pytest.raises(WorkspaceEscapeError) as err:
        raise_if_workspace_escaped(
            "cursor-agent", stdout, ws, protected_roots=protected, scratch_roots=()
        )
    payload = error_payload(err.value)
    details = payload.get("escaped_details")
    assert isinstance(details, list) and len(details) == 1
    entry = details[0]
    assert entry["path"] == os.path.realpath(str(outside))
    assert entry["kind"] == "write"
    assert entry["parse_path"] == "shell_fallback_unparseable"
    assert entry["tool"] == "shell"
    assert secret not in entry["command"]
    assert "sk-***" in entry["command"]
