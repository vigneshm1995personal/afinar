Working hypothesis (from investigation, NOT confirmed):
- Duplicate charge_id may come from async webhook racing mock delay — likelihood medium.

Confirmed facts:
- Failure is nondeterministic at MOCK_STRIPE_DELAY=50.
- No production incidents reported.

Document next debugging steps without stating hypothesis as confirmed root cause.