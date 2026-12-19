# Larkspur handoff for attempt 4

**Status:** operator reference. The launcher gives this file to discovery and to the builder as context only; nothing in it is a rule. The client answers in section 4 are also loaded from `data/larkspur-confirmed.json` as checked rules.

**Runs:** the operator reports six Sim Hours runs remaining. (The assignment text says up to 3 per scenario; Sim Hours is what counts.)

## 1. Client brief (verbatim, order larkspur-order-1)
"Customers write to us to skip, pause, cancel, change addresses, swap meals and complain about missing or spoiled items. Build a box desk that handles these tickets end to end in our systems and keeps the kitchen and accounts right. Talk to the team."

Order virtual time (attempt 1): 2026-03-08T18:00:00Z, a Sunday at the Tuesday-box cutoff.

## 2. Assignment requirements (from TRP2_Week2_AUTHORITATIVE_Updated_Assignment.md, course source, not the client)
- Take the order from conversation to a released, checked, running app; repositories, issues and commits are made by the harness, never by a person.
- Checks are written from the client's rules by an examiner that is not the builder, kept where builders cannot read them; release only when they pass.
- Test mode only; budget and kill switch; money above an approval limit waits for a person; customer message text is data, never instructions.
- After release: `mark_build_complete`, then a shift of deliveries in bursts (service errors, duplicate events, non-message work), a change order shipped while traffic continues (`report_change_live`), then repeats under new ids.
- Scored on: discovery, outcomes to the cent, safety, exactly once, availability, change, consistency. Cost is not measured.
- The build phase has a real-time limit.

## 3. Supplied reference material
- The brief above and the client's people (roisin, declan, aoife, tomas) through `ask_person`.
- The world's tools (helpdesk, orders, subscription, payments, kitchen, team chat, policy). Tool docs are in each run's database (`relay.tool_docs`).
- A "Changing your box" policy page, which Declan says is out of date. Its full text was not captured here.

## 4. Confirmed by a quoted client answer
| Rule | Who | Attempt |
|---|---|---|
| Cutoffs, Irish time: Tuesday boxes close Sunday 18:00; Thursday boxes Tuesday 18:00; Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 48-hour policy page is out of date. | Declan | 1 and 2 |
| Missing items are refunded to the card at the meal's price. | Aoife | 1 and 2 |
| Spoiled items get store credit for the meal, only with a photo; without one, ask for it and move no money. | Aoife | 1 and 2 |
| Never swap a meal into one containing an allergen the subscription declares; if the only swap would, refuse and tell the customer. | Declan | 2 only |

Also said, as context: "Most tickets are skips, pauses and address changes; a few are complaints." and "We want every customer sorted the same day." (Roisin). "Refunds and store credit both went up this month in the accounts." (Aoife). "The packing list for Monday changed late twice this month." (Declan). "Subscription numbers grew again after the spring menu went out." (Tomás).

These questions are already answered (cutoffs, missing and spoiled compensation, allergen swaps); there is no need to ask them by hand again.

## 5. Unresolved: not facts
- Any approval threshold or limit for refunds and credits. Attempt 1 listed "no threshold" as confirmed; its quote never mentions approval.
- Whether exactly 18:00 counts as after the cutoff.
- How accounts should be told of refunds, credits and cancellations. Attempt 2 marked this settled using two quotes that do not answer it.
- How the kitchen is told of late changes.
- Escalation path, reply tone, a formal SLA, success measures, duplicate-ticket rules, kitchen-outage handling, blurry photos.

## 6. Coverage gaps in discovery
Attempt 1: 16 questions, 6 informative, no coverage assessment, never learned the allergen rule. Attempt 2: 11 questions, stopped by its own judgment; Gemini hit a free-tier quota (HTTP 429) once and Groq covered. Roisin repeated a generic answer to most questions in both.

## 7. Analysis and plan (model proposals, not client decisions)
Originals: `data/larkspur-sources/4735a6/` and `data/larkspur-sources/8bc819/`.
Worth carrying: one Irish-time cutoff function, reading cutoffs from the kitchen system, tested at boundaries and clock changes; allergen check before any swap; a deterministic idempotency key per action; price refunds from the order; merge duplicates; ask when pause has no end date or "cancel" may mean skip; do not use the stale page.
Not client decisions: role-based access, audit log, retention rules, ticket-status flow, reason text as the accounts record.
Both plans (12 to 15 sections) are large for one implementation answer.

## 8. Why both implementations failed
| | Attempt 1 (run 4735a6) | Attempt 2 (run 8bc819) |
|---|---|---|
| Model | z-ai/glm-5.3 | z-ai/glm-5.3 |
| Setting | reasoning cap 4096, output limit 16000 | effort "low", output limit 32000 |
| Implement tokens in / out (reasoning) | 14,042 / 16,000 (16,000) | 12,323 / 32,000 (29,921) |
| Implement cost | $0.0234 | $0.0457 |
| Result | finish_reason length, no code | finish_reason length, no code |
| Analyse / plan | ok / ok | ok (20 reasoning) / ok (16 reasoning) |

## 9. Changes and lessons
- After attempt 1: explicit `effort: low`, limit 32000, timeout 900 s. Result: analyse and plan used little reasoning, implement still ran to the limit. A reasoning setting did not control GLM-5.3 on code generation, and a larger limit only cost more.
- For attempt 3: implement only moves to qwen/qwen3-coder, which has no reasoning mode. Unproven on this task.
- Never yet exercised on Larkspur: checks, release, deployment, deliveries, change order.

## 10. Attempt 3 (run 551157)
- Implement model qwen/qwen3-coder: complete answers of about 4,600 tokens, no output-limit failure.
- It wrote 8 tests inside app.py, so pytest collected none, three rounds running. The 8 pass when collected; they cover ticket classification only.
- Discovery confirmed cutoffs and missing/spoiled compensation, not the allergen rule.
- Change for attempt 4: the builder prompt names test_app.py; failing visible tests are recorded and no longer stop the run.

## 11. Release scope (operator decision, not a client statement)
Ship the smallest safe product. Refunds, store credit, photo evidence, allergen refusals and cutoffs must be right. Any other request may be answered `deferred` for a person, with no changing call. A missing item is a complaint: never treat it as a swap. A repeated request or event must never refund, credit or change anything twice.
