from __future__ import annotations

import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from afinar.lint.template_lint import lint_skill

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "template_lint"


def _write_skill(tmp_path: Path, body: str, *, name: str = "demo") -> Path:
    root = tmp_path / "skill"
    root.mkdir()
    text = f"---\nname: {name}\ndescription: test\n---\n\n{body}"
    (root / "SKILL.md").write_text(text, encoding="utf-8")
    return root


def _skill_lines(root: Path) -> dict[int, str]:
    lines = (root / "SKILL.md").read_text(encoding="utf-8").splitlines()
    return {i + 1: line for i, line in enumerate(lines)}


def _line_in_section(lines: dict[int, str], line_no: int, heading: str) -> bool:
    target = heading.lower()
    current: str | None = None
    for n in sorted(lines):
        if n > line_no:
            break
        stripped = lines[n].strip()
        if stripped.startswith("## "):
            current = stripped[3:].strip().lower()
    return current == target


def test_lint_tl01_placeholder_example_value(tmp_path: Path) -> None:
    root = tmp_path / "skill"
    root.mkdir()
    lines = [
        "one",
        "two",
        "three",
        "four",
        'Pull quote: [example: "Shipping cut our costs by 42%"]',
    ]
    (root / "SKILL.md").write_text("\n".join(lines), encoding="utf-8")
    findings = lint_skill(root)
    tl01 = [f for f in findings if f.rule_id == "TL01"]
    assert len(tl01) == 1
    f = tl01[0]
    assert f.file == "SKILL.md"
    assert f.line == 5
    assert f.slot_name == "pull quote"
    assert f.severity == "warn"
    assert len(f.excerpt) <= 200


def test_lint_tl01_mustache_example(tmp_path: Path) -> None:
    root = _write_skill(tmp_path, "Stat: {{example_stat}}")
    findings = lint_skill(root)
    tl01 = [f for f in findings if f.rule_id == "TL01"]
    assert len(tl01) == 1
    assert tl01[0].slot_name == "stat"


def test_lint_tl01_ignores_html_links_checkboxes(tmp_path: Path) -> None:
    body = "\n".join(
        [
            "<br>",
            '<div class="x">',
            "[docs](https://x.y)",
            "- [ ] done",
            "<your quote here>",
        ]
    )
    root = _write_skill(tmp_path, body)
    assert lint_skill(root) == []


def test_lint_tl02_example_block_with_numbers(tmp_path: Path) -> None:
    body = "## Example\n\n```\nSummary line\nImpact: 37% of requests failed\n```"
    root = _write_skill(tmp_path, body)
    tl02 = [f for f in lint_skill(root) if f.rule_id == "TL02"]
    assert len(tl02) == 1
    assert "37%" in tl02[0].excerpt
    assert tl02[0].slot_name == "impact"


def test_lint_tl02_example_block_without_values_clean(tmp_path: Path) -> None:
    body = "## Example\n\n```\nSummary: <your summary>\n```"
    root = _write_skill(tmp_path, body)
    assert [f for f in lint_skill(root) if f.rule_id == "TL02"] == []


def test_lint_tl03_add_chapters_step(tmp_path: Path) -> None:
    root = tmp_path / "yt"
    shutil.copytree(FIXTURES / "yt-description-writer", root)
    tl03 = [f for f in lint_skill(root) if f.rule_id == "TL03"]
    assert any(f.slot_name == "chapter" and "Add chapters" in f.excerpt for f in tl03)


def test_lint_tl03_guarded_step_clean(tmp_path: Path) -> None:
    root = _write_skill(tmp_path, "Include chapters only if the user provided timestamps.")
    assert [f for f in lint_skill(root) if f.rule_id == "TL03"] == []


def test_lint_tl04_label_sample_value(tmp_path: Path) -> None:
    root = tmp_path / "pm"
    shutil.copytree(FIXTURES / "postmortem-writing", root)
    tl04 = [f for f in lint_skill(root) if f.rule_id == "TL04"]
    slots = {f.slot_name for f in tl04 if f.file == "templates/postmortem.md"}
    assert "root cause" in slots
    assert "customer quote" in slots
    status_lines = [
        f.line for f in tl04 if f.file == "templates/postmortem.md" and "status" in f.slot_name
    ]
    assert not status_lines


def test_lint_tl04_requires_template_section(tmp_path: Path) -> None:
    body = (
        "## Background\nRoot cause: The cache was cold.\n\n"
        "## Output format\nRoot cause: The cache was cold."
    )
    root = _write_skill(tmp_path, body)
    line_map = _skill_lines(root)
    findings = lint_skill(root)
    tl04 = [f for f in findings if f.rule_id == "TL04"]
    bg_lines = {f.line for f in tl04 if _line_in_section(line_map, f.line, "Background")}
    of_lines = {f.line for f in tl04 if _line_in_section(line_map, f.line, "Output format")}
    assert not bg_lines
    assert of_lines


def test_lint_clean_skill_no_findings(tmp_path: Path) -> None:
    root = tmp_path / "clean"
    shutil.copytree(FIXTURES / "clean-skill", root)
    assert lint_skill(root) == []


def test_lint_ignores_binary_and_non_text(tmp_path: Path) -> None:
    root = _write_skill(tmp_path, "# Clean\n\nNo slots here.")
    (root / "assets").mkdir()
    (root / "assets" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0:00 Intro")
    (root / "assets" / "data.bin").write_bytes(b"\x00\x01")
    (root / "templates").mkdir()
    (root / "templates" / "nul.md").write_bytes(b"Chapters: [e.g. 0:00]\x00")
    (root / "templates" / "latin.md").write_bytes(b"\xff\xfe")
    (root / "references").mkdir()
    (root / "references" / "notes.json").write_text("Chapters: [e.g. 0:00 Intro]", encoding="utf-8")
    outside = tmp_path / "outside.md"
    outside.write_text("bad", encoding="utf-8")
    link = root / "templates" / "link.md"
    try:
        link.symlink_to(outside)
    except OSError:
        if sys.platform == "win32":
            pytest.skip("symlink not supported")
        raise
    assert lint_skill(root) == []


def test_lint_skips_frontmatter(tmp_path: Path) -> None:
    root = tmp_path / "fm"
    root.mkdir()
    (root / "SKILL.md").write_text(
        '---\ndescription: e.g. "42%" and 0:00\n---\n\nChapters: [e.g. "99% growth"]\n',
        encoding="utf-8",
    )
    findings = lint_skill(root)
    assert not any("42%" in f.excerpt for f in findings)
    skill_findings = [f for f in findings if f.file == "SKILL.md"]
    assert len(skill_findings) == 1
    assert skill_findings[0].line == 5
    assert skill_findings[0].rule_id == "TL01"


def test_lint_rules_filter_and_unknown(tmp_path: Path) -> None:
    root = tmp_path / "yt"
    shutil.copytree(FIXTURES / "yt-description-writer", root)
    only = lint_skill(root, rules={"TL03"})
    assert only
    assert all(f.rule_id == "TL03" for f in only)
    with pytest.raises(ValueError, match="Unknown rule"):
        lint_skill(root, rules={"TL09"})


def test_lint_sorted_and_deduped(tmp_path: Path) -> None:
    root = tmp_path / "yt"
    shutil.copytree(FIXTURES / "yt-description-writer", root)
    findings = lint_skill(root)
    keys = [(f.rule_id, f.file, f.line) for f in findings]
    assert keys == sorted(keys, key=lambda k: (k[1] != "SKILL.md", k[1], k[2], k[0]))
    assert len(keys) == len(set(keys))


def test_lint_evidence_fixtures_flag_failure_slots(tmp_path: Path) -> None:
    yt = tmp_path / "yt"
    shutil.copytree(FIXTURES / "yt-description-writer", yt)
    yt_by_key = {(f.rule_id, f.line): f for f in lint_skill(yt) if f.file == "SKILL.md"}

    assert ("TL03", 12) in yt_by_key
    assert yt_by_key[("TL03", 12)].slot_name == "chapter"

    assert ("TL01", 16) in yt_by_key
    assert yt_by_key[("TL01", 16)].slot_name == "chapters"

    assert ("TL04", 16) in yt_by_key
    assert yt_by_key[("TL04", 16)].slot_name == "chapters"

    assert ("TL02", 21) in yt_by_key
    assert yt_by_key[("TL02", 21)].rule_id == "TL02"

    pm = tmp_path / "pm"
    shutil.copytree(FIXTURES / "postmortem-writing", pm)
    pm_skill = [f for f in lint_skill(pm) if f.file == "SKILL.md"]
    tl03_pm = [f for f in pm_skill if f.rule_id == "TL03"]
    assert len(tl03_pm) == 1
    assert tl03_pm[0].line == 11
    assert tl03_pm[0].slot_name == "quote"

    pm_tpl = [f for f in lint_skill(pm) if f.file == "templates/postmortem.md"]
    root_cause = [f for f in pm_tpl if f.rule_id == "TL04" and f.slot_name == "root cause"]
    assert len(root_cause) == 1
    assert root_cause[0].line == 3


def test_lint_is_deterministic_no_network(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "yt"
    shutil.copytree(FIXTURES / "yt-description-writer", root)

    def _no_connect(*_a, **_k):
        raise OSError("network blocked")

    def _no_subprocess(*_a, **_k):
        raise OSError("subprocess blocked")

    monkeypatch.setattr(socket.socket, "connect", _no_connect)
    monkeypatch.setattr(subprocess, "run", _no_subprocess)
    a = lint_skill(root)
    b = lint_skill(root)
    assert a == b
