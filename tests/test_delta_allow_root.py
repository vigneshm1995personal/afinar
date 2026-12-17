"""CHOE-76: delta --allow-root and PathTraversalError handling."""

from __future__ import annotations

import json
import os
from pathlib import Path

import yaml
from conftest import plain_text
from typer.testing import CliRunner

from afinar.allow_root import set_cli_allow_root
from afinar.cli import app
from afinar.path_traversal import PathTraversalError

runner = CliRunner()


def _deep_pack(ws: Path) -> Path:
    pack = ws / "round" / "packs" / "deep"
    pack.mkdir(parents=True)
    (pack / "evals" / "history").mkdir(parents=True)
    (pack / "SKILL.md").write_text(
        "---\nname: deep\ndescription: Writes greeting files.\n---\n# deep\n",
        encoding="utf-8",
    )
    (pack / "evals" / "cases.yaml").write_text(
        yaml.dump(
            {
                "schema": 1,
                "skill": "deep",
                "cases": [
                    {
                        "id": "greet-one",
                        "status": "pinned",
                        "prompt": "Write a greeting to output/hello.txt",
                        "should_trigger": True,
                        "contains": ["hello"],
                        "tags": ["trap"],
                    },
                    {
                        "id": "guard-one",
                        "status": "pinned",
                        "prompt": "Say hi",
                        "should_trigger": True,
                        "contains": ["hi"],
                        "tags": ["guard"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    return pack


def _outside_roots_ws(tmp_path: Path, monkeypatch) -> Path:
    set_cli_allow_root(None)
    monkeypatch.delenv("SKILL" + "GATE_ROOT", raising=False)
    monkeypatch.delenv("AFINAR_ROOT", raising=False)
    ws = tmp_path / "ws"
    (ws / "skills").mkdir(parents=True)
    monkeypatch.chdir(ws)
    return ws


def test_delta_loose_deep_pack_exits_2_without_traceback(tmp_path: Path, monkeypatch) -> None:
    ws = _outside_roots_ws(tmp_path, monkeypatch)
    _deep_pack(ws)
    x = ws / "skills" / "x"
    x.mkdir()
    (x / "SKILL.md").write_text(
        "---\nname: x\ndescription: Baseline skill for delta tests.\n---\n# x\n",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["delta", "skills/x", "round/packs/deep"])
    combined = plain_text(result.stdout + result.stderr)
    assert result.exit_code == 2
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert not isinstance(result.exception, PathTraversalError)
    assert "outside the workspace" in combined
    assert "Traceback" not in combined


def test_delta_json_loose_pack_error_is_json(tmp_path: Path, monkeypatch) -> None:
    ws = _outside_roots_ws(tmp_path, monkeypatch)
    _deep_pack(ws)
    x = ws / "skills" / "x"
    x.mkdir()
    (x / "SKILL.md").write_text(
        "---\nname: x\ndescription: Baseline skill for delta tests.\n---\n# x\n",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["delta", "skills/x", "round/packs/deep", "--json"])
    payload = json.loads(result.stdout)
    assert payload["exit_code"] == 2
    assert "error" in payload


def test_delta_allow_root_sets_cli_allow_root(tmp_path: Path, monkeypatch) -> None:
    from afinar.baseline import BaselineComparison

    ws = _outside_roots_ws(tmp_path, monkeypatch)
    pack = _deep_pack(ws)
    recorded: list[str | None] = []

    def fake(_pack, **kwargs):  # type: ignore[no-untyped-def]
        from afinar.allow_root import get_cli_allow_root

        recorded.append(get_cli_allow_root())
        return BaselineComparison(
            pack=pack,
            arms=[],
            rows=[],
            exit_code=0,
            regression=False,
            activation_pct=100.0,
            message=None,
        )

    monkeypatch.setattr("afinar.cli.cmd_delta.run_baseline_comparison", fake)
    x = ws / "skills" / "x"
    x.mkdir()
    (x / "SKILL.md").write_text(
        "---\nname: x\ndescription: Baseline skill for delta tests.\n---\n# x\n",
        encoding="utf-8",
    )
    round_dir = str(ws / "round")
    result = runner.invoke(
        app,
        ["delta", "skills/x", "round/packs/deep", "--allow-root", round_dir],
    )
    assert result.exit_code == 0
    assert recorded and recorded[0] == os.path.realpath(round_dir)


def test_delta_allow_root_reaches_harness_on_deep_pack(tmp_path: Path, monkeypatch) -> None:
    ws = _outside_roots_ws(tmp_path, monkeypatch)
    _deep_pack(ws)
    x = ws / "skills" / "x"
    x.mkdir()
    (x / "SKILL.md").write_text(
        "---\nname: x\ndescription: Baseline skill for delta tests.\n---\n# x\n",
        encoding="utf-8",
    )
    result = runner.invoke(
        app,
        ["delta", "skills/x", "round/packs/deep", "--allow-root", str(ws / "round")],
    )
    combined = plain_text(result.stdout + result.stderr)
    assert result.exit_code == 2
    assert "No agent is available" in combined
    assert "outside the workspace" not in combined


def test_delta_help_lists_allow_root() -> None:
    result = runner.invoke(app, ["delta", "--help"])
    assert "--allow-root" in plain_text(result.stdout + result.stderr)
