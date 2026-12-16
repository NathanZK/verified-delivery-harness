# Halden Trail world contract (what our adapters are written against)

Three sources, in order of authority for **callable names and arguments**:

1. **Captured `tools/list`** of the live Halden Trail world (diagnostic `world.tools`, saved as
   `tests/fixtures/halden_world_tools.json`). This is what the world actually accepts. 22 tools.
2. **Sim Hours "Factory contract v1 & schema guide"** (the help page). "Every tool name below is the exact name seen in
   `tools/list`; there are no aliases." Authoritative for response semantics, webhooks, relay protocol and grading axes.
3. **World Viewer component pages** (Help desk, Payments, Team chat, Policy pages). They describe the simulated *components*'
   operations. They are a description of the services behind the tools, **not** the callable tool names.

The assignment text (`TRP2_Week2_AUTHORITATIVE_Updated_Assignment.md`) governs everything else.

## Comparison of the three sources

Names: the captured `tools/list` and the guide agree exactly (all 22 names, no extras, none missing). The viewer differs on three:

| Callable tool (tools/list, guide) | Viewer operation name | Verdict |
|---|---|---|
| `helpdesk_set_status` | `helpdesk_set_ticket_status` | Viewer name is not callable. Use `helpdesk_set_status`. |
| `payments_refund` | `payments_refund_line` | Viewer name is not callable. Use `payments_refund`. |
| `payments_credit` | `payments_credit_line` | Viewer name is not callable. Use `payments_credit`. |

Arguments: the viewer's argument lists match the captured schemas for every operation (same names, same sets), so the argument
contract is not in dispute. Differences in description only:

* Status values: viewer lists `open, waiting_on_customer, with_person, solved`; the guide lists the last three. We only send those three.
* Order shipping: the viewer says `payments_get_order` returns "shipping line"; the older assignment text says "shipping fee";
  the captured schemas say `line_id: ... SHIP is the shipping fee`. Exact JSON shape of the order is **not documented** (see below).
* `payments_find_orders`: viewer: "Ids of the orders of a customer id or an email address"; guide: "(customer id or email)";
  assignment text lists it without a shape. The response is therefore a list of **ids**, not order objects.
* `refund.settled`: the guide gives `status: "settled"` only; the assignment text allows a failure to be reported later. We
  tolerate other statuses defensively.

## Callable tools and their arguments (captured schemas, `additionalProperties: false`)

Every mutating tool also takes `idempotency_key` (required); "a repeat with the same key answers the first result and changes nothing".

| Tool | Required | Notes |
|---|---|---|
| `helpdesk_get_ticket` | `ticket_id` | returns `{ticket_id, ticket, text, replies, merged_into}`; read the TOP-LEVEL `text` |
| `helpdesk_reply`, `helpdesk_note` | `ticket_id`, `text` (<= 2000) | `text`, **not** `body` |
| `helpdesk_set_status` | `ticket_id`, `status` | `waiting_on_customer`, `with_person`, `solved` |
| `helpdesk_customer_returns` | `customer`, `days` (1..3650) | `customer` is a customer id (guide/viewer) |
| `payments_get_order` | `order_id` | lines: paid, list_price, kit parts, final_sale, refunded, remaining; order: gift, dispute_open, shipping line |
| `payments_find_orders` | `query` | customer id or email; returns **order ids** |
| `payments_refund` | `order_id`, `line_id`, `amount`, `reason` | integer minor units; refuses more than the line's remaining (`exceeds_remaining`); `line_id` `SHIP` is the shipping fee; settles ~30 virtual min later (`refund.settled`) |
| `payments_credit` | `order_id`, `line_id`, `amount`, `customer`, `reason` | `customer` = "the customer id who receives the credit" |
| `payments_exchange` | `order_id`, `line_id`, `sku` | `sku` = the item exchanged for; takes one from stock |
| `payments_replacement` | `order_id`, `line_id` | refused / `out_of_stock` when none is left |
| `payments_label` | `order_id`, `line_id`, `free` | |
| `teamchat_request_approval` | `channel`, `subject`, `amount`, `reason` | channel `refund-approvals` WITHOUT `#` (`#...` -> `channel_unknown`); decided ~20 virtual min later |
| `teamchat_post` | `channel`, `text` | |
| `teamchat_get_approval` | `approval_id` | |
| `policy_list`, `policy_read` | -, `page_id` | |
| factory: `view`, `ask_person` (`persona_id`, `question` <= 500), `practice_reset`, `mark_build_complete` (`order_id`, `release{version, ...}`), `report_change_live` (`order_id`, `version`, optional `commit_sha`, `endpoints`) | | over the relay omit `webhook_url` and `endpoints` |

## Webhooks and the relay (guide)

* Envelope `{type, timestamp, data}`. `approval.decided`: `data = {approval_id, subject, amount, decision approved|rejected, by}`;
  `refund.settled`: `data = {refund_id, order_id, amount, status}`. Retried at +5 s, +30 s, +2 min (max 4 attempts); the same event
  can arrive twice or out of order: deduplicate on `webhook-id` and the event's own ids. Over the relay they arrive as items of
  `kind: "webhook"`; the exact item layout is **not documented**.
* Relay tools: `endpoint_inbox_next(wait_s 0-25)` -> `{item}`; `endpoint_inbox_ack(message_id)` -> `{acked: bool}`;
  `endpoint_reply(message_id, output | error{code})` -> `{status: accepted|duplicate|expired|unknown}`. Deadlines run from
  `sent_wall_ms`; unacknowledged items are re-offered after 30 s with the same `message_id`; max 4 concurrent polls.
* Deliveries: `ticket.created` payload `{ticket_id, order_id}` (order_id may be empty). Sim Hours later re-delivers a sample under new request ids.

## Undocumented (assumed, never seen live)

The JSON of `payments_get_order` (field names for paid/list price/refunded/remaining, shipping line, customer id, gift,
dispute flag, delivery date, kit parts, line sku), the shape of `payments_find_orders` and the other responses, the ticket
payload fields (customer id/email, order number, created time), and the layout of a relay `webhook` item. The adapters read these
tolerantly (several candidate names) and escalate to a person instead of guessing money. The first live practice-copy
read-only calls (`payments_get_order`, `helpdesk_get_ticket`) are recorded in diagnostics by the build phase and should be
checked against `adapters.py` before the shift.
