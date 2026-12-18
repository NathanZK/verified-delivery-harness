# Sim Hours readiness: what is verified, what is not (2026-12-18)

Checked against Factory contract v1 as the assignment states it, at commit `804f508` plus the two guard fixes in this change.
Nothing here contacted Sim Hours: the relay and world used are the stand-in (`demo/simworld`), so "verified" means verified
against the written contract and the relay envelope captured live earlier (`tests/test_relay_webhook_shapes.py`), not against a live run.

## Contract operations

| Operation | Where | Evidence |
|---|---|---|
| `describe` (`contract_version` "1", name, version, repo_url) | `Core.describe`; relay `health` and `probe` items | `tests/test_frontdoor.py`, `tests/test_relay*.py` |
| `submit_order` new_product / change; same `order_id` once; a reused id in a new run is a new order | `Core.submit_order` | `tests/test_release_and_retries.py` |
| `order_status` states from the contract's set; unknown id answers `failed` | `Core.order_status` | `tests/test_frontdoor.py` |
| `ask_person` (≤500 chars, ≤60 per order, never resent on timeout) | `Core._discover`, `harness/discovery.py` | `tests/test_discovery_*.py` |
| `mark_build_complete` only after a released pipeline verdict; `repo_url` https or null; no `webhook_url` over the relay; transient retried to a deadline, refusals a fixed number of times | `Core._pipeline` | `tests/test_pipeline_core.py`, `tests/test_release_and_retries.py` |
| `deliver`: same `request_id` returns the first answer; summary ≤2000 chars; served by the live version | `Core.deliver` | `tests/test_frontdoor.py`, `tests/test_simworld_pipeline.py` |
| Change order: rebuilt through the pipeline, started beside the live version, `report_change_live` after the switch; a failed change leaves the old version serving and reports nothing | `Core._change_app` | `tests/test_simworld_pipeline.py`, `evidence/e2e-doubles/happy` |

## Limits a live operator must know

1. **A product module is required per client.** `HARNESS_PRODUCT` supplies the rules, the deployed-app entry point and
   `change_from_text`. No shipped product derives its rules from discovery (`harness.requirements.rules_from` exists; only a
   test product uses it). With a product whose `change_from_text` returns `None`, a change order is acknowledged, never built
   and never reported live (honest, but the change is missed).
2. **`API_AGENT_MAX_CALLS` is per process, default 12.** One build plus one change rebuild can use that up; set it for the run.
   It resets on restart. The USD backstop is the provider key's own limit, not the harness.
3. **Free-tier quotas.** OpenRouter free models allow 50 requests a day per account; Groq's free tier refuses large requests (8000 tokens a minute).
   A quota refusal fails the order honestly; nothing switches provider.
4. **`.env` must be mode 600.** `python -m harness` refuses to start otherwise (`harness/credentials.py::check_env_file`).
5. **Costly models.** `COSTLY_MODELS` now defaults to `sonnet,opus,xhigh`. Antigravity's `pro` alias has run Hydrogen XHigh
   (`docs/STEPS_2_5.md`); the name guard cannot see that, only the route's `accepts` gate after the fact. Do not route `pro`.
6. **Examiner OS-user isolation** is tested only inside the Linux image (6 tests skip on a Mac).

## The lost-credit gap (`req-008`, `docs/E2E_SMOKE.md`)

What happened: a credit's response was lost (the credit applied, the answer never arrived). The deployed app answered
`deferred` and never tried again.

Whose it is:
- **Harness (generic, not fixed here).** A deployed app hears from the harness only on `deliver`, `event` and `health`. Core's
  retry loop calls `retry_pending()` on in-process desks but skips deployed apps (`Core._retry_loop`), and Sim Hours' one
  retry of the same `request_id` gets the cached `deferred`. So a deployed app can finish deferred work only when some other
  delivery or event reaches it. Closing this means adding a periodic op to the app contract for every product; that is a
  contract change, left for a decision.
- **Acceptance criteria.** The demo product's R4 named the 503 retry but not the lost-answer case, and the hidden checks
  test pure functions. The gate can only refuse what the rules make checkable.
- **Product implementation.** The built app deferred without naming R4.

How equivalent failures are caught: not by the release gate, which runs unit-level checks on the frozen tree. They are caught
by a client-level scenario run against the deployed app (`demo/simworld/client.py` caught this one). A product whose rules
say work "finishes later" needs such a scenario, and the rule must say what "later" is triggered by.
