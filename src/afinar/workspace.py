"""Create a Skill Gate workspace and a new skill pack."""

from __future__ import annotations

from pathlib import Path

from skillgate_ai.compat_paths import NEW_PROJECT_DIRNAME
from skillgate_ai.scaffold import create_pack, scaffold_trigger_cases

IGNORE_LINE = ".skillgate/"
IGNORE_LINES: tuple[str, ...] = (IGNORE_LINE, NEW_PROJECT_DIRNAME + "/")


def init_workspace(root: str | Path) -> Path:
    dest = Path(root).expanduser().resolve()
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "skills").mkdir(parents=True, exist_ok=True)
    gitignore = dest / ".gitignore"
    if gitignore.is_file():
        text = gitignore.read_text(encoding="utf-8")
        missing = [
            line for line in IGNORE_LINES if line not in text.splitlines() and line not in text
        ]
        if missing:
            gitignore.write_text(text.rstrip() + "\n" + "\n".join(missing) + "\n", encoding="utf-8")
    else:
        gitignore.write_text("\n".join(IGNORE_LINES) + "\n", encoding="utf-8")
    return dest


def new_skill(root: str | Path, name: str) -> Path:
    workspace = init_workspace(root)
    dest = create_pack(workspace / "skills", name)
    scaffold_trigger_cases(dest)
    return dest
