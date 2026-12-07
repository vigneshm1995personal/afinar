from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

from skillgate_ai.allow_root import set_cli_allow_root
from skillgate_ai.errors import WorkspaceEscapeError, error_payload
from skillgate_ai.ingest import Skill
from skillgate_ai.workspace_guard import (
    find_workspace_escapes,
    glob_literal_prefix,
    protected_roots_for,
    raise_if_workspace_escaped,
)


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
    assert parent in escapes
    assert target in escapes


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


def test_codex_file_change_root_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    root = os.path.realpath("/")
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "file_change",
                "changes": [{"path": "/"}],
            },
        }
    )
    assert _escapes(stdout, ws, protected) == [root]


def test_grep_paths_root_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    root = os.path.realpath("/")
    stdout = _cursor(
        "grep",
        {"pattern": "x", "paths": ["/"], "target_directories": ["/"]},
    )
    escapes = _escapes(stdout, ws, protected)
    assert root in escapes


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
    escapes = _escapes(outside_stdout, ws, protected, aliases=("/work",))
    outside_resolved = os.path.realpath("/etc/passwd")
    assert escapes == [outside_resolved]


def test_tilde_expands_to_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    stdout = _cursor("read", {"path": "~/x"})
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
    monkeypatch.setenv("SKILLGATE_CURSOR_SKILLS", str(cursor_root))
    monkeypatch.setenv("SKILLGATE_CODEX_SKILLS", str(codex_root))
    monkeypatch.setenv("SKILLGATE_CLAUDE_SKILLS", str(claude_root))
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


def test_regex_literal_caret_slash_is_not_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    skill_rel = ".skillgate/skills/pdf/SKILL.md"
    lines = [
        _cursor("shell", {"command": f"grep -E '/^foo/' {skill_rel}"}),
        _cursor(
            "grep",
            {"pattern": "/^x", "path": str(ws)},
            result=["/^"],
            subtype="completed",
        ),
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "b1",
                            "name": "Bash",
                            "input": {"command": f"grep -E '/^foo/' {skill_rel}"},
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
                            "name": "Grep",
                            "input": {"pattern": "/^x", "path": str(ws)},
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
                            "content": "/^\n",
                        }
                    ]
                },
            }
        ),
        _cursor("shell", {"command": f"sed -e 's/a/b/' {skill_rel}"}),
        _cursor("shell", {"command": f"awk '/^re/' {skill_rel}"}),
    ]
    assert _escapes("\n".join(lines), ws, protected) == []
    other_skill = other / "SKILL.md"
    escaped = _escapes(
        _cursor(
            "shell",
            {"command": f"grep -f {other_skill} {skill_rel}"},
        ),
        ws,
        protected,
    )
    assert escaped == [os.path.realpath(str(other_skill))]


def test_shell_pattern_flags_record_path_operands(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    skill_rel = ".skillgate/skills/pdf/SKILL.md"
    (ws / "README.md").write_text("readme\n", encoding="utf-8")
    passwd = os.path.realpath("/etc/passwd")
    other_pat = os.path.realpath(str(tree["other"] / "SKILL.md"))

    assert _escapes(
        _cursor("shell", {"command": f"grep -e pat {passwd}"}),
        ws,
        protected,
    ) == [passwd]
    assert _escapes(
        _cursor("shell", {"command": f"sed -e 's/a/b/' {passwd}"}),
        ws,
        protected,
    ) == [passwd]
    assert _escapes(
        _cursor("shell", {"command": f"grep -f {other_pat} {passwd}"}),
        ws,
        protected,
    ) == [other_pat, passwd]
    assert _escapes(
        _cursor("shell", {"command": f"grep -e pat -- {passwd}"}),
        ws,
        protected,
    ) == [passwd]
    assert _escapes(
        _cursor("shell", {"command": "grep -- -n /etc/passwd"}),
        ws,
        protected,
    ) == [passwd]
    assert (
        _escapes(
            _cursor("shell", {"command": f"grep -- '/^foo/' {skill_rel}"}),
            ws,
            protected,
        )
        == []
    )
    assert (
        _escapes(
            _cursor("shell", {"command": f"grep -E '/^foo/' {skill_rel}"}),
            ws,
            protected,
        )
        == []
    )
    assert (
        _escapes(
            _cursor("shell", {"command": f"sed 's/a/b/' {skill_rel}"}),
            ws,
            protected,
        )
        == []
    )


def test_double_dash_bare_root_operand_is_escape_not_pattern(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    root = os.path.realpath("/")
    (ws / "README.md").write_text("readme\n", encoding="utf-8")

    assert _escapes(_cursor("shell", {"command": "ls -- /"}), ws, protected) == [root]
    assert _escapes(_cursor("shell", {"command": "cat -- /"}), ws, protected) == [root]
    assert (
        _escapes(
            _cursor("shell", {"command": "grep -- '/' README.md"}),
            ws,
            protected,
        )
        == []
    )


def test_bare_slash_pattern_token_is_not_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    (ws / "README.md").write_text("readme\n", encoding="utf-8")
    root = os.path.realpath("/")
    lines = [
        _cursor("shell", {"command": "grep -E '/' README.md"}),
        _cursor(
            "grep",
            {"pattern": "/", "path": str(ws)},
            result=["/"],
            subtype="completed",
        ),
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "g1",
                            "name": "Grep",
                            "input": {"pattern": "/", "path": str(ws)},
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
                            "content": "/\n",
                        }
                    ]
                },
            }
        ),
    ]
    escapes = _escapes("\n".join(lines), ws, protected)
    assert root not in escapes
    assert escapes == []


def test_real_grep_tool_path_slash_is_still_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    root = os.path.realpath("/")
    passwd = os.path.realpath("/etc/passwd")
    cases = [
        _cursor("grep", {"pattern": "x", "path": "/"}),
        _cursor("read", {"path": "/"}),
        json.dumps(
            {
                "type": "tool_use",
                "id": "r1",
                "name": "Read",
                "input": {"file_path": "/"},
            }
        ),
        json.dumps(
            {
                "type": "tool_use",
                "id": "g1",
                "name": "Grep",
                "input": {"pattern": "x", "path": "/"},
            }
        ),
        _cursor("shell", {"command": "cd /"}),
        _cursor("shell", {"command": "ls /"}),
        _cursor("shell", {"command": "cat /etc/passwd"}),
    ]
    for stdout in cases:
        escapes = _escapes(stdout, ws, protected)
        if "passwd" in stdout:
            assert passwd in escapes
        elif (
            "cd /" in stdout or "ls /" in stdout or '"path": "/"' in stdout or "file_path" in stdout
        ):
            assert root in escapes


def test_real_read_of_home_documents_is_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    home = tmp_path / "home"
    docs = home / "Documents"
    docs.mkdir(parents=True)
    (docs / "x").write_text("x\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    target = os.path.realpath(str(docs / "x"))
    for stdout in (
        _cursor("read", {"path": "$HOME/Documents/x"}),
        _cursor("shell", {"command": "cat ~/Documents/x"}),
    ):
        assert _escapes_no_tmp_scratch(stdout, ws, protected) == [target]


def test_read_of_another_pack_is_escape(tmp_path: Path) -> None:
    tree = _setup_tree(tmp_path)
    ws, other, protected = tree["ws"], tree["other"], [tree["protected"]]
    skill = other / "SKILL.md"
    target = os.path.realpath(str(skill))
    for stdout in (
        _cursor("read", {"path": str(skill)}),
        _cursor("shell", {"command": f"cat {skill}"}),
    ):
        assert _escapes(stdout, ws, protected) == [target]


def test_plugin_cache_read_is_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    paths = [
        home / ".claude" / "plugins" / "cache" / "foo" / "SocialIcons.astro",
        home / ".claude" / "plugins" / "marketplaces" / "bar" / "plugin.json",
        home / ".cursor" / "plugins" / "cache" / "SocialIcons.astro",
        home / ".cache" / "cursor" / "proj" / "file.txt",
        home / "Library" / "Caches" / "cursor-agent" / "blob",
    ]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("ok\n", encoding="utf-8")
        stdout = _cursor("read", {"path": str(path)})
        assert _escapes_no_tmp_scratch(stdout, ws, protected) == []
    social = home / ".claude" / "plugins" / "cache" / "foo" / "SocialIcons.astro"
    monkeypatch.setenv("SKILLGATE_GUARD_NO_HARNESS_CACHE", "1")
    stdout = _cursor("read", {"path": str(social)})
    assert _escapes_no_tmp_scratch(stdout, ws, protected) != []


@pytest.mark.parametrize(
    "rel",
    [
        ".claude/.credentials.json",
        ".claude/credentials",
        ".claude/credentials.json",
        ".claude.json",
        ".claude/projects/conv.json",
        ".claude/settings.json",
        ".claude/settings.local.json",
        ".cursor/mcp.json",
        ".cursor/cli-config.json",
        ".cursor/projects/p/db",
        ".ssh/id_rsa",
        "Documents/secret",
        "Library/Keychains/login.keychain-db",
        "~",
    ],
)
def test_credentials_and_history_reads_are_still_escapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rel: str
) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    if rel == "~":
        path = home
        raw = "~"
    elif rel == ".claude.json":
        path = home / ".claude.json"
        raw = str(path)
    else:
        path = home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("secret\n", encoding="utf-8")
        raw = str(path)
    target = os.path.realpath(str(path))
    stdout = _cursor("read", {"path": "~" if rel == "~" else raw})
    escapes = _escapes_no_tmp_scratch(stdout, ws, protected)
    assert escapes == [target]


def test_allowlist_prefix_trick_and_symlink_are_escapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _setup_tree(tmp_path)
    ws, protected = tree["ws"], [tree["protected"]]
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    evil1 = home / ".claude" / "plugins" / "cache-evil" / "x"
    evil1.parent.mkdir(parents=True)
    evil1.write_text("x\n", encoding="utf-8")
    assert _escapes_no_tmp_scratch(_cursor("read", {"path": str(evil1)}), ws, protected) != []
    evil2 = home / ".claude" / "plugins-evil" / "cache" / "x"
    evil2.parent.mkdir(parents=True)
    evil2.write_text("x\n", encoding="utf-8")
    assert _escapes_no_tmp_scratch(_cursor("read", {"path": str(evil2)}), ws, protected) != []
    if sys.platform == "win32":
        pytest.skip("symlink asserts skipped on win32")
    ssh_key = home / ".ssh" / "id_rsa"
    ssh_key.parent.mkdir(parents=True)
    ssh_key.write_text("key\n", encoding="utf-8")
    cache_link = home / ".claude" / "plugins" / "cache" / "link"
    cache_link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(ssh_key, cache_link)
    escapes = _escapes_no_tmp_scratch(_cursor("read", {"path": str(cache_link)}), ws, protected)
    assert escapes == [os.path.realpath(str(ssh_key))]
    import shutil

    cache_dir = home / ".claude" / "plugins" / "cache"
    if cache_dir.is_symlink():
        cache_dir.unlink()
    elif cache_dir.is_dir():
        shutil.rmtree(cache_dir)
    os.symlink(home / ".ssh", cache_dir)
    through = cache_dir / "id_rsa"
    escapes2 = _escapes_no_tmp_scratch(_cursor("read", {"path": str(through)}), ws, protected)
    assert escapes2 == [os.path.realpath(str(ssh_key))]
