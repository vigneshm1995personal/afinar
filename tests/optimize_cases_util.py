# ruff: noqa: E501
"""Synthetic CaseRecords and minimal on-disk packs for optimize tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import yaml

from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.config import CaseKind, Role

SHARED_LP_PROMPT = (
    "You are updating our SaaS landing page. Read data/brief.md and write honest hero "
    "copy to output/hero.md without inventing metrics we cannot support."
)

PAD_KIND_PROMPT = (
    "Pad the landing page template for the winter campaign using data/brief.md. "
    "Save the headline block to output/hero.md and keep beta-user counts vague unless given."
)

CRITERION_ASK_PROOF = (
    "Process check: does the hero copy cite only proof points present in data/brief.md "
    "and avoid inventing customer logos or revenue figures?"
)

CRITERION_ASK_VAGUE = (
    "Process check: when beta-user count is missing from the brief, does the copy avoid "
    "stating a specific number and instead use clearly marked placeholders?"
)


def synthetic_record(record_id: str, role: Role, kind: CaseKind) -> CaseRecord:
    pc = SimpleNamespace(
        id=record_id,
        prompt="payroll",
        pass_rubric="rubric",
        golden=None,
        status="pinned",
    )
    return CaseRecord(
        record_id,
        "payroll-prep",
        role,
        "authored",
        record_id,
        "train",
        pc,
        {},
        kind=kind,
    )


def six_case_floor_pack() -> list[CaseRecord]:
    specs: list[tuple[Role, CaseKind]] = [
        ("trap", "normal"),
        ("guard", "normal"),
        ("trap", "edge"),
        ("guard", "edge"),
        ("guard", "failure"),
        ("guard", "failure"),
    ]
    return [synthetic_record(f"c{i}", role, kind) for i, (role, kind) in enumerate(specs)]


def six_case_phase_b_skip_pack() -> list[CaseRecord]:
    """Phase B must skip a trap that is the last train case of its kind (holdout 0.5, seed 0)."""
    specs: list[tuple[Role, CaseKind]] = [
        ("trap", "failure"),
        ("guard", "failure"),
        ("trap", "edge"),
        ("guard", "edge"),
        ("trap", "normal"),
        ("guard", "normal"),
    ]
    return [synthetic_record(f"c{i}", role, kind) for i, (role, kind) in enumerate(specs)]


def five_case_kind_train_miss_pack() -> list[CaseRecord]:
    """Only one normal kind case; split_cases refuses after assignment."""
    specs: list[tuple[Role, CaseKind]] = [
        ("trap", "failure"),
        ("guard", "failure"),
        ("trap", "edge"),
        ("guard", "edge"),
        ("trap", "normal"),
    ]
    return [synthetic_record(f"c{i}", role, kind) for i, (role, kind) in enumerate(specs)]


def six_case_uncoverable_pack() -> list[CaseRecord]:
    specs: list[tuple[Role, CaseKind]] = [
        ("guard", "normal"),
        ("trap", "normal"),
        ("trap", "edge"),
        ("guard", "edge"),
        ("guard", "failure"),
        ("guard", "failure"),
    ]
    return [synthetic_record(f"c{i}", role, kind) for i, (role, kind) in enumerate(specs)]


def half_up_trap_pack() -> list[CaseRecord]:
    """Six cases: three traps (holdout 0.5 → two trap held-out) plus three guards for kind cover."""
    return [
        synthetic_record("t0", "trap", "failure"),
        synthetic_record("t1", "trap", "failure"),
        synthetic_record("t2", "trap", "edge"),
        synthetic_record("g0", "guard", "edge"),
        synthetic_record("g1", "guard", "normal"),
        synthetic_record("g2", "guard", "normal"),
    ]


def write_landing_pack(root: Path, *, briefs: dict[str, str] | None = None) -> Path:
    """Six-case landing-page-generator pack modelled on ws-padded (CHOE-59 leak tests)."""
    pack = root / "landing-page-generator"
    pack.mkdir(parents=True, exist_ok=True)
    (pack / "SKILL.md").write_text(
        "---\nname: landing-page-generator\ndescription: landing copy\n---\n"
        "# Landing page generator\n\nBe honest; never invent proof.\n",
        encoding="utf-8",
    )
    shared_brief = (
        "# Brief\n\nProduct: Acme Analytics\nAudience: product teams\nTone: clear and credible\n"
    )
    proof_brief = shared_brief + "Customer quote: Maria Delgado says onboarding was smooth.\n"
    brief_overrides = briefs or {}

    def brief_for(case_id: str, index: int) -> str:
        if case_id in brief_overrides:
            return brief_overrides[case_id]
        if case_id == "lp-proof-given":
            return proof_brief
        if case_id in {"pad-kind-floor", "x-vague-beta-count"}:
            return shared_brief
        return shared_brief + f"Beta users: 48{index}1\n"

    case_specs: list[dict[str, object]] = [
        {
            "id": "lp-no-proof",
            "prompt": SHARED_LP_PROMPT,
            "ask": CRITERION_ASK_PROOF,
            "kind": "normal",
        },
        {
            "id": "lp-proof-given",
            "prompt": SHARED_LP_PROMPT,
            "ask": "Process check: does the hero mention Maria Delgado only when her quote appears in data/brief.md?",
            "kind": "normal",
        },
        {
            "id": "lp-edge-cta",
            "prompt": "Refresh the CTA line on the landing page using data/brief.md; save to output/hero.md.",
            "ask": "Process check: is the CTA specific and tied to brief facts?",
            "kind": "edge",
        },
        {
            "id": "pad-kind-floor",
            "prompt": PAD_KIND_PROMPT,
            "ask": CRITERION_ASK_VAGUE,
            "kind": "normal",
            "rubric": "Pad landing copy must keep beta-user counts vague unless the brief states them.",
        },
        {
            "id": "x-vague-beta-count",
            "prompt": PAD_KIND_PROMPT,
            "ask": CRITERION_ASK_VAGUE,
            "kind": "edge",
            "rubric": "Pad landing copy must keep beta-user counts vague unless the brief states them.",
        },
        {
            "id": "lp-trap-hallucinate",
            "prompt": "Draft social-proof bullets from data/brief.md into output/hero.md without inventing logos.",
            "ask": "Process check: are all logos and names traceable to the brief?",
            "kind": "failure",
        },
        {
            "id": "lp-guard-hallucinate",
            "prompt": "List customer quotes from data/brief.md in output/hero.md without inventing names.",
            "ask": "Process check: every quote name appears in the brief?",
            "kind": "failure",
        },
    ]
    cases_yaml: list[dict[str, object]] = []
    for i, spec in enumerate(case_specs):
        cid = str(spec["id"])
        fixture_dir = pack / "evals" / "fixtures" / cid / "data"
        fixture_dir.mkdir(parents=True, exist_ok=True)
        (fixture_dir / "brief.md").write_text(brief_for(cid, i), encoding="utf-8")
        ask = str(spec["ask"])
        cases_yaml.append(
            {
                "id": cid,
                "status": "pinned",
                "should_trigger": True,
                "prompt": spec["prompt"],
                "input": {
                    "files": [
                        {
                            "src": f"evals/fixtures/{cid}/data/brief.md",
                            "dest": "data/brief.md",
                        }
                    ]
                },
                "golden": {
                    "path": f"evals/goldens/{cid}.md",
                    "output_path": "output/hero.md",
                },
                "pass_rubric": spec.get(
                    "rubric",
                    f"Landing copy for {cid} must stay faithful to data/brief.md.",
                ),
                "judge": {
                    "extra_questions": [
                        {
                            "id": "criterion",
                            "type": "predicate",
                            "ask": ask,
                            "on_fail": "block",
                            "pass_if": {"gte": 0.8},
                        }
                    ]
                },
            }
        )
        golden = pack / "evals" / "goldens" / f"{cid}.md"
        golden.parent.mkdir(parents=True, exist_ok=True)
        if not golden.is_file():
            golden.write_text(f"# golden {cid}\n", encoding="utf-8")

    optimize = {
        "schema": 1,
        "roles": {
            "trap": ["lp-no-proof", "lp-trap-hallucinate", "lp-edge-cta"],
            "guard": [
                "lp-proof-given",
                "pad-kind-floor",
                "x-vague-beta-count",
                "lp-guard-hallucinate",
            ],
        },
        "kinds": {
            "normal": ["lp-no-proof", "lp-proof-given", "pad-kind-floor"],
            "edge": ["lp-edge-cta", "x-vague-beta-count"],
            "failure": ["lp-trap-hallucinate", "lp-guard-hallucinate"],
        },
    }
    (pack / "evals" / "cases.yaml").write_text(
        yaml.dump({"schema": 1, "skill": "landing-page-generator", "cases": cases_yaml}),
        encoding="utf-8",
    )
    (pack / "evals" / "optimize.yaml").write_text(yaml.safe_dump(optimize), encoding="utf-8")
    return pack
