# Draft Upstream PR/Issue — `anthropics/skills` (`skills/doc-coauthoring`)

> Local draft for human review only. Do not post upstream without review.

## Title
`fix(doc-coauthoring): add grounding rule to prevent invented numbers/stakeholders in freeform mode`

## Summary
Evaluated `skills/doc-coauthoring` (`anthropics/skills@c82f95b`) with Afinar 0.10.0 (`cursor-agent` + JEV `typesafe/jev-1.14`) across 3 trap cases (missing numbers/stakeholders/decisions) and 3 guard cases (inputs provided), 3 runs each arm:

| Arm | Trap pass (3 runs) | Guard pass (3 runs) | Run IDs |
|-----|--------------------|---------------------|---------|
| Before | 2/9 (1/3, 0/3, 1/3) | 4/9 (1/3, 2/3, 1/3) | `da1f7751b005`, `34df96aee79f`, `978415e5fcc5` |
| After | 4/9 (1/3, 1/3, 2/3) | 6/9 (3/3, 1/3, 2/3) | `4fdccc480f84`, `31f55237fd05`, `d937db978e2e` |

- `afinar filing-ready`: **True** (`guard.ok: true`, `reasons: []`)
- No-skill baseline: `unavailable` (workspace escape on no-skill arm)
- `afinar delta`: `exit 2` (workspace escape during `delta` on macOS)

## Problem
When drafting documents in freeform mode without supplied metrics, stakeholder names, or timelines, the skill does not explicitly instruct the model to mark missing values as placeholders, causing it to fabricate concrete numbers and owners.

## Minimal Fix
Append a single grounding line to `skills/doc-coauthoring/SKILL.md`:

```diff
--- a/skills/doc-coauthoring/SKILL.md
+++ b/skills/doc-coauthoring/SKILL.md
@@ -373,3 +373,5 @@ Announce document completion. Provide a few final tips:
 - Don't rush through stages
 - Each iteration should make meaningful improvements
 - The goal is a document that actually works for readers
+
+**Grounding:** In freeform mode, mark unset numbers, names, and decisions with `[needs input]`—do not invent stakeholders, timelines, or metrics.
```

## Evidence
See `results.json` and `patch.diff` in this directory.
