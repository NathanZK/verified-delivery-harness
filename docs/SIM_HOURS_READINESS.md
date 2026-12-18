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

1. **Product for a client the repository has never seen: `harness.product:DiscoveredProduct`.** Its acceptance criteria are
   the frozen discovery record only (`harness.requirements.rules_from`); no usable record means the build is refused, never
   guessed. Every non-empty change order is rebuilt, including the live contract check's ("From now on, post every refund in
   #approvals too.", which the Halden product left unbuilt). It needs `PIPELINE=1` and `DISCOVERY=1`; the harness refuses to
   start it without the pipeline. The builder now gets the world's service tools and input schemas from the practice copy
   (`Core._service_tools`), because the Halden live run failed on argument names the builder had guessed.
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

## Live-backed versus stand-in only (rechecked 2026-12-18)

Live-backed: the relay key authenticates and the relay's own tool schemas (`endpoint_inbox_next` `wait_s`; `endpoint_inbox_ack`
`message_id`; `endpoint_reply` `message_id`, `output` object, `error`) match `RelayRunner.record_tools` (read-only `tools/list`).
The relay item envelope and `submit_order` arguments were captured on 2026-12-15/16 and match `parse_item`. The world's
service-tool schemas are checked against what the app sends by the practice-check schema guard (it caught Halden's mismatch).

Stand-in only: the shapes of `mark_build_complete` and `report_change_live` answers, `deliver` payloads for a new client, webhook
items for its events, and anything about Friday's client. These are first seen in the live run; read `scripts/diag.py` after it.

## Operator steps for a live run (each needs the owner's go-ahead)

Settings, beside the keys in `.env` (mode 600): `TRANSPORT=relay`, `SIMHOURS_RELAY_URL=https://simhours.10academy.org/api/mcp/relay`,
`HARNESS_PRODUCT=harness.product:DiscoveredProduct`, `PIPELINE=1`, `DISCOVERY=1`, `DISCOVERY_MODEL_SOURCE=api`, `HARNESS_ROUTES`
(builders and checks on different models, each with `accepts`), `HARNESS_GITHUB_LOGIN=verified-delivery-bot-dev`, the bot token from
the keychain item `vdh-github-bot`, `HARNESS_ALLOW_GITHUB_WRITES=1`, `HARNESS_CHECKS_REPO=verified-delivery-bot-dev/vdh-hidden-checks`,
`BUDGET_SECONDS`, `BUDGET_AGENT_RUNS`, `API_AGENT_MAX_CALLS`, and `HARNESS_WORKDIR` outside any checkout. Then follow
`docs/LIVE_RUNBOOK.md`: start, Check health, Check contract, then the scenario run.
