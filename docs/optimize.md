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

- `--goal performance|cost|model|ladder` (default `performance`)
- `--agent-model` **required** for every goal (or `models.agent` in `evals/optimize.yaml`; the flag wins)
- `--optimizer-model`, `--variant-model` (defaults `claude:claude-sonnet-5-5` / `claude:claude-haiku-5-5`)
- `--runs` (default 3; may auto-reduce to fit `--budget`)
- `--budget` USD cap (default `5`; use `0` with `--budget-tokens` for token-only cap)
- `--candidate` — evaluate a fixed SKILL.md or directory instead of the agent loop
- `--dry-run` — print plan and estimate; no paid calls, no output dir

Exit codes: `0` recommended improvement, `1` no improvement, `2` refusal or abort.

## Agent model (required)

Precedence for the reference/agent-under-test model:

1. `--agent-model` (CLI flag)
2. `models.agent` in the file passed to `--config`
3. `models.agent` in the pack sidecar `evals/optimize.yaml`

If none is set, the CLI exits `2` and lists supported models for the harness (`--harness` omitted or `auto` lists every agent harness). Environment variables (`ANTHROPIC_MODEL`, `CURSOR_MODEL`, `CODEX_MODEL`, `SKILLGATE_LOCAL_MODEL`) and the Claude CLI default are **never** used as the optimize agent model.

Pricing and agent runs use the same model. Plan and report JSON expose:

- `models.agent.source`: `flag` or `config`
- `optimizer_source` and `variant_source`: `default`, `config`, or `flag`

Example sidecar:

```yaml
models:
  agent: claude-sonnet-5-5
```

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

## Held-out judge (judge2)

Skill Gate checks are judged only by System 1 decision models, never a reasoning or chat LLM. There is no silent fallback to a reasoning judge, including defaults and `auto`.

| Input | Parsed | Confidence |
|---|---|---|
| `openrouter:cloudflare/clef` (**default**) | `cloudflare/clef` / provider `openrouter` | decision |
| `openrouter:cloudflare/clef-flash` | `cloudflare/clef-flash` / provider `openrouter` | decision |
| `clef`, `clef:clef`, `clef-flash`, `clef:clef-flash` | clef models / provider `clef` | binary |
| `claude:<m>`, `cursor-agent:<m>` | CLI role spec | binary |
| anything else (incl. `openrouter:deepinfra/clef`, `openrouter:clef`) | error, exit 2 | — |

Default: `openrouter:cloudflare/clef`.

**Setup.** OpenRouter route: `JEV_API_KEY` (your OpenRouter key; `skillgate keys set`). **Opt-in `clef`/`clef-flash` (Cloudflare direct):** `CLOUDFLARE_API_TOKEN` via `skillgate keys set`, account id `CLOUDFLARE_ACCOUNT_ID` or `skillgate judge provider set clef --account-id <id>`. Preflight fails with exit 2 and names what is missing.

**Privacy / ZDR proof.** Every request sends `"provider": {"zdr": true, "only": ["Cloudflare"], "allow_fallbacks": false}`. Responses whose `provider` is not `Cloudflare` are scored as errors (fail closed, no fallback). Sources: https://openrouter.ai/api/v1/endpoints/zdr lists `Cloudflare | cloudflare/clef` and `cloudflare/clef-flash`. The Cloudflare model page https://developers.cloudflare.com/workers-ai/models/clef/ says "Zero data retention: Yes". DeepInfra and PrimeIntellect also serve clef on OpenRouter but are excluded: DeepInfra serves fp8 quantization (a different model than the one validated), and pinning to one provider keeps judge identity stable.

**Prices.** OpenRouter clef costs $0.24/M input and clef-flash $0.038/M input, with output free. `usage.cost` is charged per call when reported; otherwise the estimate is 6,000 tokens × price. Legacy CLI judges are estimated at $0.027/call.

**Confidence.** The OpenRouter route returns per-key confidence. Each verdict records `confidence` and `confidence_source`, and the report shows `held_out_judge_confidence: "decision"`. The Cloudflare-direct route stays `binary`. Held-out gates and the ladder `held_out_second` bar still score judge2 as pass = 1.0 and fail = 0.0, because `confidence.py` is unchanged.

**Vercel AI Gateway:** not supported. The available key was rejected (401), and no decisions endpoint was tested.

**Perplexity (`pplx`).** Not available in this repo's judge bank; zero-retention and no-training terms are unverified. Could only be added later as an opt-in adapter after retention terms are verified.

**Dry-run.** Shows the `judges` block and a `Judge spend:` line splitting Jev, judge2, and optimizer turns.

## Safety

- Runs in a sandbox under a per-run root; source pack bytes are snapshotted and checked.
- No git commands; do not place `--out` inside the pack.
- Legacy reasoning judges (`cursor-agent:`) need `cursor-agent login` and `cursor-agent models`.

## Config sidecar

`evals/optimize.yaml` may set `roles`, `defaults`, `models` (`agent`, `optimizer`, `variant_model`, `held_out_judge`, `train_judge`), and variant equivalents. See the expanded payroll fixture under `tests/fixtures/optimize/`.

## Prototype status

OSS prototype only — no MCP surface, no UI, no auto-apply to the source pack. Non-goals include parallel checks and editing files outside the editable set.

## Fix then cheapen (ladder)

`--goal ladder` runs two phases in one optimize session. **Phase 1 (FIX)** is the normal optimizer loop with existing gates, plus confidence gates on train wins and held-out not-worse checks driven by Jev per-key confidence. **Phase 2 (CHEAPEN)** walks `--model-ladder` in the order you give (cheapest first) and stops at the first rung that passes against the reference noise margins.

Rung syntax: `harness:model` (e.g. `ollama:qwen3.5:9b`, `claude:claude-haiku-5-5`) or legacy plain model names that run on `--harness`. The reference baseline is `--agent-model` (or `models.agent`) on `--harness`; margins use k=2 times pooled within-case SD (mean uses √(2/N), floor/range uses √2). Zero within-case range implies zero SD; pooled SD then falls back to key SD, then quantization `1/N`. The proposer sees train-only targets ranked by lowest floor and widest range. Overfitting combines generalization gap, leakage scan, and a fresh held-out re-run. Use `--refix-per-rung` to re-run the fix loop when a rung almost passes. Local Ollama rungs are priced as `local (not metered)` in dry-run plans. Ladder report `cost_source: "measured"` (median agent spend per rung) is deferred; rows use pricing-table `local`, `subscription`, or `override` sources only.
