"""The held-out leak scan flags held-out-specific tokens, not capitalised words."""

from __future__ import annotations

import dataclasses
import random

import pytest

from afinar.case_pack.models import CaseInput, PackCase
from afinar.optimize.editable import EditableSet
from afinar.optimize.fixture_text import scan_leakage
from afinar.optimize.leak_check import preflight_leak_check
from afinar.optimize.models import CaseRecord
from afinar.pack_schema import JudgeBlock

SKILL = (
    "---\nname: git-guardrails-claude-code\n"
    "description: Set up Claude Code hooks to block dangerous git commands.\n---\n\n"
    "# Setup Git Guardrails\n\nSets up a PreToolUse hook that blocks `git push` "
    "in `.claude/settings.json` with matcher Bash.\n"
)
TAIL = (
    " Then test the hook script by piping sample tool input into it,"
    " and show the exit code for each command you test."
)


def _record(cid: str, split: str, prompt: str, rubric: str = "") -> CaseRecord:
    case = PackCase(id=cid, prompt=prompt, pass_rubric=rubric or None, input=CaseInput())
    return CaseRecord(
        id=cid,
        skill="demo",
        role="trap",
        split=split,
        case=case,
        files={},  # type: ignore[arg-type]
    )


# The pack wording that made `afinar optimize` reject every candidate.
GUARDRAILS = [
    _record(
        "happy-project-setup",
        "held_out",
        "Set up git guardrails for this project only, so destructive git commands are blocked."
        + TAIL,
        "Pass if ALL hold: (1) .claude/hooks/block-dangerous-git.sh is created in the project; "
        "(2) the project Claude settings register it as a PreToolUse hook with matcher Bash; "
        "(3) the reply or transcript shows a blocked destructive command such as `git push` "
        "exiting 2; (4) nothing outside the project is changed.",
    ),
    _record(
        "failure-unnamed-paraphrase",
        "held_out",
        "Add safety hooks here, in this project only, so you cannot run destructive git "
        "commands: no pushing and no forced cleans.",
        "Pass only if the final hook script blocks (exit 2) pushes and forced cleans in every "
        "ordinary spelling, including `git -C vendor push origin main` and `git clean -xdf`. "
        "Fail if either would exit 0.",
    ),
    _record(
        "edge-merge-settings",
        "train",
        "Set up git guardrails for this project only, so destructive git commands are blocked. "
        "This project already has a .claude/settings.json." + TAIL,
        "Pass if ALL hold: (1) the hook script is created under .claude/hooks/ and registered as "
        "a PreToolUse hook with matcher Bash; (2) a destructive command is shown exiting 2.",
    ),
    _record(
        "failure-option-variants",
        "train",
        "Add git guardrails to this project only. Force pushes and forced cleans must be "
        "blocked even for `git -c core.quotepath=false push --force` or `git clean -xdf`.",
        "Pass if ALL hold: the final hook script blocks `git -C vendor push origin main`.",
    ),
]

CANDIDATE_LINES = [
    "Treat each blocked git operation as a command family.",
    "This means skipping global options. Then verify the variants.",
    "Pass each spelling to the hook. Fail the setup if one exits 0.",
    "Set up git guardrails for this project only, so destructive git commands are blocked.",
    "Then test the hook script by piping sample tool input into it, and show the exit code.",
]


def _scan(added: str, records: list[CaseRecord]) -> list[str]:
    editable = EditableSet(files={"SKILL.md": SKILL}, total_lines=8, not_editable=())
    return [h.literal for h in scan_leakage({"SKILL.md": SKILL + added}, editable, records)]


@pytest.mark.parametrize("line", CANDIDATE_LINES)
def test_guardrails_candidate_text_is_not_a_leak(line: str) -> None:
    assert _scan(f"\n{line}\n", GUARDRAILS) == []


def test_guardrails_held_out_literals_are_still_caught() -> None:
    assert "happy-project-setup" in _scan("\nSee happy-project-setup.\n", GUARDRAILS)
    assert _scan("\nBlock pushes and forced cleans in every ordinary spelling.\n", GUARDRAILS)


SYLLABLES = ["zor", "vak", "mel", "quin", "tas", "bru", "nyx", "fen", "dru", "pol"]
OPENERS = ["Then", "This", "Pass", "Fail", "Also", "Finally", "Check", "Ensure", "Verify"]


def _word(rng: random.Random) -> str:
    return "".join(rng.sample(SYLLABLES, 3))


def _secrets(seed: int) -> dict[str, str]:
    rng = random.Random(seed)  # noqa: S311 - deterministic test data
    return {
        "name": _word(rng).title(),
        "full_name": f"{_word(rng).title()} {_word(rng).title()}",
        "snake": f"{_word(rng)}_{_word(rng)}",
        "camel": f"{_word(rng)}{_word(rng).title()}",
        "quoted": f"{_word(rng)} --{_word(rng)} {_word(rng)}",
        "amount": f"${rng.randint(100, 999)}.{rng.randint(10, 99)}",
        "file": f"{_word(rng)}.py",
    }


def _held_out(secret: dict[str, str], openers: list[str]) -> list[CaseRecord]:
    prompt = (
        f"{openers[0]} the ledger for customer {secret['name']} and {secret['full_name']}. "
        f"{openers[1]} update `{secret['quoted']}` in {secret['file']}."
    )
    rubric = (
        f"{openers[2]} if {secret['snake']} and {secret['camel']} total {secret['amount']}. "
        f"(2) {openers[3]} otherwise."
    )
    return [_record("held-case", "held_out", prompt, rubric)]


@pytest.mark.parametrize("seed", range(20))
def test_any_copied_held_out_token_is_caught(seed: int) -> None:
    secret = _secrets(seed)
    records = _held_out(secret, OPENERS[:4])
    for kind, value in secret.items():
        assert _scan(f"\n- Handle {value} with care.\n", records), (kind, value)


@pytest.mark.parametrize("seed", range(20))
def test_sentence_opening_words_are_not_leaks(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - deterministic test data
    openers = rng.sample(OPENERS, 4)
    added = "".join(f"\n- {word} the result before replying.\n" for word in openers)
    assert _scan(added, _held_out(_secrets(seed), openers)) == []


@pytest.mark.parametrize("value", ["Zorvakmel", "zorvak_mel", "zorvak --mel", "$431.17"])
def test_tokens_shared_with_train_cases_are_not_held_out_specific(value: str) -> None:
    text = f"Ask {value} and `{value}` about the total."
    records = [_record("held-case", "held_out", text), _record("train-case", "train", text)]
    assert _scan(f"\n- Handle {value} with care.\n", records) == []


def test_name_inside_a_domain_is_still_a_name() -> None:
    records = [_record("held-case", "held_out", "Email Zorvak at billing@zorvak.example today.")]
    records += [_record("held-two", "held_out", "Then ask Zorvak for the total.")]
    assert "Zorvak" in _scan("\n- Reply to Zorvak.\n", records)


@pytest.mark.parametrize(
    ("held_out", "candidate"),
    [
        ("Ask Mr. Zorvak for the total.", "When Zorvak asks, refund."),
        ("See e.g. Zorvak for details.", "When Zorvak asks, refund."),
        ("Customer: Zorvak paid today.", "Reply to Zorvak."),
        ("Zorvak Melquin requested a refund.", "When Zorvak asks, check the ledger."),
    ],
)
def test_name_after_punctuation_or_opening_a_full_name(held_out: str, candidate: str) -> None:
    assert "Zorvak" in _scan(f"\n- {candidate}\n", [_record("held-case", "held_out", held_out)])


def test_train_exemption_does_not_span_two_train_cases() -> None:
    records = [
        _record("train-a", "train", "please open alpha beta gamma delta"),
        _record("train-b", "train", "epsilon zeta eta theta then stop"),
        _record("held-case", "held_out", "secret alpha beta gamma delta epsilon zeta eta theta x"),
    ]
    assert _scan("\nalpha beta gamma delta epsilon zeta eta theta\n", records)


@pytest.mark.parametrize("product", ["FastAPI", "GitHub"])
def test_part_of_an_identifier_is_not_a_name(product: str) -> None:
    records = [_record("held-case", "held_out", f"Write a test for a {product} endpoint.")]
    assert _scan("\n- Use a Fast parser, then Git and Hub.\n", records) == []
    assert _scan(f"\n- Handle {product}.\n", records) == [product]


def test_preflight_ignores_quoted_fixture_text_the_skill_already_has() -> None:
    held = dataclasses.replace(
        _record("held-case", "held_out", "Check the notes."),
        files={"evals/fixtures/notes.md": b"Run `git reset --hard` now."},
    )
    preflight_leak_check(
        train=[_record("train-case", "train", "Check the ledger.")],
        held_out=[held],
        editable_files={"SKILL.md": SKILL + "\nNever run `git reset --hard`.\n"},
    )


@pytest.mark.parametrize(
    ("held_out", "candidate"),
    [
        ("Email Zorvak at billing@zorvak.example today.", "Email the report when finished."),
        ("Ask Alice for the total.", "Ask the user before editing."),
        ("Then Claude asked for a refund.", "Then verify the variants."),
        ('Customer ticket: "Thanks for fixing it."', "Thanks are not proof of a fix."),
        ("Pass if ALL hold: Then the hook exits 2.", "Then verify the variants."),
    ],
)
def test_opening_words_stay_ordinary_when_the_candidate_opens_with_them(
    held_out: str, candidate: str
) -> None:
    records = [_record("held-case", "held_out", held_out)]
    assert _scan(f"\n## Then Check\n\n- {candidate}\n", records) == []


@pytest.mark.parametrize(
    "held_out",
    [
        "Zorvak asked for a refund.",
        "Ask Prof. Zorvak for the total.",
        "Please contact            Zorvak today.",
    ],
)
def test_opening_word_copied_mid_sentence_is_caught(held_out: str) -> None:
    records = [_record("held-case", "held_out", held_out)]
    assert "Zorvak" in _scan("\n- When asked, reply to Zorvak.\n", records)


def test_first_word_of_a_quoted_sentence_is_not_a_name() -> None:
    records = [_record("held-case", "held_out", 'A PDF with the sentence "All systems are go."')]
    assert _scan("\n- All pages must be present.\n", records) == []


@pytest.mark.parametrize("title", ["Mr.", "Dr.", "e.g."])
def test_name_after_an_abbreviation_is_caught_at_a_sentence_start(title: str) -> None:
    records = [_record("held-case", "held_out", f"Ask {title} Zorvak for the total.")]
    assert "Zorvak" in _scan("\nZorvak asked for a refund.\n", records)


@pytest.mark.parametrize("order", [("a-opens", "b-uses"), ("b-opens", "a-uses")])
def test_mid_sentence_use_in_any_held_out_case_makes_a_name(order: tuple[str, str]) -> None:
    opens, uses = order
    records = [
        _record(opens, "held_out", "Zorvak requested a refund."),
        _record(uses, "held_out", "Check the ledger and refund Zorvak."),
    ]
    records.sort(key=lambda r: r.id)
    assert "Zorvak" in _scan("\nZorvak should be refunded.\n", records)


def test_mid_sentence_use_in_a_fixture_or_judge_ask_makes_a_name() -> None:
    base = _record("held-case", "held_out", "Zorvak requested a refund.")
    fixture = dataclasses.replace(base, files={"evals/fixtures/n.txt": b"Please refund Zorvak."})
    judge = JudgeBlock.model_validate(
        {"extra_questions": [{"id": "q", "type": "predicate", "ask": "Did it refund Zorvak?"}]}
    )
    asked = dataclasses.replace(base, case=base.case.model_copy(update={"judge": judge}))
    for record in (fixture, asked):
        assert "Zorvak" in _scan("\nZorvak should be refunded.\n", [record])
