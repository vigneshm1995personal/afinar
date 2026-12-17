"""CHOE-76: case and extra-question id rules accept hyphens and underscores."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from afinar.case_pack.models import PackCase
from afinar.case_pack.store import load_case_pack
from afinar.errors import SuiteError
from afinar.judge_providers.jev import _openrouter_questions
from afinar.judge_spec.parse import parse_extra_question, resolve_judge_spec
from afinar.pack_schema import case_id_slug


def test_case_id_accepts_hyphens_and_underscores() -> None:
    assert PackCase(id="my_case-1", prompt="p").id == "my_case-1"


def test_case_id_rejects_uppercase_and_spaces() -> None:
    with pytest.raises(ValidationError, match="hyphens, and underscores"):
        PackCase(id="My Case", prompt="p")


def test_extra_question_id_accepts_hyphens_and_underscores() -> None:
    q = parse_extra_question({"id": "cites-source_2", "type": "yes/no", "ask": "Cites a source?"})
    assert q.id == "cites-source_2"


def test_extra_question_id_requires_leading_letter() -> None:
    with pytest.raises(SuiteError) as exc_info:
        parse_extra_question({"id": "2abc", "type": "yes/no", "ask": "x"})
    assert "hyphens, and underscores" in str(exc_info.value)


def test_extra_question_bad_id_hint_suggests_valid_id() -> None:
    with pytest.raises(SuiteError) as exc_info:
        parse_extra_question({"id": "Bad Id", "type": "yes/no", "ask": "x"})
    assert exc_info.value.hint is not None
    assert exc_info.value.hint.startswith("Try: bad_id.")
    assert "Use underscores, not hyphens" not in exc_info.value.hint


def test_extra_question_id_too_long_still_rejected() -> None:
    with pytest.raises(SuiteError):
        parse_extra_question({"id": "a" * 65, "type": "yes/no", "ask": "x"})


def test_case_id_slug_preserves_underscores() -> None:
    assert case_id_slug("my_case") == "my_case"
    assert case_id_slug("My Case!") == "my-case"
    assert case_id_slug("") == "case"


def test_load_case_pack_accepts_underscore_case_and_hyphen_question(tmp_path: Path) -> None:
    root = tmp_path / "demo"
    root.mkdir()
    (root / "SKILL.md").write_text(
        "---\nname: demo\ndescription: A demo skill for testing ids.\n---\n# demo\n",
        encoding="utf-8",
    )
    (root / "evals").mkdir()
    import yaml

    (root / "evals" / "cases.yaml").write_text(
        yaml.dump(
            {
                "schema": 1,
                "skill": "demo",
                "cases": [
                    {
                        "id": "first_case",
                        "status": "pinned",
                        "prompt": "p",
                        "should_trigger": True,
                    }
                ],
                "judge": {
                    "extra_questions": [
                        {"id": "cites-source", "type": "predicate", "ask": "Cites?"}
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    pack = load_case_pack(root)
    assert pack.cases[0].id == "first_case"
    spec = resolve_judge_spec(pack=pack.judge.model_dump() if pack.judge else None)
    extra_ids = [q.id for q in spec.questions if q.scope == "pack"]
    assert "cites-source" in extra_ids


def test_openrouter_questions_keep_hyphen_ids() -> None:
    out = _openrouter_questions(
        [{"name": "cites-source", "type": "predicate", "instructions": "x"}]
    )
    assert "cites-source" in out
