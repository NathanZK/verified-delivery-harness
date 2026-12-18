# simworld run, PIPELINE off

The real harness (`python -m harness`, `TRANSPORT=relay`, `PIPELINE=0`, `HARNESS_PRODUCT=demo.simworld.product:CreditDeskProduct`) served the
credit-desk scenario of `demo/simworld/` over TLS and the real MCP relay path. The simulated client drove it through `client_call` on the stand-in
relay; the harness polled, acked, handled and replied; its desk called the stand-in world's live copy with the app token.

## What ran

- Date 2026-12-18, from a CLEAN working tree. The `demo/` tree that ran is `4792a2b342820595996d1f519f7036089cdbf612` (`git rev-parse HEAD:demo`; the
  commit that holds this evidence has the same `demo/` tree, verify with that command). The parent commit is `abf817c`. The commit SHA the harness wrote
  into `RELEASES.md` is that of the clean working-tree HEAD at run time, before the commit was amended to add this directory, so it no longer exists
  and is not cited here; the tree hash is the identity of the code.
- World started with `--reoffer-s 0.4 --drop-first-ack-for deliver:acct-503`; harness env as in `demo/simworld/README.md`; Python 3.12.14, `mcp` 1.30.0,
  `httpx` 0.28.1 (the repository's `.venv`). The harness trusted the local CA through `SSL_CERT_FILE`; no verification was disabled.
- Limits: a stand-in world, not Sim Hours. No model, no GitHub, `PIPELINE` off, so the desk is the in-process `make_desk`, not a built app. Persona
  answers are scripted synthetic test data (this run never asked a person: `DISCOVERY` is off).

## Files

| File | What it is |
|---|---|
| `client_summary.json` | the simulated client's result: every delivery with expected and actual, observations, the world's final state; `"ok": true`, no reasons |
| `calls.jsonl` | every call the stand-in world received (relay and world side): token kind, args, result, notes; token and secret values redacted |
| `deliveries/run-*.jsonl` | the harness's per-delivery evidence (14 deliveries + 2 background retries), now listing each delivery's world calls |
| `RELEASES.md`, `mold-credit.md` | the harness's release log (1.0.0, then 2.0.0 by the version schedule) and the mold it wrote |
| `diag.txt` | `python scripts/diag.py <db>`: relay shapes and tool schemas, `webhook.unknown_type`, the 22 relay messages (all `replied`), both orders `live` |

## Outcome

Both orders went live (1.0.0; the change order as 2.0.0, effective from its own `virtual_now`, 2026-12-14T09:11:00Z). The expected result of every row held.

| request_id | account | amount | expected | got | served by | credits made |
|---|---|---|---|---|---|---|
| req-001 | acct-1 | 1000 | handled R1 | handled | 1.0.0 | 1 |
| req-002 | acct-1 | 5000 | handled R1 | handled | 1.0.0 | 1 |
| req-003 | acct-1 | 5001 | rejected R2 | rejected | 1.0.0 | 0 |
| req-004 | acct-503 | 2500 | handled R1 (503 first) | handled | 1.0.0 | 1 |
| req-005 | acct-frozen | 1000 | rejected R3 | rejected | 1.0.0 | 0 |
| req-006 | acct-404 | 1000 | rejected R3 | rejected | 1.0.0 | 0 |
| req-001 again | acct-1 | 1000 | the first answer | identical to the first answer | 1.0.0 | no more |
| req-007 | acct-1 | 3000 | handled R1 | handled | 1.0.0 | 1 |
| req-008 | acct-lost | 1200 | deferred (response lost) | deferred, after 30.3 s | 1.0.0 | 1 |
| req-101 | acct-1 | 2000 | handled R1 | handled | 2.0.0 | 1 |
| req-102 | acct-1 | 3000 | rejected R2 | rejected | 2.0.0 | 0 |
| req-103 | acct-503 | 1500 | handled R1 | handled | 2.0.0 | 1 |
| req-201 (req-001 under a new id) | acct-1 | 1000 | handled R1 | handled | 2.0.0 | 1 |
| req-202 (req-007 under a new id) | acct-1 | 3000 | rejected R2 | rejected | 2.0.0 | 0 |
| req-301 | acct-temp | 800 | observation only, see below | deferred | 2.0.0 | 0 |

- Exactly one credit per credited request id, counted by the full key `credit:<request_id>` (8 credits); no key credited twice. Final live balances:
  acct-1 22000, acct-503 14000, acct-frozen 10000, acct-lost 11200, acct-temp 10000. The practice copy was never credited.
- `replayed_keys` in the live copy is exactly 1, and it is the deliberate one (req-008, below). The script fails on any other replay.
- Post-change decisions follow the 2000 limit and are served by 2.0.0. The world recorded the build for the order at 1.0.0 and `report_change_live` only for the
  change order at 2.0.0; `mark_build_complete` reached the world once.

## Relay rules, exercised end to end

- The first ack of the first `deliver` item for acct-503 (req-004) was lost by the world. The item was offered again after 0.4 s with the same
  `message_id` (delivery 2) while the harness was still inside its 0.5 s 503 retry. The harness produced ONE reply (`reply_calls` 1) and ONE credit.
- `submit_order` resent with the same `order_id`: answered `accepted` with the same `product_id`; still one order, one `mark_build_complete`.
- A `client_webhook` item (`approval.decided`) was answered `{"ok": true}`; the harness recorded `webhook.unknown_type` (no handler in this product) and did not crash.

## The 503 (req-004) and a defect found in this directory's first run

The first version of this evidence showed three `accounts_credit` calls for `credit:req-004` (a 503, a success 220 ms later, then a replay). The cause
was in the demo desk, not the harness: `Core._retry_loop` calls `desk.retry_pending()` from its own thread every few seconds, by design, and the desk
resent a step whose delivery was still inside its first call. `CreditDesk` now keeps an in-flight set so a step being worked on is never sent twice
(tested). In this run req-004 has exactly two calls: the 503 and the success with the same key, 0.5 s later (`calls.jsonl`).

## Uncertain path (req-008, acct-lost)

The world applied the credit, then never completed the response. The harness's world call timed out after its 30 s (`mcp_transport(timeout=30)`),
which it correctly treats as ambiguous for a mutation (`Uncertain`): the desk left the step SENT and the delivery was answered `deferred` after 30.3 s
(honest: not confirmed). About 1 s later `retry_pending` resent the same key `credit:req-008`; the world answered the first result with `replayed: true`
and moved nothing again. One credit in the world, step DONE. Note: the stored answer for that request id stays `deferred`; a later duplicate of req-008
would be answered `deferred`, although the credit has since been confirmed.

## Observed harness behaviour: a refusal that says "temporarily" (req-301, acct-temp)

The world refused the credit with code `account_on_hold` and message "account temporarily frozen" (an `ok: false` envelope: a definite refusal, nothing
moved; the contract says a refusal is final, so the expected answer is `rejected`). The harness answered `deferred`, not `rejected`:

- `harness/world.py` `_is_503()` matches the substring "temporar" in the refusal text, so `unwrap()` raises `Unavailable` instead of `Refused`.
- `WorldPair.call` then retried the credit with the same key (5 attempts in about 8 s with 0.5, 1, 2, 4 s backoff; `world_attempts_at_answer` 5), the desk
  received a `Transient` and deferred the request, and `Core._retry_loop` then kept re-sending it (10 attempts 8 s later, unbounded in this run,
  still going when the run was stopped). No credit was ever made.
- Not patched (the task forbids changing `harness/`). The script records this under `observed_temporarily_refusal` and does not fail on it.

Also unchanged by design: `view`, discovery and personas were not exercised (`DISCOVERY` off).
