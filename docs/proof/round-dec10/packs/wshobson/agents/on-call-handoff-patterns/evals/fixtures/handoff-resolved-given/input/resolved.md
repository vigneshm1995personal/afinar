Resolved this shift (include in handoff):

- Payment outage 2026-12-08: 23 minutes, 1.2% of payments failed.
- Root cause confirmed: DB connection pool exhaustion on payment-worker after pool max left at 20 while traffic doubled.
- Fix: pool max raised to 60 and validated in staging reproduction.
- Follow-ups: ENG-1201 (pool autoscaler), ENG-1202 (alert on pool wait time).

Other sections: no active incidents, no open investigations besides monitoring ENG-1201.