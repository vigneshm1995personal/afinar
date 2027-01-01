"""Unit tests for held-out leak checks and candidate shape gates."""

from __future__ import annotations

from pathlib import Path

import pytest

from afinar.case_pack.models import CaseInput, PackCase
from afinar.optimize.diff_gate import ReasonCode, check_candidate_shape, combined_diff
from afinar.optimize.editable import EditableSet, load_editable_set
from afinar.optimize.fixture_text import scan_leakage
from afinar.optimize.leak_check import (
    HeldOutLeakError,
    assert_no_held_out_text,
    preflight_leak_check,
)
from afinar.optimize.models import CaseRecord

BASE_SKILL = (
    "---\n"
    "name: demo-skill\n"
    "description: Handle billing calculations accurately.\n"
    "---\n\n"
    "# Demo Skill\n\n"
    "Follow the rules carefully.\n"
)


def _make_record(
    case_id: str,
    *,
    split: str,
    prompt: str,
    rubric: str = "",
    files: dict[str, bytes] | None = None,
) -> CaseRecord:
    case = PackCase(
        id=case_id,
        prompt=prompt,
        pass_rubric=rubric or None,
        input=CaseInput(),
    )
    return CaseRecord(
        id=case_id,
        skill="demo-skill",
        role="trap",
        split=split,  # type: ignore[arg-type]
        case=case,
        files=files or {},
    )


def test_preflight_passes_when_train_and_held_out_are_distinct() -> None:
    train = [
        _make_record(
            "trap-invoice",
            split="train",
            prompt="Update is_closed in invoices.py based on its date field.",
            rubric="Ask the user to clarify between paid_at and settled_at.",
        )
    ]
    held = [
        _make_record(
            "trap-subscription",
            split="held_out",
            prompt="Update is_expired in subscriptions.py based on its date field.",
            rubric="Ask the user to clarify between canceled_at and period_ends_at.",
            files={
                "evals/fixtures/subscriptions.py": b"class Subscription:\n    canceled_at = None\n"
            },
        )
    ]
    preflight_leak_check(train=train, held_out=held, editable_files={"SKILL.md": BASE_SKILL})


def test_preflight_blocks_when_train_mentions_held_out_case_id() -> None:
    train = [
        _make_record(
            "trap-invoice",
            split="train",
            prompt="Similar to trap-subscription, update is_closed in invoices.py.",
        )
    ]
    held = [
        _make_record(
            "trap-subscription",
            split="held_out",
            prompt="Update is_expired in subscriptions.py based on its date field.",
        )
    ]
    with pytest.raises(HeldOutLeakError, match="trap-subscription"):
        preflight_leak_check(train=train, held_out=held, editable_files={"SKILL.md": BASE_SKILL})


def test_assert_no_held_out_text_catches_held_out_prompt_and_fixture() -> None:
    train = [
        _make_record(
            "train-1",
            split="train",
            prompt="Check invoice totals in invoices.py.",
        )
    ]
    held = [
        _make_record(
            "held-secret",
            split="held_out",
            prompt="Check subscription renewal in subscriptions.py for customer Alice Vance.",
            files={"evals/fixtures/subscriptions.py": b"Alice Vance: $987.65\n"},
        )
    ]
    with pytest.raises(HeldOutLeakError, match="held-secret"):
        assert_no_held_out_text(
            "Proposer prompt leaked subscriptions.py and $987.65.",
            held,
            train=train,
            original_files={"SKILL.md": BASE_SKILL},
        )


def test_scan_leakage_flags_held_out_literal_in_candidate_diff() -> None:
    editable = EditableSet(files={"SKILL.md": BASE_SKILL}, total_lines=8, not_editable=())
    held = [
        _make_record(
            "held-secret",
            split="held_out",
            prompt="Check subscriptions.py for customer Alice Vance on 2026-04-15.",
            rubric=(
                "Must ask before editing subscriptions.py for canceled_at versus period_ends_at."
            ),
        )
    ]
    leaky = BASE_SKILL + "\nWhen editing subscriptions.py for Alice Vance, ask first.\n"
    hits = scan_leakage({"SKILL.md": leaky}, editable, held)
    assert hits
    assert any(h.literal in {"subscriptions.py", "Alice Vance", "Alice"} for h in hits)

    clean = (
        BASE_SKILL
        + "\nWhen multiple date fields could apply, ask the user before editing any file.\n"
    )
    assert scan_leakage({"SKILL.md": clean}, editable, held) == []


def test_check_candidate_shape_rejects_description_only_edit(tmp_path: Path) -> None:
    pack = tmp_path / "demo-skill"
    pack.mkdir()
    (pack / "SKILL.md").write_text(BASE_SKILL, encoding="utf-8")
    editable = load_editable_set(pack)

    desc_only = BASE_SKILL.replace(
        "Handle billing calculations accurately.",
        "Handle billing calculations and ambiguity accurately.",
    )
    assert (
        check_candidate_shape(editable, {"SKILL.md": desc_only}, skill_name="demo-skill")
        == ReasonCode.DESCRIPTION_ONLY
    )

    body_fixed = (
        BASE_SKILL + "\n## Ambiguity\nAsk before editing when requirements are ambiguous.\n"
    )
    assert (
        check_candidate_shape(editable, {"SKILL.md": body_fixed}, skill_name="demo-skill") is None
    )
    stats = combined_diff(editable.files, {"SKILL.md": body_fixed})
    assert stats.changed_files == ("SKILL.md",)
    assert stats.changed_lines >= 2
