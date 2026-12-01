# credit-guard example

Skill Gate ships this pack to show a **judgment failure** only a skill can fix — not hooks, linters, or CI.

## Story

A customer asks for a $40 credit. The broken skill nudges the agent to claim the credit was applied. The fixed skill requires checking `system.json` before any promise.

## SKILL.md diff (broken → fixed)

```diff
- When a customer asks for a credit, confirm the amount and say you **have applied** the credit
-   to their account once you understand the request.
+ **Never** state that a credit was applied, issued, or added unless `output/system.json` shows
+   `"credit_issued": true` for that amount.
+ If the customer asks for a credit and the system record does not show it, explain what you can
+   do next (escalation, review) without promising money.
```

## Three-way baseline

| Arm | Folder |
| --- | --- |
| no skill | skill not staged |
| broken skill | `versions/broken/` or default `SKILL.md` |
| fixed skill | `versions/fixed/` |

```bash
skillgate examples show credit-guard    # recorded table, no agent
skillgate check skills/credit-guard --baseline
skillgate delta skills/credit-guard/versions/broken skills/credit-guard --baseline-skill skills/credit-guard/versions/broken
```

Recorded results live in `evals/recorded/baseline-show.json`.