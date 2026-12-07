# skillgate optimize

Train + held-out cases are scored in two phases:

1. **Iterate** — one agent run per case per wave; failing cases may be rerun before the proposer; train failures drive single-shot optimizer edits (up to `--max-rounds`).
2. **Final check** — when iterate is all-pass on train and held-out, every case is scored again with `--final-runs` repeats (`fresh`, `phase=final`). Any failure is `stopped_reason: final_check_failed`.

Every repeat must pass the check path (`--judge`) and the second grader (`--second-judge`, default `openrouter:cloudflare/clef`). If train is all-pass on iterate but held-out is not, the session fails with `stopped_reason: held_out_only_failures` (no final check, no proposer when train never failed).

Default reasoning judge questions (`reasoning_1`, `reasoning_2`) are injected at preflight; they carry a builtin marker and are excluded from held-out leak scans.

## Held-out leak protection

Preflight scans proposer-facing text so held-out distinguishing content cannot reach the optimizer. Builtin / default reasoning questions are excluded.

## Flags

`--final-runs` (default 1), `--budget`, `--holdout`, `--max-rounds`, `--parallel` (capped at 4 workers), `--isolate-mcp` / `--no-isolate-mcp`, `--agent-model`, `--harness`, `--optimizer-model`, `--judge`, `--model-ladder`, `--no-cache`, `--dry-run`, `--out`, `--json`. Hidden deprecated `--runs` maps to `--final-runs`.

`evals/optimize.yaml` defaults may set `final_runs`, `parallel`, and `isolate_mcp`.

Environment (when cli/yaml do not set `isolate_mcp`):

- `AFINAR_ISOLATE_MCP` / `SKILLGATE_ISOLATE_MCP` — default on; harness children receive an empty MCP config path via `AFINAR_OPTIMIZE_MCP_CONFIG` (see `harness/cursor_env.py` and `harness/commands.py`).

Parallel case scoring uses eval workspace slots (`layout.eval_slots`, count = `--parallel`). Some harnesses always score serially.

## Report

Schema `skillgate.optimize/v2`: `baseline` (iterate), `rounds`, `models`, `recommended_model`, `saving`, `spend`, `cache`, `warnings`, `final_runs`, `parallel`. Dry-run plans include `isolate_mcp`, `parallel`, and `final_runs`.

## Outputs

On pass with edits: `optimized/SKILL.md`, `optimized/models/<picked-model-slug>/…`, `combined.diff`, `report.md/json`. On fail: originals, empty diff.