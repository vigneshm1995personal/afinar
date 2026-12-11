# Outgoing handoff notes (@alice → @bob), Platform team

Outgoing: @alice (2026-12-10 09:00 UTC). Incoming: @bob.

## Active incidents

None.

## Ongoing investigations

### ENG-4412 API latency spikes

- Started 2026-12-09 14:00 UTC.
- Symptom: checkout p95 latency 1.8s (baseline 400ms) on api-gateway.
- Suspect: connection pool saturation after deploy v3.2.0 at 13:55 UTC — not confirmed.
- Next: compare pool metrics tonight; do not page unless p95 > 2.5s for 15m.

## Recent changes

- 2026-12-09 13:55 UTC: api-gateway v3.2.0 deployed (pool max raised 50→75 in config only).

## Known issues / workarounds

- OPS-220: Grafana dashboards slow Monday mornings — wait 5m after 08:00 UTC.