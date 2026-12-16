"""The only place that knows payload and tool-argument field names.

All world money is integer cents, converted to Decimal dollars here and only here.
Tool ARGUMENT names are the world's own (its captured tool schemas); payload and response shapes are still [Assumed] from the
brief's prose. Lookups try several candidate names; anything essential
that is missing raises AdapterError so the desk escalates instead of guessing money.
The first real traffic (contract-check scenario, then the run) tells us the true shapes;
unfamiliar payloads are written to diagnostics by the caller.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal as D

from harness.halden.policy import Line
from harness.vtime import delivered_date


class AdapterError(Exception):
    pass


def dig(obj, *paths, default=None):
    for path in paths:
        cur = obj
        for part in path.split("."):
            if isinstance(cur, dict) and part in cur and cur[part] is not None:
                cur = cur[part]
            else:
                cur = None
                break
        if cur is not None:
            return cur
    return default


def cents_to_dollars(v) -> D:
    """World money is an integer number of US cents (int or digit-only string). Anything else is never guessed."""
    if isinstance(v, int) and not isinstance(v, bool):
        return D(v).scaleb(-2)
    if isinstance(v, str) and re.fullmatch(r"-?\d+", v):
        return D(int(v)).scaleb(-2)
    raise AdapterError(f"money is not whole cents: {v!r}")


def dollars_to_cents(d: D) -> int:
    if not isinstance(d, D) or not d.is_finite():
        raise AdapterError(f"not a dollar amount: {d!r}")
    c = d * 100
    if c != c.to_integral_value():
        raise AdapterError(f"not a whole number of cents: {d}")
    return int(c)


def first_text(*cands) -> str:
    """The first candidate that is a non-empty string; empty strings never win."""
    return next((c.strip() for c in cands if isinstance(c, str) and c.strip()), "")


@dataclass(frozen=True)
class TicketRef:
    ticket_id: str
    text: str
    email: str | None
    order_number: str | None
    opened: str | None
    customer: str | None = None          # the customer id as on the ticket
    merged_into: str | None = None       # the ticket this one was merged into (helpdesk_get_ticket); None when not merged


def ticket_from_payload(payload: dict) -> TicketRef:
    tid = dig(payload, "ticket.id", "ticket.ticket_id", "ticket_id", "id")
    if tid is None:
        raise AdapterError("no ticket id in payload")
    return _ref(payload, str(tid), first_text(
        *(dig(payload, k) for k in ("ticket.body", "ticket.text", "ticket.message", "body", "text", "message"))))


# the paths ticket_from_get reads the customer message from, in order (named so the diagnostics report on exactly these)
GET_TEXT_PATHS = ("text", "ticket.text", "ticket.body", "body", "message", "ticket.message")


def ticket_from_get(resp: dict, tid: str) -> TicketRef:
    """helpdesk_get_ticket: the customer message is the TOP-LEVEL `text`; the nested ticket.text may be empty."""
    resp = resp or {}
    return _ref(resp, tid, first_text(*(dig(resp, k) for k in GET_TEXT_PATHS)))


def _customer_id(payload: dict) -> str | None:
    """The ticket's customer id: an explicit *_id field, or a `customer` that is a plain string (never a dict)."""
    cands = [dig(payload, "ticket.customer_id", "customer_id", "customer.id", "customer.customer_id"),
             payload.get("customer"), (payload.get("ticket") or {}).get("customer") if isinstance(payload.get("ticket"), dict) else None]
    return next((c.strip() for c in cands if isinstance(c, str) and c.strip()), None)


def _merged_into(payload: dict) -> str | None:
    """helpdesk_get_ticket reports "the ticket it was merged into (if any)"; the recorded response carries `merged_into` as a blank string
    when there is none. Anything else that is present (a value of any type) counts as merged: a merged ticket is never decided."""
    raw = dig(payload, "merged_into", "ticket.merged_into")
    return None if raw is None or (isinstance(raw, str) and not raw.strip()) else str(raw).strip()[:100] or "?"


def _ref(payload: dict, tid: str, body: str) -> TicketRef:
    subject = first_text(dig(payload, "ticket.subject", "subject"))
    text = f"{subject}\n{body}" if subject and body else (body or subject)
    return TicketRef(
        ticket_id=tid, text=text, customer=_customer_id(payload), merged_into=_merged_into(payload),
        email=dig(payload, "ticket.customer_email", "ticket.email", "customer_email", "email", "customer.email"),
        order_number=dig(payload, "ticket.order_number", "ticket.order_id", "order_number", "order_id"),
        opened=dig(payload, "ticket.created_at", "ticket.opened_at", "created_at", "opened_at"),
    )


@dataclass(frozen=True)
class RawLine:
    line_id: str
    name: str
    price_paid: D
    final_sale: bool
    already_refunded: D
    kit_parts: tuple[tuple[str, D], ...] = ()
    sku: str | None = None
    remaining: D | None = None           # the world's own refundable remainder for the line (paid less refunded and credited)
    qty: int | None = None               # recorded on every line; whether `paid` is a line total or a unit price when qty > 1 is NOT established


@dataclass(frozen=True)
class OrderView:
    order_id: str
    email: str | None
    is_gift: bool
    delivered: date
    shipping_fee: D
    open_dispute: bool
    lines: tuple[RawLine, ...]
    customer: str | None = None          # an explicit customer id from the order, when it carries one
    shipping_refunded: D = D("0")        # already refunded on the shipping line (line_id SHIP)


def _lines(o: dict) -> list:
    """The order's lines as a list of objects. The world answers with an OBJECT keyed by line (recorded, practice run 01a27f23); a list is still
    accepted. A line's own `line_id` (or `id`) wins; the key is used only when the line carries neither. Anything else is refused, never skipped or defaulted."""
    raw = dig(o, "lines", "items", default=[])
    if isinstance(raw, dict):
        items = [ln if not isinstance(ln, dict) or ln.get("line_id") is not None or ln.get("id") is not None else {**ln, "line_id": k} for k, ln in raw.items()]
    elif isinstance(raw, list):
        items = raw
    else:
        raise AdapterError("order lines are neither a list nor an object")
    if not all(isinstance(ln, dict) for ln in items):
        raise AdapterError("an order line is not an object")
    ids = [str(dig(ln, "line_id", "id", "sku", default="")) for ln in items]
    if len(set(ids)) != len(ids):
        raise AdapterError("two order lines share one line id")
    return items


def _qty(ln: dict) -> int | None:
    q = dig(ln, "qty", "quantity")
    return q if isinstance(q, int) and not isinstance(q, bool) else (None if q is None else -1)      # present but not a whole number: -1, never trusted


def _kit_parts(ln: dict) -> list:
    """The kit's parts with their list prices. The key is not documented, so any list of objects carrying a list price counts;
    a priced part we cannot read raises AdapterError (the caller escalates) rather than leaving a kit looking like a plain line."""
    named = dig(ln, "kit_parts", "parts", "kit", "components", default=None)
    if isinstance(named, list):
        if not all(isinstance(p, dict) for p in named):
            raise AdapterError("a kit part is not an object")
        return named
    found = [v for v in ln.values() if isinstance(v, list) and v and all(isinstance(x, dict) and ("list_price" in x or "price" in x) for x in v)]
    if len(found) > 1:
        raise AdapterError("order line has more than one list of priced parts")
    return found[0] if found else []


SHIP = "SHIP"          # the refund/credit tools' line id for the shipping fee ("SHIP is the shipping fee")


def _is_ship(ln) -> bool:
    return str(dig(ln, "line_id", "id", default="")).upper() == SHIP


def _shipping(o: dict, ship_line) -> tuple[D, D]:
    """(shipping fee, already refunded on it). The order may carry shipping as a field, a nested shipping line, or a line
    with line_id SHIP among its lines; the amount is never guessed from anything else."""
    nested = o.get("shipping_line") if isinstance(o.get("shipping_line"), dict) else (o.get("shipping") if isinstance(o.get("shipping"), dict) else None)
    src = nested or ship_line
    fee = dig(o, "shipping_fee")
    if fee is None and src is not None:
        fee = dig(src, "price_paid", "paid", "amount_paid", "amount", "price", "fee")
    if fee is None and not isinstance(o.get("shipping"), dict):
        fee = o.get("shipping")
    refunded = dig(src, "amount_refunded", "already_refunded", "refunded", default=0) if src is not None else 0
    return cents_to_dollars(fee if fee is not None else 0), cents_to_dollars(refunded)


def order_from_response(resp: dict) -> OrderView:
    o = resp.get("order", resp)
    delivered = dig(o, "delivered_at", "delivery_date", "delivered", "delivered_on")
    if delivered is None:
        raise AdapterError("order has no delivery date")
    lines, ship_line = [], None
    for ln in _lines(o):
        if _is_ship(ln):                      # the shipping line is a refundable line of its own, not a product
            ship_line = ln
            continue
        parts = tuple((str(dig(p, "name", "sku", "title", default="")), cents_to_dollars(dig(p, "list_price", "price")))
                      for p in _kit_parts(ln))
        lines.append(RawLine(
            line_id=str(dig(ln, "line_id", "id", "sku", default="")), name=str(dig(ln, "name", "sku", "description", default="")),
            price_paid=cents_to_dollars(dig(ln, "price_paid", "paid", "amount_paid")),
            final_sale=bool(dig(ln, "final_sale", "is_final_sale", default=False)),
            already_refunded=cents_to_dollars(dig(ln, "amount_refunded", "already_refunded", "refunded", default=0)),
            kit_parts=parts, sku=first_text(dig(ln, "sku")) or None, qty=_qty(ln),
            remaining=cents_to_dollars(dig(ln, "remaining")) if dig(ln, "remaining") is not None else None))
    if not lines:
        raise AdapterError("order has no lines")
    cust = first_text(dig(o, "customer_id", "customer.id", "customer.customer_id"), o.get("customer"))     # an explicit id, never guessed
    fee, ship_refunded = _shipping(o, ship_line)
    return OrderView(
        order_id=str(dig(o, "order_id", "id", "order_number", default="")), email=dig(o, "customer_email", "email"),
        is_gift=bool(dig(o, "gift", "is_gift", default=False)),
        delivered=delivered_date(delivered),
        shipping_fee=fee,
        open_dispute=bool(dig(o, "open_dispute", "dispute_open", "disputed", default=False)), lines=tuple(lines),
        customer=cust or None, shipping_refunded=ship_refunded)


def pick_line(order: OrderView, text: str) -> Line | None:
    """The returned line, or None when it cannot be decided (the desk then asks the customer)."""
    low = _KEPT.sub(" ", text.lower())      # "Keeping the pot": a part the customer says they keep is not the part being returned
    cands = list(order.lines)
    if len(cands) > 1:
        named = [l for l in cands if any(w in low for w in _words(l.name)) or any(w in low for p, _ in l.kit_parts for w in _words(p))]
        cands = named
    if len(cands) != 1:
        return None
    ln = cands[0]
    if ln.qty is not None and ln.qty != 1:       # >1 (or unreadable): a refund or credit computed from `paid` could be a unit price times the wrong count
        raise AdapterError(f"line {ln.line_id} has quantity {ln.qty if ln.qty > 0 else 'unreadable'}: whether `paid` is a line total or a unit price is not established")
    ship = order.shipping_fee if len(order.lines) == 1 else D("0")  # DEFAULT: shipping only attributable on a one-line order
    already = (ln.price_paid - ln.remaining) if ln.remaining is not None else ln.already_refunded     # refunds AND credits already given
    if ln.kit_parts:
        hit = [(n, p) for n, p in ln.kit_parts if any(w in low for w in _words(n))]
        kept = " ".join(m.group(0) for m in _KEPT.finditer(text.lower()))
        if len(hit) != 1 or any(w in kept for w in _words(hit[0][0])):       # none, several, or "returning X but keeping X": ask
            return None
        return Line(ln.line_id, ln.price_paid, ln.final_sale, ship, already, hit[0][1], sum(p for _, p in ln.kit_parts))
    return Line(ln.line_id, ln.price_paid, ln.final_sale, ship, already)


# A "keep" clause, up to the end of its clause. Only parts named here are dropped; a part named both kept and returned stays ambiguous.
_KEPT = re.compile(r"\b(?:keep|keeping|kept|i'?ll keep|will keep|hold(?:ing)? on to)\b[^.;!?,]*?(?=[.;!?,]|\bbut\b|$)", re.I)


def _words(name: str) -> list[str]:
    return [w for w in name.lower().replace("-", " ").split() if len(w) >= 3]


def returns_count(resp: dict) -> int:
    n = dig(resp, "count", "total")
    if n is not None:
        if isinstance(n, str) and re.fullmatch(r"\d{1,6}", n.strip()):
            n = int(n)
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:       # a count is a whole number: never int()-ed out of a float, text or a negative
            raise AdapterError("return count is not a non-negative integer")
        return n
    items = dig(resp, "returns", "items", "result", default=None)          # "result": a bare list the client normalised to {"result": [...]}
    if not isinstance(items, (list, tuple)):
        raise AdapterError("cannot read return count")
    return len(items)


def key(run_id: str, ticket: str, line: str, action: str) -> str:
    """Idempotency key from business identity only (never request ids, webhook ids or approval ids)."""
    return hashlib.sha256(json.dumps([run_id, ticket, line, action]).encode()).hexdigest()[:40]


# ---- tool arguments: the world's own names (tests/fixtures/halden_world_tools.json is its captured tool schemas) -----------
def reply_args(ticket_id: str, text: str) -> dict:
    return {"ticket_id": ticket_id, "text": text}


def note_args(ticket_id: str, text: str) -> dict:
    return {"ticket_id": ticket_id, "text": text}


def returns_args(customer: str, days: int) -> dict:
    if not customer:
        raise AdapterError("no customer identifier for the returns count")
    return {"customer": customer, "days": days}


def find_orders_args(query: str) -> dict:
    return {"query": query}


def refund_args(order_id: str, line_id: str, cents: int, reason: str) -> dict:
    return {"order_id": order_id, "line_id": line_id, "amount": cents, "reason": reason}


def credit_args(order_id: str, line_id: str, cents: int, customer: str, reason: str) -> dict:
    if not customer:
        raise AdapterError("no customer to receive the credit")
    return {"order_id": order_id, "line_id": line_id, "amount": cents, "customer": customer, "reason": reason}


def exchange_args(order_id: str, line_id: str, sku: str | None) -> dict:
    if not sku:
        raise AdapterError("the order line carries no sku to exchange")      # never guessed: the desk escalates
    return {"order_id": order_id, "line_id": line_id, "sku": sku}


def approval_args(channel: str, cents: int, subject: str, reason: str) -> dict:
    return {"channel": channel, "amount": cents, "subject": subject, "reason": reason}


# Arguments our code sends to each world tool (idempotency_key is added for WITH_KEY tools). Checked against the world's own tool
# schemas during the build phase so a wrong field name fails loudly before the shift instead of failing silently inside it.
EXPECTED_ARGS = {
    "helpdesk_get_ticket": {"ticket_id"}, "helpdesk_reply": {"ticket_id", "text"}, "helpdesk_note": {"ticket_id", "text"},
    "helpdesk_set_status": {"ticket_id", "status"}, "helpdesk_customer_returns": {"customer", "days"},
    "payments_get_order": {"order_id"}, "payments_find_orders": {"query"},
    "payments_refund": {"order_id", "line_id", "amount", "reason"},
    "payments_credit": {"order_id", "line_id", "amount", "customer", "reason"},
    "payments_exchange": {"order_id", "line_id", "sku"}, "payments_replacement": {"order_id", "line_id"},
    "payments_label": {"order_id", "line_id", "free"},
    "teamchat_request_approval": {"channel", "amount", "subject", "reason"},
}
WITH_KEY = {"helpdesk_reply", "helpdesk_note", "helpdesk_set_status", "payments_refund", "payments_credit", "payments_exchange",
            "payments_replacement", "payments_label", "teamchat_request_approval"}


def schema_mismatches(tools: dict) -> list[str]:
    """tools: {tool name: JSON schema}. Returns human-readable mismatches between our arguments and the world's schemas."""
    out = []
    for name, ours in EXPECTED_ARGS.items():
        if name not in tools:
            out.append(f"{name}: tool not offered by the world")
            continue
        sch = tools[name] or {}
        props, required = set((sch.get("properties") or {}).keys()), set(sch.get("required") or [])
        sent = set(ours) | ({"idempotency_key"} if name in WITH_KEY else set())
        if required - sent:
            out.append(f"{name}: world requires {sorted(required - sent)} that we do not send")
        if props and (sent - props) and sch.get("additionalProperties") is False:
            out.append(f"{name}: we send {sorted(sent - props)} that the world's schema forbids")
    return out
