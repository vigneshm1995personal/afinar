from __future__ import annotations

import json
from pathlib import Path

import pytest

import afinar
from afinar.gate import CheckResult
from afinar.no_skill_baseline import run_default_baseline
from afinar.no_skill_cache import (
    NoSkillCacheEntry,
    NoSkillKeyParts,
    build_key_parts,
    cache_key,
    read_entry,
    write_entry,
)
from tests.no_skill_test_helpers import (
    cache_path,
    check_result,
    default_config,
    default_control_result,
    key_for_report,
    make_pack,
    suite_report,
    task,
)


def _fresh_baseline(
    monkeypatch: pytest.MonkeyPatch,
    pack: Path,
    skill: CheckResult | None = None,
    *,
    refresh: bool = False,
) -> tuple[dict[str, int], object]:
    skill_res = skill or check_result()
    control = default_control_result()
    calls = {"n": 0}

    def control_fn(_pack, **_kw):
        calls["n"] += 1
        return control

    monkeypatch.setattr("afinar.no_skill_baseline.run_check", control_fn)
    block = run_default_baseline(
        pack,
        skill_res,
        skill_wall_sec=0.5,
        harness="fake",
        sandbox="local",
        model=None,
        timeout=30,
        temperature=0.0,
        reasoning_effort=None,
        no_judge=False,
        refresh=refresh,
    )
    return calls, block


def test_cache_hit_reuses_control_without_provider_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack = make_pack(tmp_path)
    calls, block1 = _fresh_baseline(monkeypatch, pack)
    assert calls["n"] == 1
    calls2, block2 = _fresh_baseline(monkeypatch, pack)
    assert calls2["n"] == 0
    assert block2["cache"]["cached"] is True
    assert block2["extra_cost_usd_this_run"] == 0.0
    assert "cost $0 this run" in (block2["cache"].get("note") or "")


def test_cached_control_keeps_original_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack = make_pack(tmp_path)
    usage = {
        "tokens_in": 42,
        "tokens_out": 7,
        "tokens_total": 49,
        "cost_usd": 0.0099,
    }
    skill = check_result()
    control = default_control_result(usage=usage)

    def control_fn(_pack, **_kw):
        return control

    monkeypatch.setattr("afinar.no_skill_baseline.run_check", control_fn)
    run_default_baseline(
        pack,
        skill,
        skill_wall_sec=2.5,
        harness="fake",
        sandbox="local",
        model=None,
        timeout=30,
        temperature=0.0,
        reasoning_effort=None,
        no_judge=False,
        refresh=False,
    )
    calls = {"n": 0}

    def control_fn2(_pack, **_kw):
        calls["n"] += 1
        return default_control_result(usage={"tokens_in": 0, "tokens_out": 0, "cost_usd": 0})

    monkeypatch.setattr("afinar.no_skill_baseline.run_check", control_fn2)
    block = run_default_baseline(
        pack,
        skill,
        skill_wall_sec=0.1,
        harness="fake",
        sandbox="local",
        model=None,
        timeout=30,
        temperature=0.0,
        reasoning_effort=None,
        no_judge=False,
        refresh=False,
    )
    assert calls["n"] == 0
    metrics = block["no_skill"]["metrics"]
    assert metrics["tokens_in"] == 84
    assert metrics["cost_usd"] == pytest.approx(0.0198)


def test_cache_invalidated_when_model_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result(config=default_config(model="model-a"))
    calls, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    skill2 = check_result(config=default_config(model="model-b"))
    calls2, _ = _fresh_baseline(monkeypatch, pack, skill2)
    assert calls2["n"] == 1


@pytest.mark.parametrize(
    "mutator",
    [
        lambda cfg: cfg.update({"harness": "other-harness"}),
        lambda cfg: cfg.update({"temperature": 0.7}),
        lambda cfg: cfg.update({"reasoning_effort": "high"}),
        lambda cfg: cfg.update({"timeout_effective": 99}),
    ],
    ids=["harness", "temperature", "reasoning_effort", "timeout"],
)
def test_cache_invalidated_when_harness_or_params_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutator,
) -> None:
    pack = make_pack(tmp_path)
    base_cfg = default_config()
    skill = check_result(config=dict(base_cfg))
    calls, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    cfg2 = default_config()
    mutator(cfg2)
    skill2 = check_result(config=cfg2)
    calls2, _ = _fresh_baseline(monkeypatch, pack, skill2)
    assert calls2["n"] == 1


def test_cache_invalidated_when_harness_or_params_change_sandbox(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result()
    calls = {"n": 0}

    def control_fn(_pack, **_kw):
        calls["n"] += 1
        return default_control_result()

    monkeypatch.setattr("afinar.no_skill_baseline.run_check", control_fn)
    run_default_baseline(
        pack,
        skill,
        skill_wall_sec=0.5,
        harness="fake",
        sandbox="local",
        model=None,
        timeout=30,
        temperature=0.0,
        reasoning_effort=None,
        no_judge=False,
        refresh=False,
    )
    assert calls["n"] == 1
    run_default_baseline(
        pack,
        skill,
        skill_wall_sec=0.5,
        harness="fake",
        sandbox="docker",
        model=None,
        timeout=30,
        temperature=0.0,
        reasoning_effort=None,
        no_judge=False,
        refresh=False,
    )
    assert calls["n"] == 2


@pytest.mark.parametrize(
    "judge_patch",
    [
        {"provider": "openai", "backend": "api", "model": "j1"},
        {"provider": "openai", "backend": "api", "model": "j2"},
        {"provider": "anthropic", "backend": "api", "model": "j1"},
        {"provider": "skip", "backend": "", "model": ""},
    ],
)
def test_cache_invalidated_when_judge_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    judge_patch: dict[str, str],
) -> None:
    pack = make_pack(tmp_path)
    cfg = default_config()
    cfg["judge"] = {"provider": "openai", "backend": "api", "model": "j1"}
    skill = check_result(config=cfg)
    calls, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    cfg2 = default_config()
    cfg2["judge"] = judge_patch
    skill2 = check_result(config=cfg2, run_id="s2")
    calls2, _ = _fresh_baseline(monkeypatch, pack, skill2)
    if judge_patch == {"provider": "openai", "backend": "api", "model": "j1"}:
        assert calls2["n"] == 0
    else:
        assert calls2["n"] == 1


def test_cache_invalidated_when_afinar_version_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result()
    calls, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    monkeypatch.setattr(afinar, "__version__", "99.99.99")
    calls2, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls2["n"] == 1


def test_cache_invalidated_when_case_prompt_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result()
    calls, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    text = (pack / "evals" / "cases.yaml").read_text(encoding="utf-8")
    (pack / "evals" / "cases.yaml").write_text(
        text.replace("do one", "do one changed"),
        encoding="utf-8",
    )
    calls2, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls2["n"] == 1


def test_cache_invalidated_when_criterion_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(
        tmp_path,
        cases_yaml=(
            "schema: 1\nskill: test-pack\ncases:\n"
            "  - id: c1\n    status: pinned\n    prompt: do one\n"
            "    judge:\n"
            "      extra_questions:\n"
            "        - id: extra1\n          type: predicate\n          ask: first\n"
            "  - id: c2\n    status: pinned\n    prompt: do two\n"
        ),
    )
    skill = check_result()
    calls, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    text = (pack / "evals" / "cases.yaml").read_text(encoding="utf-8")
    (pack / "evals" / "cases.yaml").write_text(
        text.replace("ask: first", "ask: second"),
        encoding="utf-8",
    )
    calls2, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls2["n"] == 1


def test_cache_invalidated_when_fixture_bytes_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    fx = pack / "evals" / "fixtures" / "x.txt"
    fx.write_text("hello", encoding="utf-8")
    skill = check_result()
    calls, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    fx.write_text("hello!", encoding="utf-8")
    calls2, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls2["n"] == 1


@pytest.mark.parametrize(
    "action",
    ["add_fixture", "remove_fixture", "golden_edit"],
)
def test_cache_invalidated_when_fixture_added_or_removed_or_golden_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    pack = make_pack(tmp_path)
    fx = pack / "evals" / "fixtures" / "x.txt"
    fx.write_text("a", encoding="utf-8")
    skill = check_result()
    calls, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    if action == "add_fixture":
        (pack / "evals" / "fixtures" / "y.txt").write_text("b", encoding="utf-8")
    elif action == "remove_fixture":
        fx.unlink()
    else:
        gd = pack / "evals" / "goldens" / "g.txt"
        gd.write_text("golden", encoding="utf-8")
    calls2, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls2["n"] == 1


def test_skill_md_change_does_not_invalidate_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result()
    calls, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    (pack / "SKILL.md").write_text("---\nname: edited\n---\n# New\n", encoding="utf-8")
    calls2, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls2["n"] == 0


def test_unknown_model_is_uncacheable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    cfg = default_config()
    del cfg["model"]
    skill = check_result(config=cfg)
    calls, block = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    assert block["cache"]["key"] is None
    assert block["cache"]["uncacheable_reason"] == "model_unknown"
    assert not cache_path(pack).exists()
    calls2, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls2["n"] == 1


def test_cache_evicts_oldest_beyond_max_entries(tmp_path: Path) -> None:
    pack = make_pack(tmp_path)
    report = suite_report(tasks=[task("c1"), task("c2")], config=default_config())
    parts, _ = build_key_parts(pack, report, sandbox="local")
    assert parts is not None
    oldest_key = None
    for i in range(9):
        p = dict(parts)
        p["model"] = f"m{i}"
        typed = NoSkillKeyParts(**p)  # type: ignore[arg-type]
        key = cache_key(typed)
        if i == 0:
            oldest_key = key
        entry: NoSkillCacheEntry = {
            "cache_key": key,
            "key_parts": typed,
            "created_at": f"2026-01-0{i + 1}T00:00:00+00:00",
            "source_run_id": f"r{i}",
            "control_model": f"m{i}",
            "passed": {"c1": True},
            "metrics": {"wall_sec": 1.0},
        }
        write_entry(pack, entry)
    doc = json.loads(cache_path(pack).read_text(encoding="utf-8"))
    assert len(doc["entries"]) == 8
    assert oldest_key not in doc["entries"]


def test_corrupt_cache_file_ignored_and_control_reruns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    cache_path(pack).parent.mkdir(parents=True, exist_ok=True)
    cache_path(pack).write_text("{not json", encoding="utf-8")
    skill = check_result()
    calls, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    doc = json.loads(cache_path(pack).read_text(encoding="utf-8"))
    assert doc["schema"] == 1


@pytest.mark.parametrize(
    "bad_doc",
    [
        {"schema": 2, "entries": {}},
        {"schema": 1, "entries": []},
        "bad_key_parts",
        "bad_passed",
    ],
)
def test_wrong_shape_cache_entry_ignored(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_doc: object,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result()
    report = skill.report
    assert report is not None
    key = key_for_report(pack, report)
    assert key is not None
    if bad_doc == "bad_key_parts":
        parts, _ = build_key_parts(pack, report, sandbox="local")
        assert parts is not None
        bad_parts = dict(parts)
        bad_parts["model"] = "other"
        entry = {
            "cache_key": key,
            "key_parts": bad_parts,
            "created_at": "2026-01-01T00:00:00+00:00",
            "source_run_id": "r",
            "control_model": "m",
            "passed": {"c1": True},
            "metrics": {},
        }
        payload = {"schema": 1, "entries": {key: entry}}
    elif bad_doc == "bad_passed":
        parts, _ = build_key_parts(pack, report, sandbox="local")
        entry = {
            "cache_key": key,
            "key_parts": parts,
            "created_at": "2026-01-01T00:00:00+00:00",
            "source_run_id": "r",
            "control_model": "m",
            "passed": {"c1": "yes"},
            "metrics": {},
        }
        payload = {"schema": 1, "entries": {key: entry}}
    else:
        payload = bad_doc
    cache_path(pack).parent.mkdir(parents=True, exist_ok=True)
    cache_path(pack).write_text(json.dumps(payload), encoding="utf-8")
    assert read_entry(pack, key) is None
    calls, _ = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1


def test_unreadable_cache_file_ignored(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result()

    def boom(_pack, _rel):
        raise OSError("nope")

    monkeypatch.setattr("afinar.no_skill_cache.read_pack_text", boom)
    calls, block = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    assert block["status"] == "ok"


def test_readonly_pack_write_failure_does_not_fail_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = make_pack(tmp_path)
    skill = check_result()

    def boom(*_a, **_k):
        raise OSError("readonly")

    monkeypatch.setattr("afinar.no_skill_cache.write_pack_text", boom)
    calls, block = _fresh_baseline(monkeypatch, pack, skill)
    assert calls["n"] == 1
    assert block["status"] == "ok"
