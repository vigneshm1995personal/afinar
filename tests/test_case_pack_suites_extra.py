from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from skillgate_ai.case_pack import load_case_pack, suite_from_pack
from skillgate_ai.case_pack.suites import (
    checks_from_pack,
    suite_fingerprint,
    trust_suite_for_skill,
)
from skillgate_ai.errors import SuiteError

ROOT = Path(__file__).resolve().parents[1]


def test_trust_suite_for_pdf_skill() -> None:
    trust = trust_suite_for_skill(ROOT / "skills" / "pdf")
    assert trust is not None
    assert trust.fingerprint
    assert trust.case_ids


def test_checks_from_pack_lists_pinned_rows(tmp_path: Path) -> None:
    dest = tmp_path / "pdf"
    shutil.copytree(ROOT / "skills" / "pdf", dest)
    pack = load_case_pack(dest)
    assert pack is not None
    rows = checks_from_pack(pack)
    assert rows
    assert all(row.get("bank_status") == "pinned" for row in rows)


def test_suite_fingerprint_is_stable_for_pack() -> None:
    pack = load_case_pack(ROOT / "skills" / "pdf")
    assert pack is not None
    spec = suite_from_pack(pack, str(ROOT / "skills" / "pdf"))
    first = suite_fingerprint(spec)
    second = suite_fingerprint(spec)
    assert first == second
    assert len(first) == 16


def test_suite_from_pack_all_draft_exits_2_with_count():
    from skillgate_ai.case_pack.models import CasePack, PackCase

    pack = CasePack(
        schema=1,
        skill="demo",
        cases=[
            PackCase(id="a", status="draft", prompt="one"),
            PackCase(id="b", status="draft", prompt="two"),
            PackCase(id="c", status="draft", prompt="three"),
        ],
    )
    with pytest.raises(SuiteError) as caught:
        suite_from_pack(pack, "skills/demo")
    err = caught.value
    assert err.exit_code == 2
    assert "3 of 3" in err.message
    assert "status: draft" in err.message
    assert "status: pinned" in (err.hint or "")


def test_suite_from_pack_mixed_draft_counts_only_drafts():
    from skillgate_ai.case_pack.models import CasePack, PackCase

    pack = CasePack(
        schema=1,
        skill="demo",
        cases=[
            PackCase(id="a", status="draft", prompt="one"),
            PackCase(id="b", status="draft", prompt="two"),
        ],
    )
    with pytest.raises(SuiteError) as caught:
        suite_from_pack(pack, "skills/demo")
    assert "2 of 2" in caught.value.message


def test_suite_from_pack_empty_cases_exits_2():
    from skillgate_ai.case_pack.models import CasePack

    pack = CasePack(schema=1, skill="demo", cases=[])
    with pytest.raises(SuiteError) as caught:
        suite_from_pack(pack, "skills/demo")
    assert caught.value.exit_code == 2
    assert "no checks yet" in caught.value.message.lower()
