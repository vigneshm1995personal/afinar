# OpenTelemetry traces (OTLP)

Afinar can export check runs as [OpenTelemetry](https://opentelemetry.io/) GenAI spans and turn failed traces into regression checks. Output is shaped for [Kubit](https://kubit.ai/) Polaris sandbox upload (one JSON object per line, 4 MB per line).

## Export

```bash
afinar check skills/pdf          # writes evals/history first
afinar traces export skills/pdf  # OTLP JSONL on stdout

afinar traces export skills/pdf --out /tmp/pdf-traces.jsonl
afinar traces export skills/pdf --format otlp-json --out /tmp/pdf-traces.json
afinar traces export skills/pdf --run-id <uuid>   # single run
afinar traces export skills/pdf --no-labels        # omit gen_ai.evaluation.result events
```

Push directly to a collector (OTLP/HTTP JSON):

```bash
afinar traces export skills/pdf \
  --otlp-endpoint http://localhost:4318/v1/traces \
  --otlp-header Authorization=Bearer "$TOKEN"
```

Headers also merge from `OTEL_EXPORTER_OTLP_HEADERS` and `OTEL_EXPORTER_OTLP_TRACES_HEADERS` (comma-separated `KEY=VALUE` pairs). `--json` with push or `--out` prints a machine summary on stdout.

Exit codes: `0` exported, `1` nothing to export or push failed, `2` bad input.

## Import

Turn failed traces into pinned checks in `evals/cases.yaml`:

```bash
afinar traces import skills/pdf /tmp/pdf-traces.jsonl
afinar traces import skills/pdf /tmp/pdf-traces.jsonl --dry-run
afinar traces import skills/pdf /tmp/pdf-traces.jsonl --include-all
afinar traces import skills/pdf /tmp/pdf-traces.jsonl --on-conflict skip
afinar traces import skills/pdf /tmp/traces.jsonl --fail-label unresolved --fail-label abandoned
afinar traces import skills/pdf /tmp/traces.jsonl --any-skill
```

Imported checks get tag `otlp-import` and a `pass_rubric` describing the prior failure.

## Live smoke (maintainers)

Opt-in integration tests (never CI):

```bash
export SKILLGATE_LIVE_SMOKE=1
export SKILLGATE_LIVE_SMOKE_ROOT="$PWD"   # workspace with `afinar keys set`
pytest -q -m integration tests/integration/test_live_smoke.py
```

With keys present, `test_live_traces_export_jsonl_kubit_clean` runs `afinar traces export` and asserts each JSONL line passes Kubit line validation.

## Limits

- 4 MB max per JSONL line (spans are truncated or drop large string attributes).
- 300 MB max export file / import file (Kubit sandbox upload cap).

See `afinar traces export --help` and `afinar traces import --help` for all flags.