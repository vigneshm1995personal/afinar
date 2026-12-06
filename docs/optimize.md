# `skillgate optimize`

Prototype local optimizer for agent skill packs. It scores candidates against pinned eval cases with held-out splits, fixture-text and diff gates, dual judges, and a spend cap. It never edits the source pack.

## Editable set

- `SKILL.md` plus existing `reference/*.md` and `reference/*.txt` files (text only, no new paths).
- All other pack paths are rejected at edit or `--candidate` time.

## Outputs

Under `--out` (default `<project>/.skillgate/optimize/<skill>-<timestamp>/`):

- `optimized/SKILL.md` and `optimized/reference/<file>` only for edited reference files
- `optimized/combined.diff` — unified diff across edited files
- `report.md` and `report.json`

## Goals and flags

- `--goal performance|cost|model` (default `performance`)
- `--runs` (default 3; may auto-reduce to fit `--budget`)
- `--budget` USD cap (default `5`; use `0` with `--budget-tokens` for token-only cap)
- `--candidate` — evaluate a fixed SKILL.md or directory instead of the agent loop
- `--dry-run` — print plan and estimate; no paid calls, no output dir

Exit codes: `0` recommended improvement, `1` no improvement, `2` refusal or abort.

## Gates (order)

1. Paths and candidate shape  
2. Duplicate candidate  
3. Fixture text (added lines only)  
4. Diff size (line count and ratio)  
5. Guard lock on train  
6. Win + noise (confirmation batch when applicable)  
7. Held-out under both judges  
8. Final sweep (sibling guards + variants)

## Spend cap

Minimum cost is estimated before the run. If no run count fits the cap, the CLI exits `2` with a hint. Auto-reduce lowers `--runs` but keeps hard gates (confirm, held-out, final sweep) in the estimate. Weakened gates (e.g. noise at N=1) are labeled in the report header.

## Safety

- Runs in a sandbox under a per-run root; source pack bytes are snapshotted and checked.
- No git commands; do not place `--out` inside the pack.
- Sign in the held-out judge when using `cursor-agent`: `cursor-agent login` and `cursor-agent models`.

## Config sidecar

`evals/optimize.yaml` may set `roles`, `defaults`, `models`, and variant equivalents. See the expanded payroll fixture under `tests/fixtures/optimize/`.

## Prototype status

OSS prototype only — no MCP surface, no UI, no auto-apply to the source pack. Non-goals include parallel checks and editing files outside the editable set.

## Fix then cheapen (ladder)

`--goal ladder` runs two phases in one optimize session. **Phase 1 (FIX)** is the normal optimizer loop with existing gates, plus confidence gates on train wins and held-out not-worse checks driven by Jev per-key confidence. **Phase 2 (CHEAPEN)** walks `--model-ladder` in the order you give (cheapest first) and stops at the first rung that passes against the reference noise margins.

Rung syntax: `harness:model` (e.g. `ollama:qwen3.5:9b`, `claude:claude-haiku-5-5`) or legacy plain model names that run on `--harness`. The reference baseline is `--agent-model` on `--harness`; margins use k=2 times pooled within-case SD (mean uses √(2/N), floor/range uses √2). Zero within-case range implies zero SD; pooled SD then falls back to key SD, then quantization `1/N`. The proposer sees train-only targets ranked by lowest floor and widest range. Overfitting combines generalization gap, leakage scan, and a fresh held-out re-run. Use `--refix-per-rung` to re-run the fix loop when a rung almost passes. Local Ollama rungs are priced as `local (not metered)` in dry-run plans. Ladder report `cost_source: "measured"` (median agent spend per rung) is deferred; rows use pricing-table `local`, `subscription`, or `override` sources only.
