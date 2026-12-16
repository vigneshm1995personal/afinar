from __future__ import annotations

import json
from pathlib import Path

from afinar.judge_spec import JudgeQuestion, JudgeSpec, builtin_questions
from afinar.span_facts import resolve_log_facts

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "choe68" / "emails-reply-not-declared.json"


def _spec_from_fixture(blob: dict) -> JudgeSpec:
    extras: list[JudgeQuestion] = []
    for qid, row in (blob.get("extra_questions") or {}).items():
        extras.append(
            JudgeQuestion(
                id=str(qid),
                type=str(row.get("type") or "predicate"),
                ask=str(row.get("instructions") or ""),
            )
        )
    return JudgeSpec(questions=tuple(builtin_questions() + extras), min_confidence=0.5)


def test_emails_fixture_reproduces_legacy_reply_missing() -> None:
    blob = json.loads(FIXTURE.read_text(encoding="utf-8"))
    spec = _spec_from_fixture(blob)
    facts = resolve_log_facts(
        spec, None, outputs=blob["outputs"], skill_instructions=blob["skill_text"]
    )
    assert any(v.get("reason") == "reply.txt missing" for v in facts.values())


def test_emails_fixture_not_fail_after_fix() -> None:
    blob = json.loads(FIXTURE.read_text(encoding="utf-8"))
    spec = _spec_from_fixture(blob)
    facts = resolve_log_facts(
        spec,
        None,
        outputs=blob["outputs"],
        skill_instructions=blob["skill_text"],
        expected_output_paths=blob["expected_output_paths"],
    )
    assert not any(v.get("reason") == "reply.txt missing" for v in facts.values())
    for value in facts.values():
        assert value.get("probability") == 1.0
