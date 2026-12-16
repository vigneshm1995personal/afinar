## Summary

Grounding fix for `k-dense-ai-scientific-agent-skills-market-research-reports` (K-Dense-AI/scientific-agent-skills@157fc7b) — trap vs guard eval pack (Afinar).

| Arm | Trap pass | Guard pass |
|-----|-----------|------------|
| Before | 0/0 | 0/0 |
| After | 0/0 | 0/0 |

`afinar filing-ready`: **False**

## Problem

Models invent credible-sounding facts when required inputs are missing.

## Fix

Smallest `SKILL.md` grounding rule + version bump per upstream conventions.

## Evidence

See `results.json` and `patch.diff` in this folder. Judge: JEV via OpenRouter; harness: cursor-agent.
