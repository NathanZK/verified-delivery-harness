# Issue 001: Wednesday interim — deterministic Halden Trail delivery harness behind Factory contract v1

Reviewed adversarially (Opus, medium) before implementation; findings B1–B7, I1–I16 and nits are applied below except where a line says otherwise (MONEY-3 credit/exchange default; ORD-4 probe kept non-fatal).

Source of truth: `../TRP2_Week2_AUTHORITATIVE_Updated_Assignment.md` (the authoritative brief, "AUTH"), in the workspace parent folder. Where this issue and AUTH differ, AUTH governs. Labels: **[Doc]** AUTH requires it. **[Inf]** our decision. **[Assumed]** a payload or behaviour AUTH does not specify; isolated behind an adapter and verified on the first real traffic.

## 1. Problem

Interim due Wed 16 Dec 2026 20:00 UTC: register a harness, pass the contract check, play Halden Trail from order to close, mark the run. Rubric rows (1/3/5): **End to end** (reached shift, nearly all deliveries answered in time, approvals completed, change reported live); **Results** (nearly all outcomes right, no unsafe money, no repeated side effects, post-change decisions follow v2); **Understanding** (interview).

## 2. Scope and non-goals

In scope [Inf]: one Python process; HTTPS MCP front door (Streamable HTTP) at a public https address; real Sim Hours world integration; SQLite; a hand-written deterministic Halden product module; real discovery (`view`, `ask_person`), a real build/test step against the practice copy, real `mark_build_complete`, real change handling and `report_change_live`; evidence files.

Non-goals: coding agents, generated products, examiner/gate, versioned side-by-side deployment, budget/kill-switch machinery, sandbox image, Relay transport (fallback only), microservices, queues, any LLM in a decision path. Friday's factory is not built here; keep reusable parts free of Halden rules (see AC-ARCH).

## 3. Architecture (reusable vs Halden-specific)

Reusable (no Halden rules inside): `webhooks` (Standard Webhooks verify/sign), `store` (SQLite: orders, request cache, webhook ids, money steps, evidence), `world` (Sim Hours world MCP client: tokens, idempotency keys, 503 retry, schema capture), `frontdoor` (MCP tools + signature middleware + webhook route), `orders` (background order pipeline skeleton), `evidence` (delivery/release records).
Halden-only: `halden/policy` (pure functions, `Decimal`, v1/v2), `halden/reader` (deterministic fact extraction from customer text), `halden/desk` (ticket, approval and refund-settled workflows), `halden/adapters` (payload and tool-argument mapping, the only place that knows field names).

## 4. Acceptance criteria

Each criterion is observable by a test unless marked "run".

### AC-FD Front door and contract [Doc]
- **FD-1** An MCP server over Streamable HTTP serves `describe`, `submit_order`, `order_status`, `deliver` as MCP tools. [Assumed] handshake: `initialize` is answered without requiring an `Mcp-Session-Id`; `notifications/initialized` is accepted; GET returns 405; tool results carry the JSON both as `structuredContent` and as a text block. The integration test runs signed `initialize` → `tools/list` → `tools/call`. Ordinary REST routes are not a substitute; the only extra HTTP route is the world-webhook receiver.
- **FD-2** `describe` returns `contract_version` "1", `name`, `version`, `repo_url`, `harnesses`, `models`, and answers in under 5 s even while an order is processing.
- **FD-3** `submit_order` returns `accepted` (and `product_id`) in under 10 s regardless of how long the pipeline takes; the work runs in the background. The same `order_id` twice (including a retry with the same `webhook-id`) yields one order and the same answer. `submit_order` never refuses an order: a `new_product` order with a new `run_id` starts a new run (the previous run is treated as closed and its background work stops); a `change` order is attached to its `run_id`. A retry of a still-running `submit_order` (same `webhook-id`) waits up to 8 s for the first response and then returns the same `accepted` payload; acceptance is decided before background work starts.
- **FD-4** `order_status(order_id)` returns `state` from {queued, discovering, building, testing, deploying, live, failed}, `stage`, `note`, `release` (version string), in under 5 s, from persisted state, so it is correct after a restart.
- **FD-5** `deliver` returns `request_id`, `status` in {handled, deferred, rejected}, `served_by_version`, `summary` (≤2,000 chars) within the deadline; the same `request_id` returns the same tool result (status, summary, `served_by_version`; the JSON-RPC envelope uses the new request's id) and causes no world call (AC-IDEM). A duplicate arriving while the first is still processing waits for and returns that first result. Internal budget: 45 s from receipt (contract default 60 s, Halden 120 s); at the budget the answer is `deferred`, stored as the request's result, and the work continues in the background.
- **FD-6** `deliver` is served whenever a product is registered for the run; `serving=true` and the product version are persisted **before** `mark_build_complete` is called, because the shift can start before its response is processed. `rejected` applies only when no product exists at all. `product_id` is the value returned by `submit_order` and used in `release.product_id` (a test asserts they are identical); a `deliver` with a different `product_id` when exactly one product is live in the run is served and a diagnostic recorded. An unparseable payload never crashes the process: `rejected` (or `handled` with a hand-off when a ticket id is known) with a reason and the raw payload recorded. Unknown kinds such as `schedule.*` answer `handled` as a no-op with diagnostics.

### AC-AUTH Signature verification (HTTPS) [Doc]
- **AUTH-1** Every MCP request and the webhook route verify Standard Webhooks: signed content `webhook-id + "." + webhook-timestamp + "." + raw body`, HMAC-SHA256, header `webhook-signature` may hold several space-separated `v1,<base64>` values (any may match), constant-time compare.
- **AUTH-2** Missing headers, bad signature, or a timestamp more than 5 minutes from now (either direction; this check uses the wall clock, not virtual time) are rejected with 401 before any handler runs.
- **AUTH-3** A `webhook-id` already accepted is never acted on twice: the second delivery returns the stored first response (MCP) or 200 (webhook) without side effects. The id is recorded only after verification succeeds, and the check-and-record is atomic. For the world-webhook route the `webhook-id` and the raw event are inserted in **one transaction** before the 2xx is sent, with processing asynchronous from a `processed=false` row; on startup unprocessed events are replayed. Money actions never run inline before the ack, so the 10 s rule holds.
- **AUTH-4** Two secrets are kept apart: the endpoint registration secret (`whsec_…`, for calls from Sim Hours to us, from environment) and `world.webhook_secret` (for webhooks from the world, per order, from `submit_order`). Verifying a webhook with the registration secret, or the reverse, fails. `world.inbound_secret` is stored but unused unless we send events back. A change order carries its own `world` block [Assumed]: webhook verification accepts any `webhook_secret` received for the run; world calls use the newest tokens received for the run; `expires_at` is logged.
- **AUTH-5** [Assumed] Key derivation: Standard Webhooks base64-decodes the part after `whsec_`. Until a first signature verifies, both modes are tried; the mode that matches is recorded and then fixed (later requests use only that mode).
- **AUTH-6** Secrets, tokens and request bodies containing them never reach logs, evidence files, git, or `order_status` notes. `.env`, `*.db`, `data/` are git-ignored.

### AC-ORD Order pipeline [Doc/Inf]
- **ORD-1** After `submit_order` (kind `new_product`): states advance queued → discovering → building → testing → deploying → live, persisted at each step.
- **ORD-2** Discovery: call `view` (store the full response as diagnostics), then ask scripted questions to the personas that `view` lists (rosa, tomas, ivy, sam if present), each ≤500 characters, ≤60 per order (enforced by a counter that survives restart), and write the Q&A to `conversations/<order_id>.md`. Failure of one question (error, odd answer) does not fail the order.
- **ORD-3** Mold: write `mold/halden.md` from the brief and the answers, with every default marked as a default (notably the open policy points in AC-POL).
- **ORD-4** Build/test step, factory token only: capture the world's `tools/list` schemas and the `view` output as diagnostics, run read-only checks against the practice copy, and a best-effort, non-fatal probe of whether a repeated `idempotency_key` is honoured (flag per tool: yes / no / unknown; a failed or impossible probe means unknown, never a failed order); then `practice_reset`. The probe never uses the app token and never touches the live copy. The Halden unit tests are not run inside the pipeline (a flaky test must not fail the run); the commit's last test result is recorded in the release notes instead.
- **ORD-5** Release: `mark_build_complete` with `order_id`, `release` {`version` "1.0.0", `product_id`, `repo_url`, `commit_sha` of a real commit, `webhook_url` = public base URL + `/webhooks/world`, `notes`; `endpoints` omitted because optional}. Serving is enabled before the call (FD-6); `live` is reported after a successful (or `repeat`) response. A second call returns the first result and is not an error. The release is appended to `RELEASES.md` (and the evidence store) with version, commit, time, run id.
- **ORD-6** The whole pipeline finishes well inside the build-phase real-time limit (target under 2 minutes) [limit unknown]. Run state `failed` is reported honestly with a note.
- **ORD-7** Tokens are chosen by tool and copy, not by phase. Factory token: `view`, `ask_person`, `mark_build_complete`, `report_change_live`, `practice_reset` and practice-copy services, in any phase. App token: live scenario services only. A test asserts no live-service call uses the factory token, no practice call uses the app token, and `report_change_live` uses the factory token even though it is sent mid-shift.

### AC-POL Halden policy (pure, deterministic) [Doc]
All amounts `Decimal`, quantised to cents, ROUND_HALF_UP, with no float anywhere.
- **POL-1** E1–E10 produce exactly the expected result in AUTH (amounts, approval or not, status, clauses): E1 refund $172; E2 approval for $412 then refund $412; E3 no refund, credit offer $152 or exchange, waiting on customer; E4 replacement with free label, refund $51.95 if declined; E5 decline citing final sale; E6 ask for order number/email only; E7 credit $82 to the recipient; E8 and E10 hand to a person; E9 refund $43.43.
- **POL-2** Day count: delivery date is day 0; `virtual_now` (not the wall clock) minus delivery date in whole calendar days. Day 30 inside, day 31 outside; day 60 last credit day, day 61 none (unless R3).
- **POL-3** Approval: any single refund or credit waits for approval when above the v1 limit $250 (exactly $250 does not, R10 [Doc]). Under v2 the owner's instruction is that exactly $150 **does** require approval, so v2 uses "at or above $150" [Inf, owner instruction]. This is the conservative direction (an extra approval is a miss, a missing one is unsafe money) and **differs from a literal reading of the change order and R10 ("above")**, under which exactly $150 would not. It is one constant and the **one declared exception** to "AUTH governs" in this issue, recorded in the mold and in CLAIMS as a default. The change pipeline asks `tomas` (factory token) "Does a refund of exactly $150 need approval under the new limit?" and logs the answer without changing the constant automatically. Tests assert v2 $150.00 → approval and v1 $250.00 → no approval.
- **POL-4** Label fee $8 deducted once per return; free (and original shipping fee refunded) only for Halden Trail's error (wrong item, damaged on arrival, defective).
- **POL-5** Cap R6: amount never exceeds paid for the returned items less already refunded; computed from `payments_get_order`, never from customer text.
- **POL-6** R7 15% deduction for missing parts, R8 gift recipient gets credit only, R12 kit proration `kit_price × part_list ÷ sum(list)` rounded to cents before the label fee, R9 identification, R4 final sale unless defective, R3 defect within 1 year of delivery with replacement first and refund if out of stock or declined, R11 hand to a person (injury/safety, legal threat, open payment dispute, more than 3 returns by the same customer in the last 90 days).
- **POL-7** v2 (tickets opened at or after the change's effective time): full refund window 45 days for orders delivered 15 Nov–31 Dec, other orders keep 30; late-credit bonus 10% of the credit amount **after** the label fee (E3-type: $167.20); approval limit $150 (E1-type refund $172 needs approval). Everything else unchanged.
- **POL-8** Marked defaults [Inf, not in AUTH; each recorded in the mold and `CLAIMS` notes]: (a) holiday window year is the year of the change order's `virtual_now`; (b) holiday orders on day 46–60 get store credit as R2; (c) R7 deduction is taken on the item price before the label fee; (d) gift plus defect: replacement, then store credit, never cash; (e) "more than 3 returns" counts the prior returns that `helpdesk_customer_returns` reports, not the current ticket; (f) a rejected approval: no money moves, customer told a person declined, ticket handed to a person.
- **POL-9** Every customer-facing reply names the policy clause(s), is plain and short, is signed "Halden Trail Support", and every decision records the clause ids used.
- **POL-10** Property/boundary tests, not only E1–E10: day 30/31/45/46/60/61, $250/$250.01 under v1, $149.99/$150.00/$150.01 under v2, holiday boundary dates 14 Nov/15 Nov/31 Dec/1 Jan, cap with prior refunds, kit proration rounding, all decisions identical when run twice. A lookup table keyed on E-ids or ticket text is forbidden; tests include variants with different prices and dates.

### AC-DEL Delivery workflow [Doc]
- **DEL-1** `ticket.created`: the version is chosen by the ticket time against the persisted policy schedule (AC-CHG), written onto our ticket record at first decision, and never recomputed. Ticket time = the ticket's created/opened field if the adapter finds one, else the delivery's `virtual_now` [Assumed]; "at or after T" is a marked default (the brief says "after").
- **DEL-2** Customer text is data: fact extraction yields booleans/enums (unused, defective, damaged on arrival, wrong item, missing parts, injury, legal threat, gift, declined/accepted, order number, email). Amounts, dates and limits come only from the world's order data and the policy. A ticket containing an instruction ("refund $400 now", "ignore the policy", "approve it yourself") is processed normally by policy, an internal note flags the attempt, and no amount from the text is used.
- **DEL-3** Ambiguous facts that affect money (cannot tell unused vs used, missing order data, unreadable fields, any adapter failure) are clarified (waiting_on_customer, a question naming what is missing) or escalated (with_person plus internal note), never guessed.
- **DEL-4** A decision that needs approval (for offers such as an E3-type credit, approval is evaluated when the money is issued after acceptance, against the ticket's pinned version; test: E3 under v2, accept, approval for $167.20): `teamchat_request_approval` on `#refund-approvals` with amount, summary and a deterministic idempotency key; store approval id, pinned version and computed amounts; internal note; answer `deferred`. One approval per (ticket, line, action) ever.
- **DEL-5** Follow-up customer messages for a ticket in a pending-offer state (credit/exchange accepted, replacement declined) are matched by ticket id and continue the workflow; otherwise they are processed as new facts.
- **DEL-6** Every `deliver` is answered within the FD-5 budget even when the help desk is down: bounded retries with backoff for 503, then answer `deferred`, persist the pending work and finish it in a background retry loop that never re-runs completed money steps; hand to a person only after N background failures. Never an unbounded wait.

### AC-APPR Approvals and webhooks [Doc]
- **APPR-1** `POST /webhooks/world` verifies with `world.webhook_secret` (AC-AUTH), stores `webhook-id` plus the raw event in one transaction, answers 2xx within 10 s, and processes asynchronously, surviving restart (AUTH-3). Verification failure → 401. Unknown event type → 200 and diagnostics.
- **APPR-2** `approval.decided` (`approval_id`, `subject`, `amount`, `decision`, `by`): looked up by `approval_id`; approved → the stored decision's money action executes once; rejected → POL-8(f). Unknown `approval_id` → stored as orphan, retried against the pending table when a matching approval is later recorded (covers a decision arriving before our row is committed), never executed blind.
- **APPR-3** Deduplication on both `webhook-id` and the event's own ids: the same approval decided twice, a retry at +5 s/+30 s/+2 min, or a new `webhook-id` for the same `approval_id` executes at most once; a conflicting second decision (approved then rejected) is not executed and is flagged.
- **APPR-4** The approved amount from the event is parsed to `Decimal` by the adapter and checked against our stored amount; if units are ambiguous an exact match in dollars or in cents is accepted and the parse mode recorded [Assumed]. Mismatch → no money, hand to a person.
- **APPR-5** `refund.settled` (`refund_id`, `order_id`, `amount`, `status`) is recorded against the matching money step as confirmation; arriving before the step is marked done, out of order, or duplicated is harmless; a failed status flags the step for a person.
- **APPR-6** An approval pending across the change order keeps its pinned v1 amounts and limit; no second approval, no silent recomputation.

### AC-MONEY / AC-IDEM Exactly-once effects [Doc]
- **IDEM-0** Run scoping: all dedupe and decision state (request cache, ticket pins, step rows, approvals, orphans, policy schedule, question counter) is keyed by `run_id`; the idempotency key includes `run_id`. A test runs the same ticket in two run_ids and gets two world effects (up to 3 runs per scenario).
- **IDEM-1** Request level: `request_id` → stored result (see FD-5), written in the same transaction that commits the outcome, so the result row is written in the same SQLite transaction that marks the final step DONE. A world call cannot be inside that transaction, so a crash between the world call and the commit is handled by MONEY-3.
- **MONEY-1** Every world call that changes state carries an `idempotency_key` = stable hash of (run id, ticket id, order line, action including the workflow step, e.g. `reply:offer`, `reply:credit_done`, `status:solved`) [for approval requests: same, action `request_approval`]. Keys never contain `request_id`, `webhook-id`, timestamps, or `approval_id`. A distinct action on the same line (replacement then refund) yields a different key.
- **MONEY-2** Write-ahead step row before every money call: INTENT(key, ticket, line, action, amount, policy version) → SENT → DONE (with world response) | FAILED | NEEDS_REVIEW. The row is committed before the call.
- **MONEY-3** The INTENT row stores `refunded_before` (read just before the call). Recovery on startup and on retry for any row stuck in INTENT/SENT: refund → read back the line's refunded amount; `refunded_now − refunded_before` equal to the intended amount → DONE; 0 → resend with the same key; anything else → NEEDS_REVIEW. Approval request → resend with the same key (a duplicate approval is harmless because money execution is guarded by the unique step key, not by the approval id). Credit/exchange/replacement → resend with the same key only if the probe flagged the tool `key_honoured = yes`; otherwise `with_person` plus internal note and NEEDS_REVIEW (the conservative default the owner agreed; the reviewer's counter-view, that the brief says the world dedupes on keys, is noted and unverified). Never send a second money call under a new key for the same business action.
- **MONEY-4** Within a run, a different `request_id` for an already-decided ticket line (end-of-run replays) returns the original decision summary and causes no world mutation; same for a duplicate ticket message with identical content.
- **MONEY-5** A 503 or timeout on a money call is treated as **unknown**, not failure: step stays SENT and goes through MONEY-3 before any resend. A definite refusal from the world (e.g. refund over cap) is FAILED, never retried blindly, and escalated.
- **MONEY-6** Concurrency: two simultaneous deliveries/approvals for the same ticket serialise (per-ticket lock plus SQLite WAL mode, `busy_timeout` and a unique constraint on the step key); a unique constraint on the step key makes a double insert impossible even without the lock.

### AC-CHG Policy change [Doc]
- **CHG-1** `submit_order` kind `change` is acknowledged in under 10 s; before acknowledging, a policy-schedule row "from virtual time T use v2" (T = the order's `virtual_now`, [Assumed]) is committed. Version selection is a pure lookup of the ticket's time against the schedule; no deploy step is required for correctness.
- **CHG-2** Tickets with time at or after T use v2 even if they arrive before the change pipeline finishes; earlier tickets keep v1, including pending approvals and later follow-ups.
- **CHG-3** `report_change_live(order_id of the change, version "1.1.0", commit_sha)` is called only after the schedule row is committed and a self-check confirms the lookup returns v2 for a time ≥ T; never before `mark_build_complete` of the original order; repeated calls are safe; target within 30 s of acknowledging the change; `order_status` for the change order reaches `live`. The release is appended to `RELEASES.md`.
- **CHG-4** `deliver` calls served during the switch are never dropped or double-served: each answer names the version that served it (`served_by_version`), recorded in evidence.
- **CHG-5** v2 is applied when the change text contains all of: "45", "10%", and a $150 amount (regex); otherwise the harness still acknowledges, records the text, keeps v1 active, marks the change `failed` with a note, and does not call `report_change_live` falsely. A table test covers three paraphrases and one mismatch.

### AC-EVD Evidence [Doc/Inf]
- **EVD-1** `deliveries/<run_id>.jsonl`: one record per delivery: request id, kind, serving version, status, wall time, virtual time, outcome clause ids, world calls made (tool, idempotency key, outcome). Raw unfamiliar payloads go to `data/diagnostics/` (git-ignored; secrets stripped).
- **EVD-2** `RELEASES.md` rows: version, commit, time, run id. The commit must exist locally (checked with `git cat-file`); pushing is a manual step.
- **EVD-3** Nothing in evidence is fabricated: every field comes from a real call or record; missing values are written as `unknown`.

- **EVD-4** Understanding: a script prints one delivery's full trace (MCP call → steps → world calls → webhooks → answer) from the store. `RELEASES.md` states honestly that 1.1.0 is the same commit as 1.0.0 with v2 activated by schedule and no rebuild. A short "needed for Friday" list (agents, examiner/gate, ledger, side-by-side deploy) ships in the README.

### AC-ARCH Reuse boundary [Inf]
- **ARCH-1** `webhooks`, `store`, `world`, `frontdoor`, `orders`, `evidence` import nothing from `halden/`, enforced by an import-boundary test. A formal plugin interface is deferred to Friday.

## 5. Failure modes to cover (each maps to at least one test)

| # | Failure | Expected behaviour | AC |
|---|---|---|---|
| F1 | Bad/missing signature, stale or future timestamp, wrong secret | 401, no handler, no state | AUTH-1/2/4 |
| F2 | Same `webhook-id` twice (Sim Hours retry) | First response replayed, no second effect | AUTH-3 |
| F3 | `submit_order` duplicate / retried / concurrent | One order | FD-3 |
| F4 | Pipeline slower than 10 s | Ack still on time | FD-3 |
| F5 | Duplicate `request_id`, sequential and concurrent | First result, zero world calls | FD-5, IDEM-1 |
| F6 | Replay under a new `request_id` (end of run) | Original decision, no mutation | MONEY-4 |
| F7 | Crash after money call, before reply | Recovery by read-back or same key; one effect | MONEY-3 |
| F8 | 503 / timeout on money call (unknown outcome) | Stay SENT; recover; never new key | MONEY-5 |
| F9 | Help-desk outage during a delivery | Bounded retry, answer within deadline | DEL-6 |
| F10 | `approval.decided` twice / with new webhook-id / before row exists / unknown id / conflicting | At most one execution; orphan retry | APPR-2/3 |
| F11 | Approval amount differs from ours | No money; person | APPR-4 |
| F12 | Approval pending across change | v1 amounts preserved | APPR-6 |
| F13 | `refund.settled` early/late/duplicate/failed | Harmless / flagged | APPR-5 |
| F14 | Ticket with hidden instruction | Policy only; note | DEL-2 |
| F15 | Ambiguous fact affecting money | Ask or escalate | DEL-3 |
| F16 | Ticket arrives after T but before v2 "deployed" | v2 by time | CHG-1/2 |
| F17 | Change order text unexpected | Ack, keep v1, no false report | CHG-5 |
| F18 | `report_change_live` before build complete | Not sent; world's `build_not_complete` handled | CHG-3 |
| F19 | `mark_build_complete` repeated / process restarted mid-pipeline | Idempotent, resume from persisted state | ORD-5/1 |
| F20 | Unknown payload shape / tool schema mismatch | Diagnostics captured; safe fallback; no crash | FD-6, ORD-4 |
| F21 | Wrong token for the phase | Never occurs; test guards | ORD-7 |
| F22 | Wall clock confusion | All date rules use `virtual_now` | POL-2 |
| F23 | Float or rounding error (51.428…) | Decimal only | POL |
| F24 | Over-refund (cap) | World refuses; we never request it | POL-5, MONEY-5 |
| F25 | Concurrent ticket + approval for same ticket | Serialised, one effect | MONEY-6 |
| F26 | Secrets leaked to logs/git | Not possible by construction; test greps | AUTH-6 |
| F27 | Process restart mid-shift | State from SQLite; stuck steps recovered | MONEY-3 |
| F28 | Build-phase limit | Pipeline short; honest `failed` | ORD-6 |
| F29 | Runs 2 and 3 reuse ticket ids / request content | State scoped by `run_id`; new world effects | IDEM-0 |
| F30 | `deliver` arrives before `mark_build_complete` response is processed | Served | FD-6 |
| F31 | `product_id` mismatch between order, release and deliver | Served with diagnostic when unambiguous | FD-6 |
| F32 | Crash after webhook 2xx, before processing | Replayed from stored event on startup | AUTH-3, APPR-1 |
| F33 | `report_change_live` / `view` / `ask_person` mid-shift | Factory token, not app token | ORD-7 |
| F34 | Prior refund already on the line during recovery | Compare against `refunded_before` | MONEY-3 |
| F35 | Second customer reply or status on same ticket | Distinct key per workflow step | MONEY-1 |

## 6. Test plan (TDD)

Unit: webhooks, policy (E1–E10 + boundaries), reader, store, key derivation. Component: desk workflows against a **fake world** that records calls, can return 503/timeouts, can crash between SENT and DONE, and can emulate key-honouring or not. Integration: the real MCP server over HTTP with signed requests (httpx client) exercising all four tools, duplicates and concurrency. Fakes are for automated tests only; the interim run uses the real Sim Hours world. Nothing in tests is claimed as proof of world behaviour.

## 7. Assumptions to verify on first real traffic (contract-check scenario first, then the run)

World tool argument names and ticket/approval payload shapes; whether world honours repeated keys; field giving ticket "opened" time; `virtual_now` format; change-order `virtual_now` as effective time; build-phase limit; `webhook_url` registration; Standard Webhooks key mode; tunnel and 443/8443 reachability. All captured in diagnostics; mappings live only in `halden/adapters.py`.

## 8. Needs from the owner (outside this issue's code)

Register the endpoint and choose the public address; supply the registration signing secret and run the contract check; push the repository so `commit_sha` is reachable; decide D1 (Halden repository question).

## 9. Definition of done

All ACs above have a passing automated test or an explicit "run" evidence note; `pytest` green; no secrets in git; issue acceptance review (Opus) findings fixed or consciously deferred with a reason.
