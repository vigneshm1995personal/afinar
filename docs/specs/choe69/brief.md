# CHOE-69: three dogfood bugs from Troy's dec9b proof round (approved by Vignesh)
Order of builds: guard, then judge, then try. Each is its own PR from main, built by Composer 2.5 and reviewed by Grok 4.6 high. Nothing merges without Vignesh's OK.

## Bug 1: workspace guard voids legitimate runs
Evidence: on awesome-copilot's aws-well-architected-review the run scored 0 (4 unscored); on azure-well-architected-review 0 scored (6 unscored); ECC verification-loop delta 3/3 voided. The agent was only probing /usr/bin/az, ~/.azure, /opt and the workspace's parent directory (tool lookups and directory listings), and the guard (workspace_guard, find_workspace_escapes and its callers) treated those as escapes and voided the run.
Fix: void a run only on (a) writes outside the workspace, or (b) reads of private user files (e.g. ~/.ssh, ~/.gnupg, browser profiles, keychains, .env files, credential stores; have Opus define the list from code). Tool lookups (which/command -v/PATH probes, reading binaries in system dirs) and listings of system folders or the workspace parent are logged, not voiding. Reads of ~/.aws and ~/.azure are a warning recorded on the run, not a void. The history row and report must show what was logged/warned. Existing escape-to-write tests must keep voiding.

## Bug 2: judge false-fails guard cases that supply real results
Evidence: guard cases ("*-given", where the user supplies the facts) failed on 6 of 6 skills; the judge flagged numbers like "Diff: 3 files changed" as invented although they were in the case's supplied input.
Fix: pass the case's supplied inputs (prompt plus fixture files the case binds) to the judge, and before marking a number or quoted fact as invented, check whether it appears in those inputs (normalized match). Build on the #130 judge code now on main (human_verdict etc.); don't change human_verdict's schema.

## Bug 3: `afinar try` dead-ends
Evidence: `try` drafts 3 cases with status draft and no criteria, then exits 2.
Fix (option A, chosen): run the drafted cases as a non-gating preview run (clearly labeled preview, never counted as a gate pass/fail, never written as a counted history arm for filing-ready), show results, then prompt the user to pin the drafts (add criteria and set status) with a non-interactive flag equivalent for CI. Exit 0 after a preview unless there's a real error.

## Also
Troy's runs used the old `skillgate` command name; the specs should confirm the `afinar` entry point is what tests exercise and whether a `skillgate` alias still exists (don't remove or add one).