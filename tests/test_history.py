from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from afinar.history import append_deploy, append_eval, latest_eval, load_deploys, load_history


def test_append_eval_writes_top_level_cost(tmp_path: Path) -> None:
    pack = tmp_path / "skill"
    (pack / "evals" / "history").mkdir(parents=True)
    append_eval(pack, run_id="r1", passed=True, report={"usage": {"cost_usd": 0.42}})
    row = load_history(pack)[0]
    assert row["cost_usd"] == 0.42
    assert row["cost_unknown"] is False


def test_append_eval_unknown_cost_is_null_not_zero(tmp_path: Path) -> None:
    pack = tmp_path / "skill"
    (pack / "evals" / "history").mkdir(parents=True)
    hist = pack / "evals" / "history"
    append_eval(
        pack,
        run_id="r1",
        passed=True,
        report={"usage": {"tokens_total": 9, "cost_usd": None, "cost_unknown": True}},
    )
    raw = next(hist.glob("*.jsonl")).read_text(encoding="utf-8")
    assert '"cost_usd": null' in raw
    row = load_history(pack)[0]
    assert row["cost_unknown"] is True
    assert row["cost_usd"] is None
    assert row["cost_usd"] != 0


def test_append_eval_error_row_cost_unknown(tmp_path: Path) -> None:
    pack = tmp_path / "skill"
    (pack / "evals" / "history").mkdir(parents=True)
    append_eval(pack, run_id="r2", passed=None, error={"message": "x"})
    row = load_history(pack)[0]
    assert row["cost_usd"] is None
    assert row["cost_unknown"] is True


def test_append_eval_ignores_bool_cost(tmp_path: Path) -> None:
    pack = tmp_path / "skill"
    (pack / "evals" / "history").mkdir(parents=True)
    append_eval(pack, run_id="r1", passed=True, report={"usage": {"cost_usd": True}})
    row = load_history(pack)[0]
    assert row["cost_usd"] is None


def test_append_and_load(tmp_path: Path) -> None:
    pack = tmp_path / "skill"
    (pack / "evals" / "history").mkdir(parents=True)
    dest = append_eval(
        pack,
        run_id="abc123",
        passed=True,
        report={"suite": "demo", "passed": True},
        config={"harness": "demo"},
    )
    assert dest is not None
    rows = load_history(pack)
    assert len(rows) == 1
    assert rows[0]["run_id"] == "abc123"
    assert rows[0]["passed"] is True
    assert rows[0]["gate"] == "green"


def test_history_filename_uses_local_date(tmp_path: Path, monkeypatch) -> None:
    pack = tmp_path / "skill"
    (pack / "evals" / "history").mkdir(parents=True)
    local = datetime(2026, 10, 10, 21, 0, tzinfo=timezone(timedelta(hours=-4)))

    monkeypatch.setattr("afinar.history._local_now", lambda: local)
    dest = append_eval(pack, run_id="local-date", passed=True)
    assert dest is not None
    assert dest.name == "20261010.jsonl"
    rows = load_history(pack)
    assert rows[0]["ts"].startswith("2026-10-10T21:00:00")


def test_latest_eval_orders_by_ts_not_filename(tmp_path: Path) -> None:
    pack = tmp_path / "skill"
    hist = pack / "evals" / "history"
    hist.mkdir(parents=True)
    (hist / "20261011.jsonl").write_text(
        '{"ts":"2026-10-11T01:00:00+00:00","run_id":"old-utc","passed":true,"gate":"green"}\n',
        encoding="utf-8",
    )
    (hist / "20261010.jsonl").write_text(
        '{"ts":"2026-10-11T01:30:00+00:00","run_id":"new-local","passed":false,"gate":"red"}\n',
        encoding="utf-8",
    )
    rows = load_history(pack)
    assert [row["run_id"] for row in rows] == ["old-utc", "new-local"]
    row = latest_eval(pack)
    assert row is not None
    assert row["run_id"] == "new-local"
    assert row["passed"] is False


def test_skip_on_unwritable(tmp_path: Path, monkeypatch) -> None:
    pack = tmp_path / "ro"
    pack.mkdir()
    # Force OSError on mkdir by pointing at a file path as history parent
    (pack / "evals").write_text("not a dir", encoding="utf-8")
    dest = append_eval(pack, run_id="x", passed=False)
    assert dest is None
    assert load_history(pack) == []


def test_deploy_log_is_not_eval_history(tmp_path: Path) -> None:
    pack = tmp_path / "skill"
    append_eval(
        pack,
        run_id="r1",
        passed=True,
        report={"skill": "pdf", "task_count": 1},
        config={"harness": "demo"},
    )
    append_deploy(pack, target="cursor", status="installed", file_count=3)
    rows = load_history(pack)
    assert len(rows) == 1
    assert rows[0]["run_id"] == "r1"
    assert rows[0].get("kind") != "deploy"
    deploys = load_deploys(pack)
    assert len(deploys) == 1
    assert deploys[0]["target"] == "cursor"
    assert "dest_label" not in deploys[0]
    assert "dest_path" not in deploys[0]


def test_human_verdict_append_and_latest(tmp_path: Path, monkeypatch) -> None:
    from afinar.history import (
        append_eval,
        append_human_verdict,
        latest_eval,
        latest_human_verdicts,
        load_history,
        make_human_verdict,
    )

    pack = tmp_path / "skill"
    (pack / "evals" / "history").mkdir(parents=True)
    times = [
        datetime(2026, 12, 9, 10, 0, tzinfo=UTC),
        datetime(2026, 12, 9, 10, 1, tzinfo=UTC),
        datetime(2026, 12, 9, 10, 2, tzinfo=UTC),
    ]
    clock = {"i": 0}

    def _now() -> datetime:
        i = min(clock["i"], len(times) - 1)
        clock["i"] += 1
        return times[i]

    monkeypatch.setattr("afinar.history._local_now", _now)
    append_eval(pack, run_id="r1", passed=False)
    append_human_verdict(pack, "r1", make_human_verdict("fail", by="a"))
    append_human_verdict(pack, "r1", make_human_verdict("pass", by="b", arm="after"))
    latest = latest_human_verdicts(pack)
    assert latest[("r1", None)]["verdict"] == "pass"
    assert latest[("r1", None)]["by"] == "b"
    assert latest[("r1", None)]["arm"] == "after"
    rows = load_history(pack)
    assert len(rows) == 1
    assert rows[0]["passed"] is False
    assert rows[0]["gate"] == "red"
    assert "human_verdict" not in rows[0]
    assert latest_eval(pack)["run_id"] == "r1"
    hist = pack / "evals" / "history"
    assert sum(1 for _ in hist.glob("*.jsonl") for line in _.read_text().splitlines() if line) == 3


def test_human_verdict_per_case_and_clear(tmp_path: Path, monkeypatch) -> None:
    from afinar.history import append_human_verdict, latest_human_verdicts, make_human_verdict

    pack = tmp_path / "skill"
    (pack / "evals" / "history").mkdir(parents=True)
    t = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
    monkeypatch.setattr("afinar.history._local_now", lambda: t)
    append_human_verdict(pack, "r1", make_human_verdict("pass", case_id="c1"))
    append_human_verdict(pack, "r1", make_human_verdict("fail", case_id="c2"))
    latest = latest_human_verdicts(pack)
    assert ("r1", "c1") in latest
    assert ("r1", "c2") in latest
    append_human_verdict(pack, "r1", make_human_verdict(None, case_id="c1"))
    latest = latest_human_verdicts(pack)
    assert latest[("r1", "c1")]["verdict"] is None
    assert latest[("r1", "c2")]["verdict"] == "fail"


def test_append_eval_inline_human_verdict(tmp_path: Path, monkeypatch) -> None:
    import json

    from afinar.history import append_eval, latest_human_verdicts, load_history, make_human_verdict

    pack = tmp_path / "skill"
    (pack / "evals" / "history").mkdir(parents=True)
    t = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
    monkeypatch.setattr("afinar.history._local_now", lambda: t)
    append_eval(pack, run_id="r2", passed=True, human_verdict=make_human_verdict("fail"))
    row = load_history(pack)[0]
    assert row["passed"] is True
    assert row["human_verdict"]["verdict"] == "fail"
    assert latest_human_verdicts(pack)[("r2", None)]["verdict"] == "fail"
    append_eval(pack, run_id="r3", passed=True)
    hist = pack / "evals" / "history"
    lines = hist.glob("*.jsonl")
    raw_line = next(lines).read_text(encoding="utf-8").strip().splitlines()[-1]
    parsed = json.loads(raw_line)
    assert "human_verdict" not in parsed


def test_make_human_verdict_validation() -> None:
    import pytest

    from afinar.history import make_human_verdict

    with pytest.raises(ValueError):
        make_human_verdict("maybe")
    with pytest.raises(ValueError):
        make_human_verdict("pass", arm="during")
    with pytest.raises(ValueError):
        make_human_verdict("pass", note="x" * 501)
    assert len(make_human_verdict("pass", note="x" * 500)["note"] or "") == 500
    assert set(make_human_verdict("pass")) == {
        "verdict",
        "by",
        "at",
        "note",
        "case_id",
        "arm",
    }


def test_load_history_skips_human_verdict_rows(tmp_path: Path) -> None:
    from afinar.history import latest_eval, load_history

    pack = tmp_path / "skill"
    hist = pack / "evals" / "history"
    hist.mkdir(parents=True)
    (hist / "20261209.jsonl").write_text(
        '{"ts": "2026-12-09T10:00:00+00:00", "kind": "human_verdict", '
        '"run_id": "r9", "human_verdict": {"verdict": "pass"}}\n',
        encoding="utf-8",
    )
    assert load_history(pack) == []
    assert latest_eval(pack) is None
