from __future__ import annotations

from pathlib import Path

from skillgate_ai.optimize.layout import create_layout


def test_eval_slots_match_parallel(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "SKILL.md").write_text("---\nname: p\n---\n", encoding="utf-8")
    (pack / "evals").mkdir()
    (pack / "evals" / "cases.yaml").write_text(
        "schema: 1\ncases: []\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    layout = create_layout(pack, tmp_path, out, slots=3)
    assert len(layout.eval_slots) == 3
    for slot in layout.eval_slots:
        assert slot.is_dir()
