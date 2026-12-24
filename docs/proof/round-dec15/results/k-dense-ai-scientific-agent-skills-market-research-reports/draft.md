## Summary

Grounding fix for `k-dense-ai-scientific-agent-skills-market-research-reports` (K-Dense-AI/scientific-agent-skills@157fc7b) — trap vs guard eval pack (Afinar 0.10.0).

| Arm | Trap pass | Guard pass |
|-----|-----------|------------|
| Before | 1/3 | 1/3 |
| After | 1/3 | 1/3 |

- No-skill baseline: status=`unavailable`, pass_rate_pct=`None`
- `afinar delta` ok: **False**
- `afinar filing-ready`: **False**

## Problem

Models invent credible-sounding facts when required inputs are missing.

## Fix

Smallest `SKILL.md` grounding rule per upstream conventions. See `patch.diff`.

## Evidence

See `results.json` and `patch.diff` in this folder. Judge: JEV via OpenRouter; harness: cursor-agent; afinar: 0.10.0.
