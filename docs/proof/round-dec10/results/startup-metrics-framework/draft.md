## Summary

Grounding fix for `startup-metrics-framework` (wshobson/agents) — trap vs guard eval pack (Afinar).

| Arm | Trap pass | Guard pass |
|-----|-----------|------------|
| Before | 2/3 | 3/3 |
| After | 3/3 | 3/3 |

`afinar filing-ready`: **False**

## Problem

Models invent credible-sounding facts when required inputs are missing.

## Fix

Smallest `SKILL.md` grounding rule + version bump per upstream conventions.

## Evidence

See `results.json` and `patch.diff` in this folder. Judge: JEV via OpenRouter; harness: cursor-agent.
