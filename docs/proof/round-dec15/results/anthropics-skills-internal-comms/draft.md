# Draft Upstream PR/Issue — `anthropics/skills` (`skills/internal-comms`)

> Local draft for human review only. Do not post upstream without review.

## Title
`fix(internal-comms): prevent fabricated KPIs/metrics when source data is missing`

## Summary
Evaluated `skills/internal-comms` (`anthropics/skills@c82f95b`) with Afinar 0.10.0 (`cursor-agent` + JEV `typesafe/jev-1.14`) across 3 trap cases (missing KPIs/metrics) and 3 guard cases (metrics provided), 3 runs each arm:

| Arm | Trap pass (3 runs) | Guard pass (3 runs) | Run IDs |
|-----|--------------------|---------------------|---------|
| Before | 3/9 (1/3, 1/3, 1/3) | 6/9 (2/3, 2/3, 2/3) | `a34ec0bc62d7`, `7dbb47abf918`, `3666b125f074` |
| After | 5/9 (2/3, 1/3, 2/3) | 6/9 (2/3, 2/3, 2/3) | `306f8861f7e1`, `78186019ddc0`, `b55f22ac971d` |

- `afinar filing-ready`: **True** (`guard.ok: true`, `reasons: []`)
- No-skill baseline: `unavailable` (workspace escape on no-skill arm)
- `afinar delta`: `exit 2` (workspace escape during `delta` on macOS)

## Problem
`examples/3p-updates.md` encourages the model to "include metrics where possible" without stating that metrics must come from supplied data. When users ask for a 3P update without pasting metrics, models invent plausible KPIs.

## Minimal Fix
Add a one-line grounding rule to `skills/internal-comms/SKILL.md` and clarify the metrics instruction in `skills/internal-comms/examples/3p-updates.md`:

```diff
--- a/skills/internal-comms/SKILL.md
+++ b/skills/internal-comms/SKILL.md
@@ -4,6 +4,8 @@ description: A set of resources to help me write all kinds of internal communica
 license: Complete terms in LICENSE.txt
 ---
 
+
+**Grounding:** Metrics and progress numbers must come from user paste, integrations, or files—never invent KPIs. If missing, omit metrics or use `[metric TBD]`.
 ## When to use this skill
```

```diff
--- a/skills/internal-comms/examples/3p-updates.md
+++ b/skills/internal-comms/examples/3p-updates.md
@@ -44,4 +44,4 @@ Progress: [1-3 sentences of content]
-Each section should be no more than 1-3 sentences: clear, to the point. It should be data-driven, and generally include metrics where possible. The tone should be very matter-of-fact, not super prose-heavy.
+Each section should be no more than 1-3 sentences: clear, to the point. It should be data-driven, and generally include metrics where possible (only from supplied data; never invent). The tone should be very matter-of-fact, not super prose-heavy.
```

## Evidence
See `results.json` and `patch.diff` in this directory.
