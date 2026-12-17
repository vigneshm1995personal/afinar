"""Unit tests for filing readiness evaluation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from afinar.errors import WORKSPACE_ESCAPE_MESSAGE, AfinarError
from afinar.filing_gate import RUN_BUCKET, evaluate_filing_readiness
from afinar.history import append_human_verdict, load_all_history

BRIEF_KEYS = {
    "ready",
    "reasons",
    "arms",
    "guard",
    "trap",
    "unassigned_runs",
    "human_verdicts_used",
}
TRAP_BRIEF_KEYS = {"cases", "before_passed", "after_passed", "already_passed_before"}


def _pack(tmp_path: Path, cases: list[dict]) -> Path:
    root = tmp_path / "demo"
    (root / "evals" / "history").mkdir(parents=True)
    (root / "SKILL.md").write_text("---\nname: demo\ndescription: Demo skill.\n---\n# Demo\n")
    (root / "evals" / "cases.yaml").write_text(
        yaml.safe_dump(
            {
                "schema": 1,
                "skill": "demo",
                "cases": [
                    {
                        "id": c["id"],
                        "status": "draft",
                        "prompt": "p",
                        **({"tags": c["tags"]} if "tags" in c else {}),
                    }
                    for c in cases
                ],
            }
        )
    )
    return root


def _task(
    case_id: str,
    *,
    passed: bool | None = True,
    status: str | None = None,
    outputs: bool = True,
    files: tuple = (),
    judge: dict | None = None,
    failures: tuple = (),
) -> dict:
    if status is None:
        if passed is True:
            st = "pass"
        elif passed is False:
            st = "fail"
        else:
            st = "not scored"
    else:
        st = status
    return {
        "id": case_id,
        "passed": passed,
        "status": st,
        "skipped": False,
        "failures": list(failures),
        "files": list(files),
        "outputs": (
            [{"path": "output/a.md", "present": True, "kind": "text", "size": 5, "body": "hello"}]
            if outputs
            else []
        ),
        "judge": judge or {"status": "ok"},
    }


def _run(
    run_id: str,
    tasks: list[dict] | None,
    *,
    ts: str,
    arm: str | None = None,
    error: dict | None = None,
    passed: bool | None = True,
    hv: dict | None = None,
) -> dict:
    row: dict = {
        "ts": ts,
        "kind": "run",
        "run_id": run_id,
        "passed": passed,
        "report": None if error else {"tasks": tasks},
        "error": error,
    }
    if arm:
        row["arm"] = arm
    if hv:
        row["human_verdict"] = hv
    return row


def _write(root: Path, rows: list[dict], name: str = "20261201.jsonl") -> None:
    with (root / "evals" / "history" / name).open("a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def _ready_rows() -> list[dict]:
    rows: list[dict] = []
    for i in range(1, 4):
        rows.append(
            _run(
                f"b{i}",
                [_task("g", passed=True), _task("t", passed=False)],
                ts=f"2026-12-01T10:00:0{i:02d}+00:00",
                arm="before",
            )
        )
    for i in range(1, 4):
        rows.append(
            _run(
                f"a{i}",
                [_task("g", passed=True), _task("t", passed=True)],
                ts=f"2026-12-01T11:00:0{i:02d}+00:00",
                arm="after",
            )
        )
    return rows


def test_filing_ready_ok_with_guard_and_3_per_arm(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    _write(root, _ready_rows())
    report = evaluate_filing_readiness(root)
    assert report.ready is True
    assert report.reasons == []
    assert report.guard.ok is True
    assert report.trap.before_passed == 0
    assert report.trap.after_passed == 3
    assert report.arms["after"]["t"].counted == 3


def test_filing_not_ready_without_guard(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g"}, {"id": "t", "tags": ["trap"]}])
    _write(root, _ready_rows())
    report = evaluate_filing_readiness(root)
    assert report.ready is False
    assert report.guard.cases == []
    assert report.guard.ok is False
    assert any("no guard case:" in r for r in report.reasons)


def test_filing_not_ready_two_counted_runs_in_after_arm(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    rows = _ready_rows()
    rows = [r for r in rows if not r["run_id"].startswith("a3")]
    _write(root, rows)
    report = evaluate_filing_readiness(root)
    assert report.ready is False
    assert any("guard g: 2 counted run(s) in the after arm, need 3" in r for r in report.reasons)
    assert any("trap t: 2 counted run(s) in the after arm, need 3" in r for r in report.reasons)


def test_filing_excludes_empty_escaped_error_runs(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    _write(root, _ready_rows())
    base = evaluate_filing_readiness(root)
    extra = [
        _run(
            "x-empty",
            [_task("t", passed=True, outputs=False, files=())],
            ts="2026-12-01T12:00:01+00:00",
            arm="after",
        ),
        _run(
            "x-esc",
            None,
            ts="2026-12-01T12:00:02+00:00",
            arm="after",
            passed=None,
            error={
                "message": WORKSPACE_ESCAPE_MESSAGE,
                "hint": "Afinar AI did not score this run. Paths outside the workspace:\n",
                "escaped_paths": ["/etc/x"],
                "escaped_path_count": 1,
            },
        ),
        _run(
            "x-timeout",
            None,
            ts="2026-12-01T12:00:03+00:00",
            arm="after",
            passed=None,
            error={"message": "The agent timed out. This check cannot run."},
        ),
        _run(
            "x-judge-err",
            [_task("t", passed=False, judge={"status": "error"})],
            ts="2026-12-01T12:00:04+00:00",
            arm="after",
        ),
        _run(
            "x-noscore",
            [_task("t", passed=None, status="not scored")],
            ts="2026-12-01T12:00:05+00:00",
            arm="after",
        ),
        _run(
            "x-gate-err",
            None,
            ts="2026-12-01T12:00:06+00:00",
            arm="after",
            passed=False,
            error={"message": "boom"},
        ),
        _run(
            "x-fail-esc",
            [_task("t", passed=True, failures=(WORKSPACE_ESCAPE_MESSAGE,))],
            ts="2026-12-01T12:00:07+00:00",
            arm="after",
        ),
    ]
    _write(root, extra)
    report = evaluate_filing_readiness(root)
    assert report.ready is True
    assert report.arms["after"]["g"].counted == base.arms["after"]["g"].counted
    assert report.arms["after"]["t"].counted == base.arms["after"]["t"].counted
    assert report.arms["after"]["t"].passed == base.arms["after"]["t"].passed
    assert report.arms["after"]["t"].excluded.empty == 1
    assert report.arms["after"]["__run__"].excluded.escaped == 1
    assert report.arms["after"]["__run__"].excluded.error == 2
    assert report.arms["after"]["t"].excluded.error == 2
    assert report.arms["after"]["t"].excluded.escaped == 1


def test_filing_human_verdict_overrides_judge(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    rows = _ready_rows()
    rows[5] = _run(
        "a3",
        [_task("g", passed=True), _task("t", passed=False)],
        ts="2026-12-01T11:00:03+00:00",
        arm="after",
    )
    _write(root, rows)
    append_human_verdict(
        root,
        "a3",
        {"verdict": "pass", "case_id": "t", "arm": "after", "at": "2026-12-02T00:00:00+00:00"},
    )
    report = evaluate_filing_readiness(root)
    assert report.arms["after"]["t"].passed == 3
    assert report.human_verdicts_used >= 1
    raw = (root / "evals" / "history").glob("*.jsonl")
    found = False
    for path in raw:
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("run_id") == "a3" and row.get("kind", "run") == "run":
                assert row["report"]["tasks"][1]["passed"] is False
                found = True
    assert found


def test_filing_latest_human_verdict_wins(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    _write(
        root,
        [
            _run(
                "solo",
                [_task("g", passed=True), _task("t", passed=False)],
                ts="2026-12-01T10:00:01+00:00",
                arm="after",
            )
        ],
    )
    hist = root / "evals" / "history" / "20261201.jsonl"
    hist.write_text(
        hist.read_text(encoding="utf-8")
        + json.dumps(
            {
                "ts": "2026-12-01T10:01:00+00:00",
                "kind": "human_verdict",
                "run_id": "solo",
                "human_verdict": {"verdict": "fail", "case_id": "t", "arm": "after"},
            }
        )
        + "\n"
        + json.dumps(
            {
                "ts": "2026-12-01T10:02:00+00:00",
                "kind": "human_verdict",
                "run_id": "solo",
                "human_verdict": {"verdict": "pass", "case_id": "t", "arm": "after"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    report = evaluate_filing_readiness(root, guard_cases=["g"], trap_cases=["t"], min_runs=1)
    assert report.arms["after"]["t"].passed == 1

    root2 = _pack(tmp_path / "b", [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    _write(
        root2,
        [
            _run(
                "solo2",
                [_task("g", passed=True), _task("t", passed=False)],
                ts="2026-12-01T10:00:01+00:00",
                arm="after",
            )
        ],
        name="20261202.jsonl",
    )
    hist2 = root2 / "evals" / "history" / "20261202.jsonl"
    hist2.write_text(
        hist2.read_text(encoding="utf-8")
        + json.dumps(
            {
                "ts": "2026-12-01T10:03:00+00:00",
                "kind": "human_verdict",
                "run_id": "solo2",
                "human_verdict": {"verdict": None, "case_id": "t", "arm": "after"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    report2 = evaluate_filing_readiness(root2, guard_cases=["g"], trap_cases=["t"], min_runs=1)
    assert report2.arms["after"]["t"].failed == 1


def test_filing_trap_already_passed_before_warns(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    rows: list[dict] = []
    rows.append(
        _run(
            "b1",
            [_task("g", passed=True), _task("t", passed=True)],
            ts="2026-12-01T10:00:01+00:00",
            arm="before",
        )
    )
    for i in range(2, 4):
        rows.append(
            _run(
                f"b{i}",
                [_task("g", passed=True), _task("t", passed=False)],
                ts=f"2026-12-01T10:00:0{i:02d}+00:00",
                arm="before",
            )
        )
    for i in range(1, 4):
        rows.append(
            _run(
                f"a{i}",
                [_task("g", passed=True), _task("t", passed=True)],
                ts=f"2026-12-01T11:00:0{i:02d}+00:00",
                arm="after",
            )
        )
    _write(root, rows)
    report = evaluate_filing_readiness(root)
    assert report.trap.already_passed_before == ["t"]
    assert any("already passed 1/3 in the before arm (weak evidence)" in w for w in report.warnings)
    assert report.ready is True


def test_filing_unassigned_runs_listed(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    rows = _ready_rows()
    rows.append(_run("u1", [_task("g", passed=True)], ts="2026-12-01T12:00:01+00:00"))
    rows.append(_run("u2", [_task("t", passed=True)], ts="2026-12-01T12:00:02+00:00"))
    _write(root, rows)
    report = evaluate_filing_readiness(root)
    assert len(report.unassigned_runs) == 2
    assert all(u.reason == "no arm" for u in report.unassigned_runs)
    assert report.arms["before"]["g"].counted == 3
    assert report.arms["after"]["g"].counted == 3
    assert report.arms["before"]["t"].counted == 3
    assert report.arms["after"]["t"].counted == 3
    for u in report.unassigned_runs:
        assert u.run_id in {"u1", "u2"}


def test_filing_old_rows_without_human_verdict_use_passed(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    row = {
        "ts": "2026-12-01T10:00:01+00:00",
        "run_id": "old1",
        "passed": True,
        "report": {"tasks": [_task("g", passed=True), _task("t", passed=False)]},
        "arm": "before",
    }
    _write(root, [row])
    for i in range(2, 4):
        _write(
            root,
            [
                _run(
                    f"b{i}",
                    [_task("g", passed=True), _task("t", passed=False)],
                    ts=f"2026-12-01T10:00:0{i:02d}+00:00",
                    arm="before",
                )
            ],
        )
    for i in range(1, 4):
        _write(
            root,
            [
                _run(
                    f"a{i}",
                    [_task("g", passed=True), _task("t", passed=True)],
                    ts=f"2026-12-01T11:00:0{i:02d}+00:00",
                    arm="after",
                )
            ],
        )
    report = evaluate_filing_readiness(root)
    assert report.arms["before"]["t"].failed == 3


def test_filing_arm_precedence(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    append_human_verdict(
        root,
        "r1",
        {"verdict": "pass", "case_id": "t", "arm": "after", "at": "2026-12-01T09:00:00+00:00"},
    )
    _write(
        root,
        [
            _run(
                "r1",
                [_task("g", passed=True), _task("t", passed=False)],
                ts="2026-12-01T10:00:01+00:00",
                arm="before",
            )
        ],
    )
    for i in range(2, 4):
        _write(
            root,
            [
                _run(
                    f"b{i}",
                    [_task("g", passed=True), _task("t", passed=False)],
                    ts=f"2026-12-01T10:00:0{i:02d}+00:00",
                    arm="before",
                )
            ],
        )
    for i in range(1, 4):
        _write(
            root,
            [
                _run(
                    f"a{i}",
                    [_task("g", passed=True), _task("t", passed=True)],
                    ts=f"2026-12-01T11:00:0{i:02d}+00:00",
                    arm="after",
                )
            ],
        )
    report = evaluate_filing_readiness(root, before_runs=["r1"], after_runs=[])
    assert report.arms["after"]["t"].passed >= 3


def test_filing_guard_regression_not_ready(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    rows: list[dict] = []
    for i in range(1, 4):
        rows.append(
            _run(
                f"b{i}",
                [_task("g", passed=True), _task("t", passed=False)],
                ts=f"2026-12-01T10:00:0{i:02d}+00:00",
                arm="before",
            )
        )
    rows.append(
        _run(
            "a1",
            [_task("g", passed=True), _task("t", passed=True)],
            ts="2026-12-01T11:00:01+00:00",
            arm="after",
        )
    )
    rows.append(
        _run(
            "a2",
            [_task("g", passed=True), _task("t", passed=True)],
            ts="2026-12-01T11:00:02+00:00",
            arm="after",
        )
    )
    rows.append(
        _run(
            "a3",
            [_task("g", passed=False), _task("t", passed=True)],
            ts="2026-12-01T11:00:03+00:00",
            arm="after",
        )
    )
    _write(root, rows)
    report = evaluate_filing_readiness(root)
    assert report.ready is False
    assert any("guard g: after pass rate 2/3 is lower than before 3/3" in r for r in report.reasons)


def test_filing_trap_rate_must_strictly_increase(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    rows: list[dict] = []
    for i in range(1, 4):
        rows.append(
            _run(
                f"b{i}",
                [_task("g", passed=True), _task("t", passed=i <= 2)],
                ts=f"2026-12-01T10:00:0{i:02d}+00:00",
                arm="before",
            )
        )
    for i in range(1, 4):
        rows.append(
            _run(
                f"a{i}",
                [_task("g", passed=True), _task("t", passed=i <= 2)],
                ts=f"2026-12-01T11:00:0{i:02d}+00:00",
                arm="after",
            )
        )
    _write(root, rows)
    report = evaluate_filing_readiness(root)
    assert report.ready is False
    assert any("trap: after pass rate" in r and "not higher" in r for r in report.reasons)


def test_filing_cli_guard_and_trap_flags_without_tags(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g"}, {"id": "t"}])
    _write(root, _ready_rows())
    report = evaluate_filing_readiness(root, guard_cases=["g"], trap_cases=["t"])
    assert report.ready is True
    assert report.guard.cases == ["g"]
    assert report.trap.cases == ["t"]


def test_filing_loads_beyond_50_rows(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    rows: list[dict] = []
    for i in range(1, 4):
        rows.append(
            _run(
                f"b{i}",
                [_task("g", passed=True), _task("t", passed=False)],
                ts=f"2026-12-01T08:00:0{i:02d}+00:00",
                arm="before",
            )
        )
    for i in range(4, 16):
        rows.append(
            _run(
                f"fill-{i}",
                [_task("g", passed=True), _task("t", passed=True)],
                ts=f"2026-12-01T09:00:{i:02d}+00:00",
                arm="after",
            )
        )
    for i in range(1, 4):
        rows.append(
            _run(
                f"a{i}",
                [_task("g", passed=True), _task("t", passed=True)],
                ts=f"2026-12-01T11:00:0{i:02d}+00:00",
                arm="after",
            )
        )
    while len(rows) < 60:
        n = len(rows) + 1
        rows.append(
            _run(
                f"pad-{n}",
                [_task("g", passed=True), _task("t", passed=True)],
                ts=f"2026-12-01T12:00:{n % 60:02d}+00:00",
                arm="after",
            )
        )
    assert len(rows) == 60
    _write(root, rows)
    report = evaluate_filing_readiness(root)
    assert report.ready is True
    assert report.arms["before"]["g"].counted == 3


def test_load_all_history_returns_everything(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g"}])
    rows = [
        _run(f"r{i}", [_task("g")], ts=f"2026-12-01T10:00:{i:02d}+00:00", arm="before")
        for i in range(60)
    ]
    _write(root, rows)
    assert len(load_all_history(root)) == 60


def test_filing_report_json_shape(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    _write(root, _ready_rows())
    d = evaluate_filing_readiness(root, ref="acme/demo#42").to_dict()
    assert set(d) == BRIEF_KEYS | {"warnings", "min_runs", "ref"}
    assert set(d["trap"]) >= TRAP_BRIEF_KEYS
    assert set(d["trap"]) >= {"before_counted", "after_counted"}


def test_filing_ignores_tryout_rows(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    rows = _ready_rows()
    for i in range(1, 4):
        row = _run(
            f"p{i}",
            [_task("g", passed=False)],
            ts=f"2026-12-02T10:00:0{i:02d}+00:00",
            arm="after",
        )
        row["tryout"] = True
        rows.append(row)
    _write(root, rows)
    report = evaluate_filing_readiness(root)
    assert report.ready is True
    assert report.arms["after"]["g"].counted == 3
    assert any("Ignored 3 preview/tryout run(s)" in w for w in report.warnings)


def test_filing_ignores_tryout_flag_in_report(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    rows = _ready_rows()
    for i in range(1, 4):
        row = _run(
            f"ui{i}",
            [_task("g", passed=False)],
            ts=f"2026-12-03T10:00:0{i:02d}+00:00",
            arm="after",
        )
        assert isinstance(row["report"], dict)
        row["report"]["tryout"] = True
        rows.append(row)
    _write(root, rows)
    report = evaluate_filing_readiness(root)
    assert report.ready is True
    assert report.arms["after"]["g"].counted == 3
    assert any("Ignored 3 preview/tryout run(s)" in w for w in report.warnings)


def _deep_pack(ws: Path) -> Path:
    pack = ws / "round" / "packs" / "deep"
    pack.mkdir(parents=True)
    (pack / "evals" / "history").mkdir(parents=True)
    (pack / "SKILL.md").write_text(
        "---\nname: deep\ndescription: Writes greeting files.\n---\n# deep\n",
        encoding="utf-8",
    )
    (pack / "evals" / "cases.yaml").write_text(
        yaml.dump(
            {
                "schema": 1,
                "skill": "deep",
                "cases": [
                    {"id": "greet-one", "status": "pinned", "prompt": "p", "tags": ["trap"]},
                    {"id": "guard-one", "status": "pinned", "prompt": "p", "tags": ["guard"]},
                ],
            }
        ),
        encoding="utf-8",
    )
    return pack


def test_filing_accepts_passed_false_and_void_before_runs(tmp_path: Path) -> None:
    root = _pack(
        tmp_path,
        [{"id": "greet-one", "tags": ["trap"]}, {"id": "guard-one", "tags": ["guard"]}],
    )
    b_fail = _run(
        "beforefail01",
        [_task("greet-one", passed=False), _task("guard-one", passed=True)],
        ts="2026-12-15T10:00:00+00:00",
        passed=False,
    )
    b_void = _run(
        "beforevoid02",
        None,
        ts="2026-12-15T10:01:00+00:00",
        error={
            "message": WORKSPACE_ESCAPE_MESSAGE,
            "escaped_paths": ["~/.claude/skills/x/SKILL.md"],
        },
        passed=None,
    )
    _write(root, [b_fail, b_void])
    report = evaluate_filing_readiness(
        root, before_runs=["beforefail01", "beforevoid02"], min_runs=1
    )
    assert report.arms["before"]["greet-one"].counted == 1
    assert report.arms["before"][RUN_BUCKET].excluded.escaped == 1


def test_filing_unreadable_pack_history_is_actionable(tmp_path: Path, monkeypatch) -> None:
    from afinar.allow_root import set_cli_allow_root

    set_cli_allow_root(None)
    monkeypatch.delenv("SKILL" + "GATE_ROOT", raising=False)
    monkeypatch.delenv("AFINAR_ROOT", raising=False)
    ws = tmp_path / "ws"
    (ws / "skills").mkdir(parents=True)
    monkeypatch.chdir(ws)
    deep = _deep_pack(ws)
    b_fail = _run(
        "beforefail01",
        [_task("greet-one", passed=False), _task("guard-one", passed=True)],
        ts="2026-12-15T10:00:00+00:00",
        passed=False,
    )
    b_void = _run(
        "beforevoid02",
        None,
        ts="2026-12-15T10:01:00+00:00",
        error={
            "message": WORKSPACE_ESCAPE_MESSAGE,
            "escaped_paths": ["~/.claude/skills/x/SKILL.md"],
        },
        passed=None,
    )
    _write(deep, [b_fail, b_void], name="20261215.jsonl")
    with pytest.raises(AfinarError) as caught:
        evaluate_filing_readiness(deep, before_runs=["beforefail01"])
    assert caught.value.exit_code == 2
    assert "outside the workspace" in caught.value.message
    assert "Unknown --before-run" not in caught.value.message


def test_filing_deep_pack_with_allow_root_reads_history(tmp_path: Path, monkeypatch) -> None:
    from afinar.allow_root import set_cli_allow_root

    set_cli_allow_root(None)
    monkeypatch.delenv("SKILL" + "GATE_ROOT", raising=False)
    monkeypatch.delenv("AFINAR_ROOT", raising=False)
    ws = tmp_path / "ws"
    (ws / "skills").mkdir(parents=True)
    monkeypatch.chdir(ws)
    deep = _deep_pack(ws)
    b_fail = _run(
        "beforefail01",
        [_task("greet-one", passed=False), _task("guard-one", passed=True)],
        ts="2026-12-15T10:00:00+00:00",
        passed=False,
    )
    b_void = _run(
        "beforevoid02",
        None,
        ts="2026-12-15T10:01:00+00:00",
        error={
            "message": WORKSPACE_ESCAPE_MESSAGE,
            "escaped_paths": ["~/.claude/skills/x/SKILL.md"],
        },
        passed=None,
    )
    _write(deep, [b_fail, b_void], name="20261215.jsonl")
    set_cli_allow_root(ws / "round")
    report = evaluate_filing_readiness(
        deep, before_runs=["beforefail01", "beforevoid02"], min_runs=1
    )
    assert report is not None


def test_filing_before_run_rejects_tryout_run_id(tmp_path: Path) -> None:
    root = _pack(tmp_path, [{"id": "g", "tags": ["guard"]}, {"id": "t", "tags": ["trap"]}])
    rows = _ready_rows()
    tryout_row = _run(
        "p1",
        [_task("g", passed=True)],
        ts="2026-12-04T10:00:01+00:00",
        arm="before",
    )
    tryout_row["tryout"] = True
    rows.append(tryout_row)
    _write(root, rows)
    with pytest.raises(AfinarError) as caught:
        evaluate_filing_readiness(root, before_runs=["p1"])
    assert caught.value.exit_code == 2
