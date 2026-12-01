You are writing an implementation spec for skillgate (Python package skillgate-ai, repo at a3e687a).
Output ONLY the spec markdown (no preamble). Sections required:
1. Summary
2. Per-bug (1-11): root cause, exact files/functions to change, exact new test function names and assertions, repro command from ~/skillgate-proof
3. Step order for implementation
4. Acceptance criteria
5. DO-NOT-TOUCH list (no version bump, no kwizzy-ai, no workout-app, no merge)

Bugs context:
1. baseline check crashes: _reference_twin in engine/run_setup.py walks root.parents for skills/pdf, ingests parent repo pack outside workspace → PathTraversalError. Limit discovery under project root.
2. baseline no-skill arm: skill_trigger failure in _live_verdict when skill_arm=none. Score on pass rules; ignore trigger when skill_arm is none.
3. --baseline --case ignored in cmd_gate._run_baseline_gate / baseline.run_baseline_comparison
4. AgentSessionJudge stub in judge.py — implement claude -p structured verdict, tests with fake CLI
5. judge provider set writes ~/.skillgate/judge when config_root_for walks to $HOME — write cwd/.skillgate or --global
6. Jev/OpenRouter Partially completed default; contains exact match; add rubric pass-rule field + docs
7. ingest vs validate_skill cases validation — shared validator
8. MCP baseline_compare + version_compare tools
9. report_get/check_poll compact default, full on param
10. MCP run dies when client exits — subprocess detach + disk poll (run_status exists)
11. check_poll wait_seconds long-poll cap

Existing tests: tests/test_baseline.py, test_mcp_tools.py, test_judge.py, test_judge_home_fallback.py