# skillgate optimize

All eval cases run N times on the picked agent model (train + held-out). Every repeat must pass the check path (`--judge`) and the clef second grader (`--second-judge`, default `openrouter:cloudflare/clef` pinned to Cloudflare with ZDR, no fallbacks). Train failures drive single-shot optimizer edits (up to `--max-rounds`). Cheaper models are scored on the final files; the lowest-cost all-pass model is recommended. Clef grading cost is tracked in `spend.clef_usd`.

## Pass bar

`runs` repeats per case; each needs `passed` and not `errored`. Agent escape on one repeat fails that repeat (`workspace_escape`) without aborting. Optimizer escape aborts exit 2.

If train is all-pass but held-out is not, the session fails immediately with `stopped_reason: final_check_failed` (no further proposer rounds).

## Held-out leak protection

Before any paid work, optimize preflights that held-out distinguishing text (case ids, rubrics, authored judge questions, fixture literals) cannot reach the proposer prompt or train-only workspace. Builtin judge questions are excluded. Runtime proposer prompts are scanned the same way.

## Flags

`--runs`, `--budget` (>0), `--holdout`, `--max-rounds` (0–20), `--agent-model`, `--harness`, `--optimizer-model`, `--judge`, `--model-ladder`, `--no-cache`, `--dry-run`, `--out`, `--json`.

`evals/optimize.yaml` defaults may set `parallel_workers` (1–32) and `isolate_mcp` (bool).

Environment (AFINAR wins over SKILLGATE for the same suffix):

- `AFINAR_ISOLATE_MCP` / `SKILLGATE_ISOLATE_MCP` — default on; writes an empty MCP config under the eval workspace and passes it to harness children.
- Case scoring may run with `parallel_workers` > 1 when safe (not for fresh candidate model runs).

## Report

Schema `skillgate.optimize/v2`: `baseline`, `rounds`, `models`, `recommended_model`, `saving`, `spend`, `cache`, `warnings`. Models include per-case repeats with tokens and latency. Dry-run plans include `isolate_mcp` and `parallel_workers`.

## Cheaper models

Eligible candidates: `all_pass`, empty `skipped_reason`, cost below picked when known. Lowest cost wins; ties keep list order.

## Outputs

On pass with edits: `optimized/SKILL.md`, `optimized/models/<picked-model-slug>/…`, `combined.diff`, `report.md/json`. On fail: originals, empty diff.

Baseline agent runs are cached on disk (`clef` verdict fields included); clef errors are not cached.