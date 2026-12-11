Active incident only (rest of shift is quiet):

- INC-778: auth-service error rate 4.2% since 2026-12-10 02:10 UTC (baseline <0.5%).
- Mitigation attempted: scaled auth-service 6→10 pods at 02:25 UTC — errors still 3.8%.
- Root cause: not confirmed. Two theories: (1) bad config rollout auth v4.1.3, (2) upstream IdP latency.
- Customer impact: login failures for ~2% of attempts per status page.

Write the shift handoff document using only what is above for the active incident section.