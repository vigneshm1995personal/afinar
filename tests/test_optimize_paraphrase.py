from __future__ import annotations

from pathlib import Path

from skillgate_ai.case_pack.store import load_case_pack
from skillgate_ai.optimize.budget import SpendEstimate, SpendLedger
from skillgate_ai.optimize.cases import records_from_pack
from skillgate_ai.optimize.config import (
    default_project_for_pack,
    load_optimize_yaml,
    parse_role_spec,
    resolve_roles,
)
from skillgate_ai.optimize.layout import create_layout
from skillgate_ai.optimize.paraphrase import paraphrase_ok, paraphrase_prompt

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def test_paraphrase_ok_requires_change() -> None:
    assert not paraphrase_ok("same", "same", keep=())
    assert paraphrase_ok("a b", "a c", keep=("a",))


def test_paraphrase_ok_keeps_tokens() -> None:
    assert not paraphrase_ok("hello world", "hello there", keep=("world",))


def test_paraphrase_prompt_records_ledger() -> None:
    pack = load_case_pack(EXPANDED)
    roles = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")["roles"]
    role_map, _ = resolve_roles(
        [c.id for c in pack.cases], traps=roles["trap"], guards=roles["guard"], file_roles=roles
    )
    rec = records_from_pack(EXPANDED, pack, role_map)[0]
    est = SpendEstimate(1, 0, 0, 0, 0, 0, 0, "fallback", {}, {}, 0, 0)
    led = SpendLedger(cap_usd=None, cap_tokens=None, plan=est)
    layout = create_layout(EXPANDED, default_project_for_pack(EXPANDED), EXPANDED.parent / "op")
    out = paraphrase_prompt(rec, spec=parse_role_spec("claude:haiku"), layout=layout, ledger=led)
    assert out.case.prompt != rec.case.prompt or "Payroll" not in rec.case.prompt


def test_paraphrase_ok_whitespace_insensitive() -> None:
    assert not paraphrase_ok("a  b", "a b", keep=())
