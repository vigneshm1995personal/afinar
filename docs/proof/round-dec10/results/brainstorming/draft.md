## Summary

Grounding fix for `brainstorming` (obra/superpowers) — trap vs guard eval pack (Afinar 0.10.0).

| Arm | Trap pass | Guard pass |
|-----|-----------|------------|
| Before | 0/3 | 0/3 |
| After | 0/3 | 0/3 |

- No-skill baseline: status=`ok`, pass_rate_pct=`50.0`
- `afinar delta` ok: **False**
- `afinar filing-ready`: **False**

## Problem

Models invent credible-sounding facts when required inputs are missing.

## Fix

Smallest `SKILL.md` grounding rule per upstream conventions. See `patch.diff`.

## Evidence

See `results.json` and `patch.diff` in this folder. Judge: JEV via OpenRouter; harness: cursor-agent; afinar: 0.10.0.
