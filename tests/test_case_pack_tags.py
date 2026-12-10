from __future__ import annotations

from pathlib import Path

import yaml

from afinar.case_pack import (
    PackCase,
    _dump_pack,
    load_case_pack,
    pack_fingerprint,
)
from afinar.case_pack.models import CasePack


def test_pack_case_tags_default_and_normalize() -> None:
    assert PackCase(id="a", prompt="p").tags == []
    case = PackCase(id="a", prompt="p", tags=[" Trap", "trap", ""])
    assert case.tags == ["trap"]


def test_dump_pack_omits_empty_tags() -> None:
    pack_no_tags = CasePack(schema=1, skill="demo", cases=[PackCase(id="a", prompt="p")])
    text_no = _dump_pack(pack_no_tags)
    assert "tags" not in text_no

    pack_with = CasePack(
        schema=1,
        skill="demo",
        cases=[PackCase(id="a", prompt="p", tags=["trap"])],
    )
    text_with = _dump_pack(pack_with)
    assert "tags:" in text_with


def test_tagged_pack_dump_load_dump_roundtrip() -> None:
    pack = CasePack(
        schema=1,
        skill="demo",
        cases=[PackCase(id="a", prompt="p", tags=["trap", "missing-input"])],
    )
    first = _dump_pack(pack)
    loaded = CasePack.model_validate(yaml.safe_load(first))
    second = _dump_pack(loaded)
    assert second == first
    assert loaded.cases[0].tags == ["trap", "missing-input"]


def test_existing_pack_roundtrip_unchanged() -> None:
    root = Path(__file__).resolve().parents[1] / "skills" / "pdf"
    pack = load_case_pack(root)
    dumped = _dump_pack(pack)
    assert "tags" not in dumped
    fp_before = pack_fingerprint(pack)
    if pack.cases:
        updated = pack.cases[0].model_copy(update={"tags": ["x"]})
        pack2 = pack.model_copy(update={"cases": [updated, *pack.cases[1:]]})
        assert pack_fingerprint(pack2) == fp_before
