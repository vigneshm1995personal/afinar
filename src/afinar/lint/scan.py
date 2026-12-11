"""File discovery and lint orchestration."""

from __future__ import annotations

import os
from collections.abc import Collection
from pathlib import Path

from afinar.lint.finding import LintFinding
from afinar.lint.patterns import HEADING, RULE_IDS, SCAN_DIRS, TEMPLATE_SECTION, TEXT_SUFFIXES
from afinar.lint.rules import check_tl01, check_tl02_blocks, check_tl03, check_tl04


def iter_text_files(skill_root: Path) -> list[Path]:
    ordered: list[Path] = []
    skill_md = skill_root / "SKILL.md"
    if skill_md.is_file():
        ordered.append(skill_md)
    extra: list[Path] = []
    for dirname in SCAN_DIRS:
        base = skill_root / dirname
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames.sort()
            filenames.sort()
            for fname in filenames:
                extra.append(Path(dirpath) / fname)
    extra.sort(key=lambda p: p.relative_to(skill_root).as_posix())
    return ordered + extra


def read_text_file(path: Path) -> str | None:
    if path.is_symlink():
        return None
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    from afinar.lint.patterns import MAX_FILE_BYTES

    if st.st_size > MAX_FILE_BYTES:
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return None


def lint_text(
    text: str,
    *,
    rel_path: str,
    rules: Collection[str] | None = None,
) -> list[LintFinding]:
    active = set(RULE_IDS if rules is None else rules)
    for rid in active:
        if rid not in RULE_IDS:
            raise ValueError(f"Unknown rule: {rid}")

    lines = text.replace("\r\n", "\n").split("\n")
    findings: list[LintFinding] = []
    seen: set[tuple[str, str, int]] = set()

    def add(f: LintFinding) -> None:
        key = (f.rule_id, f.file, f.line)
        if key in seen:
            return
        seen.add(key)
        findings.append(f)

    heading_stack: list[tuple[int, str]] = []
    in_frontmatter = rel_path == "SKILL.md" and lines and lines[0].strip() == "---"
    template_section_level: int | None = None

    tl02_findings, _tl02_skip = check_tl02_blocks(lines, rel_path)
    if "TL02" in active:
        for f in tl02_findings:
            add(f)

    for idx, line in enumerate(lines):
        line_no = idx + 1

        if in_frontmatter:
            if line.strip() == "---" and line_no > 1:
                in_frontmatter = False
            continue

        if line.strip().startswith("<!--") and line.strip().endswith("-->"):
            continue

        hm = HEADING.match(line)
        if hm:
            level = len(hm.group(1))
            if template_section_level is not None and level <= template_section_level:
                template_section_level = None
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_text = hm.group(2).strip()
            heading_stack.append((level, heading_text))
            if TEMPLATE_SECTION.search(heading_text):
                template_section_level = level

        current_heading = heading_stack[-1][1] if heading_stack else ""
        in_template = template_section_level is not None

        if "TL01" in active:
            f1 = check_tl01(line, current_heading, line_no, rel_path)
            if f1:
                add(f1)

        if "TL03" in active:
            f3 = check_tl03(line, current_heading, line_no, rel_path)
            if f3:
                add(f3)

        if "TL04" in active:
            f4 = check_tl04(line, line_no, rel_path, in_template_section=in_template)
            if f4:
                add(f4)

    findings.sort(key=lambda f: (f.file != "SKILL.md", f.file, f.line, f.rule_id))
    return findings


def lint_skill(
    skill_root: Path,
    *,
    rules: Collection[str] | None = None,
) -> list[LintFinding]:
    skill_root = skill_root.resolve()
    if not (skill_root / "SKILL.md").is_file():
        raise FileNotFoundError(skill_root / "SKILL.md")

    all_findings: list[LintFinding] = []
    seen: set[tuple[str, str, int]] = set()

    for path in iter_text_files(skill_root):
        rel = path.relative_to(skill_root).as_posix()
        file_text = read_text_file(path)
        if file_text is None:
            continue
        for f in lint_text(file_text, rel_path=rel, rules=rules):
            key = (f.rule_id, f.file, f.line)
            if key in seen:
                continue
            seen.add(key)
            all_findings.append(f)

    all_findings.sort(key=lambda f: (f.file != "SKILL.md", f.file, f.line, f.rule_id))
    return all_findings
