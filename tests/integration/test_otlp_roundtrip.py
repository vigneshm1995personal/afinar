"""Export history to OTLP JSONL and import failed traces back as checks (§4.9)."""

from __future__ import annotations

from pathlib import Path

import pytest
from _support import FakeHarness, cli, live_check

from afinar.case_pack import load_case_pack
from afinar.otlp_import import IMPORT_TAG
from afinar.pack_validate import validate_skill_pack_cases

pytestmark = pytest.mark.integration


def test_traces_cli_export_import_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = FakeHarness(skill=None)
    _root, pack, _api = live_check(monkeypatch, tmp_path, harness)
    code, out = cli(["check", str(pack)])
    assert code == 1, out

    blob = tmp_path / "traces.jsonl"
    code, out = cli(["traces", "export", str(pack), "--out", str(blob)])
    assert code == 0, out
    assert blob.is_file()

    code, out = cli(["traces", "import", str(pack), str(blob)])
    assert code == 0, out

    validate_skill_pack_cases(pack)
    loaded = load_case_pack(pack)
    imported = [c for c in loaded.cases if IMPORT_TAG in (c.tags or [])]
    assert imported, out
    assert imported[0].pass_rubric
    assert imported[0].tags

    code, out = cli(["traces", "import", str(pack), str(blob), "--on-conflict", "skip"])
    assert code == 0, out


def test_traces_no_labels_import_via_error_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = FakeHarness(skill=None)
    _root, pack, _api = live_check(monkeypatch, tmp_path, harness)
    cli(["check", str(pack)])
    blob = tmp_path / "no-labels.jsonl"
    code, out = cli(["traces", "export", str(pack), "--no-labels", "--out", str(blob)])
    assert code == 0, out
    code, out = cli(["traces", "import", str(pack), str(blob)])
    assert code == 0, out
    validate_skill_pack_cases(pack)
    loaded = load_case_pack(pack)
    assert any(IMPORT_TAG in (c.tags or []) for c in loaded.cases)
