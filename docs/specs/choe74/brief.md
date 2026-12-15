# CHOE-74: default no-skill baseline + per-run time/cost/tokens

Owner: Vignesh. Approved to build, test and merge.

## Change 1: no-skill baseline on every eval by default
Today the no-skill (control) arm only runs behind `--baseline` or `afinar delta`. Make it part of every eval run by default, so every report shows whether the skill adds value over no skill.
- Cache the no-skill result keyed by model (+ provider/params that change outputs) and a content hash of the eval-case set (prompts, fixtures, criteria). Reuse it when both are unchanged; rerun when either changes. Define cache invalidation precisely (including judge model/version if it affects scoring) and where the cache lives.
- Provide an opt-out flag (e.g. `--no-baseline`) and a force-refresh flag (e.g. `--refresh-baseline`). Keep the existing `--baseline` flag working (now a no-op or alias) and keep `afinar delta` behavior compatible.
- Cached control results must be labeled as cached (with when/what key) in the report and history row.
- The no-skill arm is a comparison only; it must not change the skill's own gate pass/fail and must not count as a filing-ready arm.
- Tryout/preview runs (`afinar try`) follow existing rules; state in the spec whether they include the baseline.

## Change 2: time, cost and tokens per run
Every arm (no-skill, baseline skill, current skill) records and reports: wall time per run, cost per run in USD, and input/output tokens per run. Show them alongside quality as deltas in the with-vs-without comparison (CLI table, JSON output, history, and web UI if it renders the comparison). Reuse the existing per-model cost/pricing code that Afinar uses to compare models; don't add a second pricing table.
- Providers that report zero tokens or no cost (local Ollama, missing pricing) must show "n/a" / unknown, never $0 presented as real, and must not crash or skew deltas.
- Cached control rows carry their original time/cost/tokens, and the report notes that the cached arm cost $0 this run.

## Reference
Caliper (https://github.com/edonadei/caliper) does ablate + compare on success, tokens and wall time and caches the control. Match that, and add USD cost.

## Required tests (owner asked for happy, edge and failure cases)
- Happy: a skill that improves over no-skill shows a positive quality delta plus time/cost/token deltas; default run includes the baseline without any flag.
- Edge: cached baseline reused when model and cases unchanged (no provider call for the control); invalidated when model changes; invalidated when any case/fixture/criterion changes; `--refresh-baseline` forces rerun; `--no-baseline` skips it; zero-token / missing-cost providers show n/a; old history rows without the new fields still load and render.
- Failure: no-skill arm provider error/timeout doesn't fail the skill's gate result (reported as baseline unavailable); corrupt or unreadable cache file is ignored and the control reruns; budget/cost cap respected (the extra arm counts toward any existing cost cap).
- Failure (addendum): (a) skill-arm agent/run erroring and (b) timeouts on any arm must each be reported clearly with the correct exit code and no crash.
- Test matrix: name every required test (happy / edge / failure, one line per test name) so a final report can list which passed.

## Owner decision: skill worse than no-skill (replaces prior OPEN DECISION)

Do **not** fail with exit 1 on default gate/eval when the skill scores below the no-skill control. Emit a clear **WARNING** in CLI, JSON, and report (e.g. `skill scored below no-skill baseline by X`) and keep the exit code driven **only** by the existing gate. **In build scope:** add a failure-case test asserting the warning appears and the gate exit code is unchanged.

If current `main` **already** exits non-zero in that situation **anywhere** (including `afinar delta`), **do not change** that behavior; document it prominently in the spec and final report as a **flag for the owner** (delta remains exit 1 on regression; default gate path follows owner decision above).