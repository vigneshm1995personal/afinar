# OpenTelemetry traces (OTLP)

Afinar can export check runs as [OpenTelemetry](https://opentelemetry.io/) GenAI spans and turn failed traces into regression checks. Output is shaped for [Kubit](https://kubit.ai/) Polaris sandbox upload (one JSON object per line, 4 MB per line).

## Pack paths and `--allow-root`

`afinar traces export` and `afinar traces import` resolve the skill pack under the workspace root like other pack commands. Use `--allow-root` when the pack lives deep under the workspace and is not an ancestor of the current working directory (same as `afinar check --allow-root`).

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

Headers also merge from `OTEL_EXPORTER_OTLP_HEADERS` and `OTEL_EXPORTER_OTLP_TRACES_HEADERS` (comma-separated `KEY=VALUE` pairs). CLI export uses `os.environ` for those variables when no explicit env mapping is passed. Header values are never printed in logs or `--json` summaries. `--json` with push or `--out` prints a machine summary on stdout.

Exit codes: `0` exported, `1` nothing to export or push failed, `2` bad input.

## Span and event schema

Each check **task** becomes one root span (`kind` client, name `eval.check`) plus stored harness spans rewritten to the same deterministic `traceId`. Root attributes include `afinar.case.id`, `afinar.case.prompt` (verbatim from the task; not redacted), `gen_ai.input.messages` / `gen_ai.output.messages` (JSON strings with harness redaction for tool arguments), and evaluation metadata.

Unless `--no-labels` is set, the root span carries a `gen_ai.evaluation.result` event (Polaris evaluation label). Child spans keep stored IDs except `traceId`, which is rewritten for a stable export.

## 4 MB line limit and truncation

JSONL mode emits one flattened span object per line. Each line must be ≤ 4 MB UTF-8. Oversized string attributes are dropped or truncated with `... [afinar: truncated N bytes]` markers; dropped attribute keys are recorded on `afinar.dropped_attributes`. If a line cannot be shrunk, export fails with exit code `1`.

Envelope mode (`--format otlp-json`) batches spans into `resourceSpans` JSON under the same size budgets used for OTLP/HTTP push.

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

### Failure detection (Tiers A / B)

- **Tier A:** span `status.code` is ERROR, or a `gen_ai.evaluation.result` event on the root span has `gen_ai.evaluation.score.label` = `fail`.
- **Tier B:** root span attributes include configured `--fail-label` values (Polaris-style string attributes), when Tier A did not already fail the trace.

When the root span is OK, ERROR status on child spans alone does not import. Use `--no-labels` on export if downstream tools should not see evaluation events; import then relies on Tier A status / Tier B labels only.

### Case identity and collisions

Imported case IDs are derived from `afinar.case.id` on the root span (sanitized). Conflicts with existing cases are handled with `--on-conflict` (`fail`, `skip`, or `replace`). `--dry-run` reports planned rows without writing.

Imported checks get tag `otlp-import` and a `pass_rubric` describing the prior failure.

## Live smoke (maintainers)

Opt-in integration tests (never CI):

```bash
export AFINAR_LIVE_SMOKE=1
export AFINAR_LIVE_SMOKE_ROOT="$PWD"   # workspace with `afinar keys set`
pytest -q -m integration tests/integration/test_live_smoke.py
```

With keys present, the live smoke runs real harness `check`, `traces export`, and `traces import --dry-run` for each configured agent CLI.

## Limits

- 4 MB max per JSONL line (spans are truncated or drop large string attributes).
- 300 MB max export file / import file (Kubit sandbox upload cap).

See `afinar traces export --help` and `afinar traces import --help` for all flags, or [mcp.md](mcp.md#opentelemetry-traces) for the `trace_import` and `trace_export` MCP tools.