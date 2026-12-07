"""Narrowed except handlers and parser-boundary behavior (PR B step 7)."""

from __future__ import annotations

import io
import logging
import sys
import types

import pytest
import yaml

from afinar.case_pack.models import CasePack, PackCase
from afinar.case_pack.pins import _skill_name
from afinar.case_pack.store import cases_path, load_case_pack, save_case_pack
from afinar.cli.base import _stdin_is_tty
from afinar.document_text import extract_document_text
from afinar.errors import IngestError, SuiteError
from afinar.metrics import CaseBudgets, _as_budgets, merge_budgets
from afinar.scorers import _pdf_pages, _pdf_text
from afinar.suite import load_suite


def test_as_budgets_invalid_values_fall_back_to_empty():
    assert _as_budgets({"tokens_total": -5}).is_empty()
    assert _as_budgets({"tokens_total": "abc", "max_steps": 3}).is_empty()


def test_merge_budgets_ignores_invalid_suite_layer():
    assert merge_budgets({"max_steps": 0}, {"tokens_total": 10}) == CaseBudgets(tokens_total=10)


def test_as_budgets_unexpected_error_propagates(monkeypatch):
    def boom(cls, data):
        raise RuntimeError("bug")

    monkeypatch.setattr(CaseBudgets, "model_validate", classmethod(boom))
    with pytest.raises(RuntimeError, match="bug"):
        _as_budgets({"tokens_total": 1})


def test_stdin_none_is_not_tty(monkeypatch):
    monkeypatch.setattr(sys, "stdin", None)
    assert _stdin_is_tty() is False


def test_closed_stdin_is_not_tty(monkeypatch):
    stream = io.StringIO()
    stream.close()
    monkeypatch.setattr(sys, "stdin", stream)
    assert _stdin_is_tty() is False


def test_stdin_oserror_is_not_tty(monkeypatch):
    class Broken:
        def isatty(self):
            raise OSError("broken")

    monkeypatch.setattr(sys, "stdin", Broken())
    assert _stdin_is_tty() is False


def test_stdin_tty_true(monkeypatch):
    class Tty:
        def isatty(self):
            return True

    monkeypatch.setattr(sys, "stdin", Tty())
    assert _stdin_is_tty() is True


def test_stdin_unexpected_error_propagates(monkeypatch):
    class Broken:
        def isatty(self):
            raise RuntimeError("boom")

    monkeypatch.setattr(sys, "stdin", Broken())
    with pytest.raises(RuntimeError, match="boom"):
        _stdin_is_tty()


@pytest.fixture
def skill_root(tmp_path):
    root = tmp_path / "demo"
    root.mkdir()
    (root / "SKILL.md").write_text("---\nname: demo\ndescription: d\n---\n", encoding="utf-8")
    return root


@pytest.mark.parametrize("exc", [IngestError("x"), OSError("x"), ValueError("x")])
def test_skill_name_tolerates_ingest_errors(skill_root, monkeypatch, exc):
    def fail(*args, **kwargs):
        raise exc

    monkeypatch.setattr("afinar.ingest.ingest_skill", fail)
    assert _skill_name(skill_root) == "demo"


def test_skill_name_propagates_unexpected(skill_root, monkeypatch):
    monkeypatch.setattr(
        "afinar.ingest.ingest_skill",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    with pytest.raises(RuntimeError, match="boom"):
        _skill_name(skill_root)


def test_skill_name_without_skill_md_uses_folder(tmp_path, monkeypatch):
    called = {"n": 0}

    def fail_ingest(*a, **k):
        called["n"] += 1
        raise RuntimeError("should not run")

    root = tmp_path / "demo"
    root.mkdir()
    monkeypatch.setattr("afinar.ingest.ingest_skill", fail_ingest)
    assert _skill_name(root) == "demo"
    assert called["n"] == 0


def test_load_case_pack_schema_error_is_friendly(tmp_path):
    root = tmp_path / "demo-skill"
    cases = root / "evals"
    cases.mkdir(parents=True)
    (cases / "cases.yaml").write_text(
        "schema: 1\nskill: demo-skill\ncases: 5\n",
        encoding="utf-8",
    )
    with pytest.raises(SuiteError) as caught:
        load_case_pack(root)
    exc = caught.value
    assert exc.exit_code == 2
    assert "pydantic" not in str(exc.message).lower()
    assert exc.__suppress_context__ is True


def test_load_case_pack_unexpected_error_propagates(tmp_path, monkeypatch):
    root = tmp_path / "demo-skill"
    cases = root / "evals"
    cases.mkdir(parents=True)
    (cases / "cases.yaml").write_text(
        "schema: 1\nskill: demo-skill\ncases: []\n",
        encoding="utf-8",
    )

    def boom(cls, data):
        raise RuntimeError("bug")

    monkeypatch.setattr(CasePack, "model_validate", classmethod(boom))
    with pytest.raises(RuntimeError, match="bug"):
        load_case_pack(root)


@pytest.mark.parametrize(
    "contents",
    [
        b"\xff\xfe\x00",
        b"cases: [\n",
        b"schema: 1\nskill: demo-skill\ncases: 5\n",
    ],
)
def test_save_case_pack_tolerates_unreadable_previous(tmp_path, contents):
    root = tmp_path / "demo-skill"
    dest = root / "evals" / "cases.yaml"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(contents)
    pack = CasePack(
        schema=1,
        skill="demo-skill",
        cases=[
            PackCase(
                id="should-trigger-1",
                status="pinned",
                prompt="Make a PDF",
                should_trigger=True,
            )
        ],
    )
    written = save_case_pack(root, pack)
    assert written == cases_path(root)
    loaded = yaml.safe_load(written.read_text(encoding="utf-8"))
    assert loaded["skill"] == "demo-skill"


def test_load_suite_schema_error_is_friendly(tmp_path):
    path = tmp_path / "suite.yaml"
    path.write_text('suite: demo\nskill: ../demo\ntasks: ["not-a-mapping"]\n', encoding="utf-8")
    with pytest.raises(SuiteError) as caught:
        load_suite(path)
    exc = caught.value
    assert "Eval suite" in str(exc.message) or "eval suite" in str(exc.message).lower()
    assert exc.__suppress_context__ is True


def test_load_suite_unexpected_error_propagates(tmp_path, monkeypatch):
    path = tmp_path / "suite.yaml"
    path.write_text("suite: demo\nskill: ../demo\ntasks: []\n", encoding="utf-8")
    from afinar.suite import SuiteSpec

    def boom(cls, data):
        raise RuntimeError("bug")

    monkeypatch.setattr(SuiteSpec, "model_validate", classmethod(boom))
    with pytest.raises(RuntimeError, match="bug"):
        load_suite(path)


@pytest.mark.parametrize(
    "exc",
    [KeyError("/Root"), ValueError("bad"), ModuleNotFoundError("pypdf"), RecursionError()],
)
def test_extract_document_text_parser_errors_return_none_and_log(
    tmp_path, monkeypatch, caplog, exc
):
    pdf = tmp_path / "out.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")

    def raiser(path):
        raise exc

    monkeypatch.setattr("afinar.document_text._pdf_text", raiser)
    with caplog.at_level(logging.DEBUG, logger="afinar.document_text"):
        assert extract_document_text(pdf) is None
    assert any(rec.exc_info for rec in caplog.records if rec.name == "afinar.document_text")


@pytest.mark.parametrize(
    "exc",
    [KeyError("/Root"), ValueError("bad"), ModuleNotFoundError("pypdf"), RecursionError()],
)
def test_scorers_pdf_helpers_parser_errors_return_none_and_log(tmp_path, monkeypatch, caplog, exc):
    pdf = tmp_path / "out.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")

    def raiser(*a, **k):
        raise exc

    monkeypatch.setattr(
        "afinar.scorers.import_extra",
        lambda *a, **k: types.SimpleNamespace(PdfReader=raiser),
    )
    with caplog.at_level(logging.DEBUG, logger="afinar.scorers"):
        assert _pdf_pages(pdf) is None
        assert _pdf_text(pdf) is None
    assert any(rec.exc_info for rec in caplog.records if rec.name == "afinar.scorers")


def test_parser_boundary_logs_are_debug_only(tmp_path, monkeypatch, caplog):
    pdf = tmp_path / "out.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")

    def raiser(path):
        raise ValueError("bad")

    monkeypatch.setattr("afinar.document_text._pdf_text", raiser)

    def bad_reader(*args, **kwargs):
        raise ValueError("bad")

    monkeypatch.setattr(
        "afinar.scorers.import_extra",
        lambda *a, **k: types.SimpleNamespace(PdfReader=bad_reader),
    )
    with caplog.at_level(logging.WARNING):
        extract_document_text(pdf)
        _pdf_pages(pdf)
        _pdf_text(pdf)
    noisy = {"afinar.document_text", "afinar.scorers"}
    assert not [r for r in caplog.records if r.name in noisy]


def test_parse_judge_block_validation_error_becomes_suite_error(monkeypatch):
    from pydantic import TypeAdapter, ValidationError

    from afinar.pack_schema import JudgeBlock, parse_judge_block

    with pytest.raises(ValidationError) as caught:
        TypeAdapter(int).validate_python("x")
    err = caught.value
    monkeypatch.setattr(JudgeBlock, "model_validate", lambda raw: (_ for _ in ()).throw(err))
    with pytest.raises(SuiteError):
        parse_judge_block({"x": 1})


def test_parse_judge_block_unexpected_error_propagates(monkeypatch):
    from afinar.pack_schema import JudgeBlock, parse_judge_block

    monkeypatch.setattr(
        JudgeBlock,
        "model_validate",
        lambda raw: (_ for _ in ()).throw(RuntimeError("bug")),
    )
    with pytest.raises(RuntimeError, match="bug"):
        parse_judge_block({"x": 1})


def test_suite_from_pack_unexpected_error_propagates(monkeypatch, tmp_path):
    from afinar.case_pack.models import CasePack, PackCase
    from afinar.case_pack.suites import suite_from_pack
    from afinar.suite import SuiteSpec

    pack = CasePack(
        schema=1,
        skill="demo",
        cases=[
            PackCase(
                id="c1",
                status="pinned",
                prompt="Run",
                should_trigger=True,
            )
        ],
    )

    def boom(_raw):
        raise RuntimeError()

    monkeypatch.setattr(SuiteSpec, "model_validate", boom)
    with pytest.raises(RuntimeError):
        suite_from_pack(pack, "demo")


def test_harness_result_or_skip_maps_timeout_to_harness_error(monkeypatch):
    import subprocess

    from afinar.engine.task import _harness_result_or_skip
    from afinar.errors import HarnessError
    from afinar.suite import TaskSpec

    class FakeHarness:
        def run(self, *args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="agent", timeout=5)

    task = TaskSpec(id="t", prompt="p", expect_skill=None, scorers=[])
    with pytest.raises(HarnessError) as caught:
        _harness_result_or_skip(task, FakeHarness(), None, [], 30, None)
    assert caught.value.exit_code == 2
    assert caught.value.__cause__ is None


def test_harness_result_or_skip_reraises_other_errors():
    from afinar.engine.task import _harness_result_or_skip
    from afinar.suite import TaskSpec

    class FakeHarness:
        def run(self, *args, **kwargs):
            raise ValueError("x")

    task = TaskSpec(id="t", prompt="p", expect_skill=None, scorers=[])
    with pytest.raises(ValueError):
        _harness_result_or_skip(task, FakeHarness(), None, [], 30, None)


def test_run_control_terminate_swallows_oserror():
    from afinar.live import RunControl

    class FakeProc:
        pid = None

        def terminate(self):
            raise ProcessLookupError()

        def poll(self):
            return None

    RunControl(run_id="r")._terminate(FakeProc())
