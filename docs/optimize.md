# skillgate optimize

All eval cases run N times on the picked agent model (train + held-out). Every repeat must pass the check path (`--judge`) and the clef second grader (`--second-judge`, default `openrouter:cloudflare/clef` pinned to Cloudflare with ZDR, no fallbacks). Train failures drive single-shot optimizer edits (up to `--max-rounds`). Cheaper models are scored on the final files; the lowest-cost all-pass model is recommended. Clef grading cost is tracked in `spend.clef_usd`.

## Pass bar

`runs` repeats per case; each needs `passed` and not `errored`. Agent escape on one repeat fails that repeat (`workspace_escape`) without aborting. Optimizer escape aborts exit 2.

## Flags

`--runs`, `--budget` (>0), `--holdout`, `--max-rounds` (0–20), `--agent-model`, `--harness`, `--optimizer-model`, `--judge`, `--model-ladder`, `--no-cache`, `--dry-run`, `--out`, `--json`.

## Report

Schema `skillgate.optimize/v2`: `baseline`, `rounds`, `models`, `recommended_model`, `saving`, `spend`, `cache`, `warnings`. Models include per-case repeats with tokens and latency.

## Cheaper models

Eligible candidates: `all_pass`, empty `skipped_reason`, cost below picked when known. Lowest cost wins; ties keep list order.

## Outputs

On pass with edits: `optimized/SKILL.md`, `combined.diff`, `report.md/json`. On fail: originals, empty diff.
