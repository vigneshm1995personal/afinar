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
