from __future__ import annotations

import ast
import fnmatch
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST_FILE = ROOT / "tests" / "rename_allowlist.txt"
R1_RE = re.compile(r"\bskillgate_ai\b(?!-|\.egg-info|\.dist-info)")
PRAGMA = "afinar: keep-legacy"
BRAND_RE = re.compile(r"(?i)skillgate")

PKG_ALLOWLIST = (
    "src/skillgate_ai/**",
    "scripts/rename_codemod.py",
    "scripts/extract-from-skillgate-ai.sh",
    "tests/test_rename_*.py",
    "tests/test_legacy_cli.py",
    "tests/assert_wheel_ui.py",
    "pyproject.toml",
    "CHANGELOG.md",
    "docs/proof/**",
    "docs/plans/**",
    "docs/specs/**",
    "docs/mcp.md",
    "docs/audit-scorecard.md",
    "web/src/lib/collapse-assistant-spans.ts",
    "web/src/lib/metrics-label.ts",
    "web/src/lib/parse-transcript-steps.ts",
)

FIXED_BRAND_GLOBS = PKG_ALLOWLIST + (
    "tests/rename_allowlist.txt",
    "src/afinar/compat_env.py",
    "src/afinar/compat_paths.py",
    "src/afinar/_legacy_cli.py",
    "tests/test_compat_*.py",
    "tests/fixtures/**",
)

HEADER = "# Shrinking allowlist: PR3/PR4 remove entries; never add."


def _glob_match(path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(path, pat) for pat in patterns)


def _git_files() -> list[str]:
    out = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    return [p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]


def _allowlist_entries() -> list[str]:
    lines = ALLOWLIST_FILE.read_text(encoding="utf-8").splitlines()
    assert lines[0] == HEADER
    return lines[1:]


BRAND_ALLOWLIST_MAX = 244


def test_no_legacy_package_identifier_outside_allowlist() -> None:
    for rel in _git_files():
        if not _glob_match(rel, PKG_ALLOWLIST):
            path = ROOT / rel
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if PRAGMA in line:
                    continue
                if R1_RE.search(line):
                    pytest.fail(f"{rel}:{i}: skillgate_ai outside allowlist")


def test_pragma_only_in_known_files() -> None:
    allowed = {
        "tests/assert_wheel_ui.py",
        ".github/workflows/gate.yml",
        "scripts/rename_codemod.py",
        "tests/test_rename_codemod.py",
        "tests/test_rename_allowlist.py",
    }
    for rel in _git_files():
        try:
            text = ROOT / rel
            content = text.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if PRAGMA not in content:
            continue
        assert rel in allowed, f"unexpected pragma in {rel}"


def test_brand_word_only_in_allowlisted_files() -> None:
    entries = set(_allowlist_entries())
    for rel in _git_files():
        if _glob_match(rel, FIXED_BRAND_GLOBS) or rel in entries:
            continue
        try:
            content = (ROOT / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if BRAND_RE.search(content):
            pytest.fail(f"{rel} matches brand but is not allowlisted")


def test_brand_allowlist_has_no_stale_entries() -> None:
    tracked = set(_git_files())
    for rel in _allowlist_entries():
        assert rel in tracked, rel
        content = (ROOT / rel).read_text(encoding="utf-8")
        assert BRAND_RE.search(content), rel


def test_brand_allowlist_cap() -> None:
    assert len(_allowlist_entries()) <= BRAND_ALLOWLIST_MAX


def test_afinar_never_imports_legacy_package() -> None:
    for path in (ROOT / "src" / "afinar").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "skillgate_ai", path
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.module != "skillgate_ai", path
                assert not node.module.startswith("skillgate_ai."), path


def test_codemod_lint_clean_on_repo() -> None:
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "rename_codemod", ROOT / "scripts" / "rename_codemod.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    report = mod.run(ROOT, "lint")
    assert not report.pending
    assert not report.manual
