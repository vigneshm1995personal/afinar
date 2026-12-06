from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "skillgate_ai"

_BRANDED_ENV_RE = re.compile(
    r"""(os\.environ(\.get|\.setdefault|\.pop)?\s*[\[(]\s*|getenv\(\s*|["'](SKILLGATE|AFINAR)_\w*["']\s+(not\s+)?in\s+os\.environ)["']?(SKILLGATE|AFINAR)_"""
)


def test_no_direct_branded_env_reads_outside_helper() -> None:
    hits: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC)
        if rel.name == "compat_env.py":
            continue
        if "optimize" in rel.parts or "examples" in rel.parts:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if _BRANDED_ENV_RE.search(line):
                hits.append(f"{rel}:{lineno}: {line.strip()}")
    assert hits == [], "\n".join(hits)


def test_no_hardcoded_legacy_state_dir_paths() -> None:
    hits: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC)
        if rel.name == "compat_paths.py":
            continue
        if "optimize" in rel.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if '/ ".skillgate"' in text or '/ "skillgate.yaml"' in text:
            for lineno, line in enumerate(text.splitlines(), start=1):
                if '/ ".skillgate"' in line or '/ "skillgate.yaml"' in line:
                    hits.append(f"{rel}:{lineno}: {line.strip()}")
    assert hits == [], "\n".join(hits)
