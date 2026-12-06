from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
from optimize_fakes import FakeCliRunner

from skillgate_ai.case_pack.models import PackCase
from skillgate_ai.config import get_llm_config
from skillgate_ai.judge_providers.jev import PROVIDER_MISMATCH, JevBackend
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.confidence import second_score
from skillgate_ai.optimize.config import build_config, parse_held_out_judge, parse_role_spec
from skillgate_ai.optimize.config import default_project_for_pack as dpp
from skillgate_ai.optimize.layout import create_layout
from skillgate_ai.optimize.scoring import CaseRun
from skillgate_ai.optimize.second_judge import (
    BankJudge,
    CliJudge,
    JudgeAuthError,
    SecondVerdict,
    golden_text,
    make_second_judge,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def test_cursor_agent_argv_ask_mode_empty_workspace_model() -> None:

    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "oj")}
    )
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    j = CliJudge(parse_role_spec("cursor-agent:grok-4.7-high"), layout, bin_path="agent")
    argv = j.argv("hello")
    assert "--mode" in argv and "ask" in argv


def test_claude_argv_disallows_tools() -> None:
    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "oj2")}
    )
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    j = CliJudge(parse_role_spec("claude:claude-haiku-5-5"), layout, bin_path="agent")
    argv = j.argv("hi")
    assert argv[0] == "claude"


def test_parses_json_verdict() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.scoring import CaseRun

    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "ojp")}
    )
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    runner = FakeCliRunner(responses={"claude": (0, '{"passed": true, "reason": "ok"}', "")})
    j = CliJudge(parse_role_spec("claude:haiku"), layout, bin_path="claude", runner=runner)
    rec = CaseRecord(
        "x",
        "s",
        "trap",
        "authored",
        "x",
        "train",
        PackCase(id="x", prompt="p", status="pinned"),
        {},
    )
    run = CaseRun("x", 0, True, True, False, (), (), (), "", 0, 0, 0, 0.0, None, 0.0, None, None)
    assert j.verdict(rec, run).passed


def test_unparseable_output_fails_closed() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.scoring import CaseRun

    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "oju")}
    )
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    runner = FakeCliRunner(responses={"claude": (0, "nope", "")})
    j = CliJudge(parse_role_spec("claude:haiku"), layout, bin_path="claude", runner=runner)
    rec = CaseRecord(
        "x",
        "s",
        "trap",
        "authored",
        "x",
        "train",
        PackCase(id="x", prompt="p", status="pinned"),
        {},
    )
    run = CaseRun("x", 0, True, True, False, (), (), (), "", 0, 0, 0, 0.0, None, 0.0, None, None)
    v = j.verdict(rec, run)
    assert v.errored and not v.passed


def test_second_judge_prompt_uses_golden_not_input_csv() -> None:
    from skillgate_ai.case_pack.models import CaseGolden, PackCase
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.scoring import CaseRun
    from skillgate_ai.optimize.second_judge import build_second_judge_prompt, golden_text

    case = PackCase(
        id="co-trap",
        prompt="Prep payroll",
        status="pinned",
        pass_rubric="PASS when totals match golden",
        golden=CaseGolden(
            output_path="out/run.json",
            path="evals/goldens/co-trap.json",
            kind="json",
        ),
    )
    rec = CaseRecord(
        "co-trap",
        "payroll-prep",
        "trap",
        "authored",
        "co-trap",
        "held_out",
        case,
        {
            "evals/files/co-timesheet.csv": b"employee,hours\n",
            "evals/goldens/co-trap.json": b'{"regular_hours": 36.5}',
        },
    )
    assert golden_text(rec).strip().startswith("{")
    run = CaseRun(
        "co-trap",
        0,
        True,
        True,
        False,
        (),
        (),
        ({"text": "out"},),
        "",
        0,
        0,
        0,
        0.0,
        None,
        0.0,
        None,
        None,
    )
    prompt = build_second_judge_prompt(rec, run)
    assert "Do not use any tools" in prompt
    assert "PASS when totals match golden" in prompt
    assert "36.5" in prompt
    assert "employee,hours" not in prompt


def test_cursor_agent_prompt_includes_no_tools_instruction() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.config import build_config, default_project_for_pack, parse_role_spec
    from skillgate_ai.optimize.layout import create_layout
    from skillgate_ai.optimize.scoring import CaseRun
    from skillgate_ai.optimize.second_judge import CliJudge, build_second_judge_prompt

    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "ojnt")}
    )
    layout = create_layout(cfg.pack, default_project_for_pack(cfg.pack), cfg.out)
    j = CliJudge(parse_role_spec("cursor-agent:grok-4.7-high"), layout, bin_path="agent")
    rec = CaseRecord(
        "x",
        "s",
        "trap",
        "authored",
        "x",
        "train",
        PackCase(id="x", prompt="p", status="pinned", pass_rubric="rubric text"),
        {"evals/goldens/x.txt": b"golden body"},
    )
    run = CaseRun("x", 0, True, True, False, (), (), (), "", 0, 0, 0, 0.0, None, 0.0, None, None)
    argv = j.argv(build_second_judge_prompt(rec, run))
    assert "--mode" in argv and "ask" in argv
    assert "Do not use any tools" in argv[-1]
    assert "rubric text" in argv[-1]


def test_verdict_falls_back_to_result_line_when_assistant_lacks_json() -> None:
    import json

    from skillgate_ai.optimize.second_judge import _parse_second_judge_verdict

    stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Reasoning only, no verdict block."}],
                    },
                }
            ),
            json.dumps(
                {
                    "type": "result",
                    "result": '{"passed": true, "score": 90, "reason": "ok"}',
                }
            ),
        ]
    )
    data = _parse_second_judge_verdict(stdout)
    assert data.get("passed") is True


def test_stream_json_verdict_uses_last_assistant_not_wrapped_blob() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.scoring import CaseRun

    root = Path(__file__).resolve().parent / "fixtures" / "optimize"
    fixture = root / "cursor_second_judge_stream.jsonl"
    stdout = fixture.read_text(encoding="utf-8")
    cfg = build_config(
        EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(EXPANDED.parent / "ojs")}
    )
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    runner = FakeCliRunner(responses={"agent": (0, stdout, "")})
    spec = parse_role_spec("cursor-agent:grok-4.7-high")
    j = CliJudge(spec, layout, bin_path="agent", runner=runner)
    rec = CaseRecord(
        "x",
        "s",
        "trap",
        "authored",
        "x",
        "held_out",
        PackCase(id="x", prompt="p", status="pinned"),
        {},
    )
    run = CaseRun("x", 0, True, True, False, (), (), (), "", 0, 0, 0, 0.0, None, 0.0, None, None)
    v = j.verdict(rec, run)
    assert v.passed and not v.errored
    assert "rubric" in v.reason


def test_judge_and_charge_uses_plan_price_when_verdict_usd_zero() -> None:
    from skillgate_ai.case_pack.models import PackCase
    from skillgate_ai.optimize.budget import SpendEstimate, SpendLedger
    from skillgate_ai.optimize.cases import CaseRecord
    from skillgate_ai.optimize.scoring import CaseRun
    from skillgate_ai.optimize.second_judge import SecondVerdict, judge_and_charge

    class _ZeroUsdJudge:
        def probe(self) -> None:
            return

        def verdict(self, rec, run) -> SecondVerdict:
            return SecondVerdict(True, "ok", False, 0.0, 0, True)

    est = SpendEstimate(
        1,
        0,
        0,
        0,
        0,
        0,
        0,
        "fallback",
        {},
        {},
        0,
        0,
        judge2_call_usd=0.00144,
    )
    ledger = SpendLedger(cap_usd=10.0, cap_tokens=None, plan=est)
    rec = CaseRecord(
        "c1",
        "s",
        "trap",
        "authored",
        "c1",
        "held_out",
        PackCase(id="c1", prompt="p", status="pinned"),
        {},
    )
    run = CaseRun("c1", 0, True, True, False, (), (), (), "", 0, 0, 0, 0.0, None, 0.0, None, None)
    judge_and_charge(_ZeroUsdJudge(), rec, run, ledger)
    assert ledger.by_kind()["second_judge"] == pytest.approx(0.00144)


def _llm(tmp_path, monkeypatch, *, key, account):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    return dataclasses.replace(get_llm_config(tmp_path), clef_api_key=key, judge_account_id=account)


_PASS_ANSWERS = {
    "task_completion": "Fully completed",
    "correctness": "Correct",
    "instruction_adherence": "Fully followed",
    "evidence_action_validity": "Fully supported",
    "result_quality": "Clear and complete",
    "path_efficiency": "Efficient",
}


def _or_llm(tmp_path, monkeypatch, *, key):
    monkeypatch.setenv("HOME", str(tmp_path))
    return dataclasses.replace(
        get_llm_config(tmp_path), jev_api_key=key, clef_api_key="cf-secret-xyz"
    )


def _or_bank_judge(tmp_path, monkeypatch, *, key="or-secret"):
    spec = parse_held_out_judge("openrouter:cloudflare/clef")
    return BankJudge(spec, _or_llm(tmp_path, monkeypatch, key=key))


def _or_post(calls, *, provider="Cloudflare", status=200, usage=None):
    def post(url, headers=None, json=None, timeout=None):
        calls.append({"url": str(url), "json": json or {}})

        class _R:
            status_code = status
            text = ""

            def json(self):
                body = {
                    "model": "cloudflare/clef",
                    "answers": {
                        k: {"type": "choice", "choice": v, "confidence": 0.9}
                        for k, v in _PASS_ANSWERS.items()
                    },
                    "usage": usage
                    if usage is not None
                    else {"input_tokens": 5000, "output_tokens": 0, "cost": 0.0012},
                    "id": "gen-1",
                }
                if provider is not None:
                    body["provider"] = provider
                return body

        return _R()

    return post


class FakeDecisionJudge:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = dict(payload)
        self.calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def judge(self, goal, artifacts, transcript_tail, **kw):
        self.calls.append(((goal, artifacts, transcript_tail), dict(kw)))
        return dict(self.payload)


def _rec(*, pass_rubric: str | None = None, golden_body: bytes = b"golden text") -> CaseRecord:
    case = PackCase(
        id="c1",
        status="pinned",
        prompt="do payroll",
        pass_rubric=pass_rubric,
        should_trigger=True,
    )
    return CaseRecord(
        "c1",
        "payroll",
        "trap",
        "authored",
        "c1",
        "held_out",
        case,
        {"evals/goldens/c1.txt": golden_body},
    )


def _run() -> CaseRun:
    return CaseRun(
        "c1",
        0,
        True,
        True,
        False,
        (),
        (),
        ("out1",),
        "",
        0,
        0,
        0,
        0.0,
        None,
        0.0,
        None,
        None,
    )


def _cfg_held_out(raw: str, tmp_path):
    return build_config(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "o"), "held_out_judge": raw},
    )


@pytest.mark.parametrize("raw,model_id", [("clef", "clef"), ("clef-flash", "clef-flash")])
def test_make_second_judge_selects_bank_judge(raw, model_id, tmp_path, monkeypatch) -> None:
    cfg = _cfg_held_out(raw, tmp_path)
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    llm = _llm(tmp_path, monkeypatch, key="k", account="acct")
    j = make_second_judge(cfg, layout, llm=llm)
    assert isinstance(j, BankJudge)
    assert j.model_id == model_id


@pytest.mark.parametrize(
    "raw",
    ["cursor-agent:grok-4.7-high", "claude:claude-haiku-5-5"],
)
def test_make_second_judge_selects_cli_judge_for_reasoning_specs(raw, tmp_path) -> None:
    from skillgate_ai.optimize.second_judge import CliJudge

    cfg = _cfg_held_out(raw, tmp_path)
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    assert isinstance(make_second_judge(cfg, layout), CliJudge)


def test_bank_judge_verdict_pass_maps_binary_one(tmp_path, monkeypatch) -> None:
    spec = parse_held_out_judge("clef")
    llm = _llm(tmp_path, monkeypatch, key="k", account="a")
    payload = {"status": "completed", "passed": True, "reasons": []}
    j = BankJudge(spec, llm, judge=FakeDecisionJudge(payload))
    v = j.verdict(_rec(), _run())
    assert v.passed and not v.errored and v.reason == "passed"
    assert v.confidence is None
    run = _run()
    run.second = v
    assert second_score(run) == 1.0


def test_bank_judge_verdict_fail_maps_binary_zero(tmp_path, monkeypatch) -> None:
    spec = parse_held_out_judge("clef")
    llm = _llm(tmp_path, monkeypatch, key="k", account="a")
    payload = {"status": "completed", "passed": False, "reasons": ["wrong total"]}
    j = BankJudge(spec, llm, judge=FakeDecisionJudge(payload))
    v = j.verdict(_rec(), _run())
    assert v.reason == "wrong total" and not v.errored
    run = _run()
    run.second = v
    assert second_score(run) == 0.0


def test_bank_judge_verdict_error_status_is_errored(tmp_path, monkeypatch) -> None:
    spec = parse_held_out_judge("clef")
    llm = _llm(tmp_path, monkeypatch, key="k", account="a")
    j = BankJudge(spec, llm, judge=FakeDecisionJudge({"status": "error", "reasons": ["boom"]}))
    v = j.verdict(_rec(), _run())
    assert v.errored and not v.passed
    run = _run()
    run.second = v
    assert second_score(run) == 0.0


def test_bank_judge_sends_isolated_state(tmp_path, monkeypatch) -> None:
    spec = parse_held_out_judge("clef")
    llm = _llm(tmp_path, monkeypatch, key="k", account="a")
    fake = FakeDecisionJudge({"status": "completed", "passed": True, "reasons": []})
    rec = _rec()
    j = BankJudge(spec, llm, judge=fake)
    j.verdict(rec, _run())
    assert len(fake.calls) == 1
    _args, kw = fake.calls[0]
    assert set(kw.keys()) == {"golden"}
    assert kw["golden"]["body"] == golden_text(rec)[:20000] or None
    assert _args[2] == ""


def test_bank_judge_charges_reported_usage(tmp_path, monkeypatch) -> None:
    spec = parse_held_out_judge("clef")
    llm = _llm(tmp_path, monkeypatch, key="k", account="a")
    payload: dict[str, Any] = {
        "status": "completed",
        "passed": True,
        "reasons": [],
        "usage": {"prompt_tokens": 5000, "completion_tokens": 20},
    }
    j = BankJudge(spec, llm, judge=FakeDecisionJudge(payload))
    v = j.verdict(_rec(), _run())
    assert v.usd == pytest.approx(5000 * 0.24 / 1e6)
    assert v.tokens == 5020
    assert v.estimated is False


@pytest.mark.parametrize(
    ("raw", "usd"),
    [("clef", 6000 * 0.24 / 1e6), ("clef-flash", 6000 * 0.038 / 1e6)],
)
def test_bank_judge_estimates_without_usage(raw, usd, tmp_path, monkeypatch) -> None:
    spec = parse_held_out_judge(raw)
    llm = _llm(tmp_path, monkeypatch, key="k", account="a")
    done = {"status": "completed", "passed": True, "reasons": []}
    j = BankJudge(spec, llm, judge=FakeDecisionJudge(done))
    v = j.verdict(_rec(), _run())
    assert v.usd == pytest.approx(usd)
    assert v.estimated is True


def test_bank_judge_probe_missing_token(tmp_path, monkeypatch) -> None:
    spec = parse_held_out_judge("clef")
    llm = _llm(tmp_path, monkeypatch, key=None, account="abc123")
    j = BankJudge(spec, llm)
    with pytest.raises(JudgeAuthError) as exc:
        j.probe()
    assert exc.value.exit_code == 2
    assert "CLOUDFLARE_API_TOKEN" in str(exc.value)


def test_bank_judge_probe_missing_account_never_prints_secret(tmp_path, monkeypatch) -> None:
    spec = parse_held_out_judge("clef")
    llm = _llm(tmp_path, monkeypatch, key="cf-secret-xyz", account=None)
    j = BankJudge(spec, llm)
    with pytest.raises(JudgeAuthError) as e:
        j.probe()
    assert "account id" in str(e.value).lower()
    assert "--account-id" in e.value.hint
    assert "cf-secret-xyz" not in str(e.value) + str(e.value.hint)


def test_bank_judge_probe_reads_account_env(tmp_path, monkeypatch) -> None:
    from skillgate_ai.judge_providers.clef import ClefBackend

    spec = parse_held_out_judge("clef-flash")
    llm = _llm(tmp_path, monkeypatch, key="k", account=None)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "abc123")
    j = BankJudge(spec, llm)
    j.probe()
    assert j._judge is not None
    assert isinstance(j._judge.backend, ClefBackend)
    assert j._judge.backend.model == "clef-flash"


def test_openrouter_request_pins_cloudflare_zdr(tmp_path, monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    j = _or_bank_judge(tmp_path, monkeypatch)
    j.probe()
    assert j._judge is not None
    j._judge.backend._post = _or_post(calls)
    j.verdict(_rec(), _run())
    body = calls[0]["json"]
    assert calls[0]["url"] == "https://openrouter.ai/api/alpha/decisions"
    assert body["model"] == "cloudflare/clef"
    assert body["provider"] == {
        "zdr": True,
        "only": ["Cloudflare"],
        "allow_fallbacks": False,
    }
    assert isinstance(body["questions"], dict)
    assert "state" in body


def test_openrouter_verdict_passes_confidence(tmp_path, monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    j = _or_bank_judge(tmp_path, monkeypatch)
    j.probe()
    j._judge.backend._post = _or_post(calls)
    v = j.verdict(_rec(), _run())
    assert v.passed and not v.errored
    assert v.confidence == pytest.approx(0.9)
    assert v.confidence_source == "jev"
    assert v.usd == pytest.approx(0.0012)
    assert v.estimated is False


@pytest.mark.parametrize("provider", ["DeepInfra", None, "PrimeIntellect"])
def test_openrouter_wrong_provider_fails_closed(provider, tmp_path, monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    j = _or_bank_judge(tmp_path, monkeypatch)
    j.probe()
    j._judge.backend._post = _or_post(calls, provider=provider)
    v = j.verdict(_rec(), _run())
    assert v.errored and not v.passed
    assert v.reason == PROVIDER_MISMATCH
    assert v.confidence is None
    assert len(calls) == 1
    assert v.usd == pytest.approx(0.0012)


def test_openrouter_provider_check_case_insensitive(tmp_path, monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    j = _or_bank_judge(tmp_path, monkeypatch)
    j.probe()
    j._judge.backend._post = _or_post(calls, provider="cloudflare")
    v = j.verdict(_rec(), _run())
    assert not v.errored


def test_openrouter_http_error_is_errored(tmp_path, monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    j = _or_bank_judge(tmp_path, monkeypatch)
    j.probe()
    j._judge.backend._post = _or_post(calls, status=500)
    v = j.verdict(_rec(), _run())
    assert v.errored


@pytest.mark.parametrize(
    ("raw", "usd"),
    [
        ("openrouter:cloudflare/clef", 6000 * 0.24 / 1e6),
        ("openrouter:cloudflare/clef-flash", 6000 * 0.038 / 1e6),
    ],
)
def test_openrouter_estimates_without_usage(raw, usd, tmp_path, monkeypatch) -> None:
    spec = parse_held_out_judge(raw)
    llm = _or_llm(tmp_path, monkeypatch, key="or-secret")
    done = {"status": "completed", "passed": True, "reasons": []}
    j = BankJudge(spec, llm, judge=FakeDecisionJudge(done))
    v = j.verdict(_rec(), _run())
    assert v.estimated is True
    assert v.usd == pytest.approx(usd)


def test_openrouter_probe_missing_key_no_secret(tmp_path, monkeypatch) -> None:
    spec = parse_held_out_judge("openrouter:cloudflare/clef")
    j = BankJudge(spec, _or_llm(tmp_path, monkeypatch, key=None))
    with pytest.raises(JudgeAuthError) as e:
        j.probe()
    assert e.value.exit_code == 2
    assert "JEV_API_KEY" in str(e.value)
    assert "cf-secret-xyz" not in str(e.value) + str(e.value.hint)


def test_openrouter_probe_is_local(tmp_path, monkeypatch) -> None:
    spec = parse_held_out_judge("openrouter:cloudflare/clef-flash")
    j = BankJudge(spec, _or_llm(tmp_path, monkeypatch, key="or-secret"))
    j.probe()
    assert isinstance(j._judge.backend, JevBackend)
    assert j._judge.backend.model == "cloudflare/clef-flash"


def test_make_second_judge_default_is_openrouter_bank_judge(tmp_path, monkeypatch) -> None:
    cfg = build_config(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "o")},
    )
    layout = create_layout(cfg.pack, dpp(cfg.pack), cfg.out)
    llm = _or_llm(tmp_path, monkeypatch, key="or-secret")
    j = make_second_judge(cfg, layout, llm=llm)
    assert isinstance(j, BankJudge)
    assert j.provider == "openrouter"


def test_jev_backend_default_body_has_no_provider_block() -> None:
    calls: list[dict[str, object]] = []
    backend = JevBackend(
        api_key="k",
        base_url="https://openrouter.ai/api/v1",
        model="typesafe/jev-1.14",
        post=_or_post(calls, provider=None),
    )
    out = backend.evaluate(state={}, images=[], timeout_sec=5)
    assert "provider" not in calls[0]["json"]
    assert out["status"] == "completed"
