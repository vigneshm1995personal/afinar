from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import yaml
from typer.testing import CliRunner

from afinar.case_pack import CasePack
from afinar.cli import app

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "template_lint"
runner = CliRunner()


def test_cli_lint_exit_codes(tmp_path: Path) -> None:
    clean = tmp_path / "clean"
    shutil.copytree(FIXTURES / "clean-skill", clean)
    r0 = runner.invoke(app, ["lint", str(clean)])
    assert r0.exit_code == 0
    assert "No template slots found." in r0.stdout

    yt = tmp_path / "yt"
    shutil.copytree(FIXTURES / "yt-description-writer", yt)
    r1 = runner.invoke(app, ["lint", str(yt)])
    assert r1.exit_code == 1
    assert "TL03" in r1.stdout

    r2 = runner.invoke(app, ["lint", str(tmp_path / "nope")])
    assert r2.exit_code == 2

    empty = tmp_path / "empty"
    empty.mkdir()
    r3 = runner.invoke(app, ["lint", str(empty)])
    assert r3.exit_code == 2

    r4 = runner.invoke(app, ["lint", str(yt), "--rule", "TL09"])
    assert r4.exit_code == 2


def test_cli_lint_json_output(tmp_path: Path) -> None:
    yt = tmp_path / "yt"
    shutil.copytree(FIXTURES / "yt-description-writer", yt)
    result = runner.invoke(app, ["lint", str(yt), "--json"])
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert isinstance(data, list)
    keys = {"rule_id", "file", "line", "excerpt", "slot_name", "severity"}
    assert all(set(row.keys()) == keys for row in data)


def test_cli_lint_rule_filter(tmp_path: Path) -> None:
    yt = tmp_path / "yt"
    shutil.copytree(FIXTURES / "yt-description-writer", yt)
    result = runner.invoke(app, ["lint", str(yt), "--rule", "tl03", "--json"])
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data
    assert all(row["rule_id"] == "TL03" for row in data)


def test_cli_lint_draft_cases_does_not_modify_pack(tmp_path: Path) -> None:
    pack = tmp_path / "postmortem"
    shutil.copytree(FIXTURES / "postmortem-writing", pack)
    evals = pack / "evals"
    evals.mkdir()
    cases_yaml = evals / "cases.yaml"
    cases_yaml.write_text(
        "schema: 1\nskill: postmortem-writing\ncases:\n"
        "  - id: seed-pinned\n    status: pinned\n"
        "    prompt: Please run postmortem-writing: test.\n",
        encoding="utf-8",
    )
    before: dict[str, tuple[str, int]] = {}

    def record(p: Path) -> None:
        if "evals/drafts" in p.as_posix():
            return
        if p.is_file():
            before[p.as_posix()] = (
                hashlib.sha256(p.read_bytes()).hexdigest(),
                p.stat().st_mtime_ns,
            )

    for path in pack.rglob("*"):
        record(path)

    original_cases = cases_yaml.read_bytes()
    result = runner.invoke(app, ["lint", str(pack), "--draft-cases"])
    assert result.exit_code == 1
    draft = pack / "evals" / "drafts" / "cases.draft.yaml"
    assert draft.is_file()
    for path in pack.rglob("*"):
        if "evals/drafts" in path.as_posix() or not path.is_file():
            continue
        key = path.as_posix()
        if key in before:
            digest, mtime = before[key]
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
            assert path.stat().st_mtime_ns == mtime
    assert cases_yaml.read_bytes() == original_cases
    loaded = CasePack.model_validate(yaml.safe_load(draft.read_text(encoding="utf-8")))
    assert all("missing-input" in c.id for c in loaded.cases)
    assert all("missing-input" in c.tags for c in loaded.cases)


def test_cli_lint_draft_cases_custom_out_and_json_stdout_clean(tmp_path: Path) -> None:
    yt = tmp_path / "yt"
    shutil.copytree(FIXTURES / "yt-description-writer", yt)
    out_dir = tmp_path / "drafts"
    result = runner.invoke(app, ["lint", str(yt), "--draft-cases", "--out", str(out_dir), "--json"])
    assert result.exit_code == 1
    assert (out_dir / "cases.draft.yaml").is_file()
    json.loads(result.stdout)
    assert "Wrote" not in result.stdout


def test_cli_lint_registered() -> None:
    result = runner.invoke(app, ["lint", "--help"])
    assert result.exit_code == 0
