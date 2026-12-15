# Plan: Halden interim (issue 001)

- [x] Webhook verification (AUTH-1..5) — `tests/test_webhooks.py`
- [x] Policy v1/v2, E1-E10 and boundaries (POL) — `tests/test_policy.py`
- [x] Store, run scoping, write-ahead steps, policy schedule, durable events — `tests/test_store.py`
- [x] World client, tokens by tool and copy, 503 handling (ORD-7, MONEY-5) — `tests/test_world.py`
- [x] Reader, adapters, desk workflows incl. recovery and approvals — `tests/test_reader.py`, `tests/test_desk.py` (every desk test runs against a world that honours and one that ignores idempotency keys)
- [x] Front door, pipeline, deliver, webhooks, change order — `tests/test_frontdoor.py`
- [x] Reuse boundary and secrets hygiene — `tests/test_boundaries.py`
- [x] Opus implementation review applied: recovery of SENT steps, executors, approval persistence, run scoping, order resume, change retries — `tests/test_review_fixes.py`, `tests/test_resilience.py`
- [ ] Real traffic: contract check, then the run (owner-driven)
