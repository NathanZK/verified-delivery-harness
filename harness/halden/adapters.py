"""The only place that knows payload and tool-argument field names.

Every shape here is [Assumed] from the brief's prose (the brief gives tool names and the
fields they report, not exact JSON). Lookups try several candidate names; anything essential
that is missing raises AdapterError so the desk escalates instead of guessing money.
The first real traffic (contract-check scenario, then the run) tells us the true shapes;
unfamiliar payloads are written to diagnostics by the caller.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal as D, InvalidOperation

from harness.halden.policy import Line
from harness.vtime import parse_virtual, to_date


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


def money(v, what="amount") -> D:
    if isinstance(v, bool) or v is None:
        raise AdapterError(f"missing {what}")
    try:
        return D(str(v).replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        raise AdapterError(f"bad {what}: {v!r}") from None


@dataclass(frozen=True)
class TicketRef:
    ticket_id: str
    text: str
    email: str | None
    order_number: str | None
    opened: str | None


def ticket_from_payload(payload: dict) -> TicketRef:
    tid = dig(payload, "ticket.id", "ticket.ticket_id", "ticket_id", "id")
    if tid is None:
        raise AdapterError("no ticket id in payload")
    parts = [dig(payload, "ticket.subject", "subject"), dig(payload, "ticket.body", "ticket.text", "ticket.message",
                                                              "body", "text", "message")]
    text = "\n".join(str(p) for p in parts if p)
    return TicketRef(
        ticket_id=str(tid), text=text,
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


@dataclass(frozen=True)
class OrderView:
    order_id: str
    email: str | None
    is_gift: bool
    delivered: date
    shipping_fee: D
    open_dispute: bool
    lines: tuple[RawLine, ...]


def order_from_response(resp: dict) -> OrderView:
    o = resp.get("order", resp)
    delivered = dig(o, "delivered_at", "delivery_date", "delivered", "delivered_on")
    if delivered is None:
        raise AdapterError("order has no delivery date")
    lines = []
    for ln in dig(o, "lines", "items", default=[]) or []:
        parts = tuple((str(dig(p, "name", "sku", default="")), money(dig(p, "list_price", "price"), "kit part list price"))
                      for p in dig(ln, "kit_parts", "parts", default=[]) or [])
        lines.append(RawLine(
            line_id=str(dig(ln, "line_id", "id", "sku", default="")), name=str(dig(ln, "name", "sku", "description", default="")),
            price_paid=money(dig(ln, "price_paid", "paid", "amount_paid"), "price paid"),
            final_sale=bool(dig(ln, "final_sale", "is_final_sale", default=False)),
            already_refunded=money(dig(ln, "amount_refunded", "already_refunded", "refunded", default="0")),
            kit_parts=parts))
    if not lines:
        raise AdapterError("order has no lines")
    return OrderView(
        order_id=str(dig(o, "order_id", "id", "order_number", default="")), email=dig(o, "customer_email", "email"),
        is_gift=bool(dig(o, "gift", "is_gift", default=False)),
        delivered=to_date(parse_virtual(delivered)),
        shipping_fee=money(dig(o, "shipping_fee", "shipping", default="0"), "shipping fee"),
        open_dispute=bool(dig(o, "open_dispute", "dispute_open", "disputed", default=False)), lines=tuple(lines))


def pick_line(order: OrderView, text: str) -> Line | None:
    """The returned line, or None when it cannot be decided (the desk then asks the customer)."""
    low = text.lower()
    cands = list(order.lines)
    if len(cands) > 1:
        named = [l for l in cands if any(w in low for w in _words(l.name)) or any(w in low for p, _ in l.kit_parts for w in _words(p))]
        cands = named
    if len(cands) != 1:
        return None
    ln = cands[0]
    ship = order.shipping_fee if len(order.lines) == 1 else D("0")  # DEFAULT: shipping only attributable on a one-line order
    if ln.kit_parts:
        hit = [(n, p) for n, p in ln.kit_parts if any(w in low for w in _words(n))]
        if len(hit) != 1:
            return None
        return Line(ln.line_id, ln.price_paid, ln.final_sale, ship, ln.already_refunded, hit[0][1], sum(p for _, p in ln.kit_parts))
    return Line(ln.line_id, ln.price_paid, ln.final_sale, ship, ln.already_refunded)


def _words(name: str) -> list[str]:
    return [w for w in name.lower().replace("-", " ").split() if len(w) >= 3]


def returns_count(resp: dict) -> int:
    n = dig(resp, "count", "total")
    if n is not None:
        return int(n)
    items = dig(resp, "returns", "items", default=None)
    if items is None:
        raise AdapterError("cannot read return count")
    return len(items)


def key(run_id: str, ticket: str, line: str, action: str) -> str:
    """Idempotency key from business identity only (never request ids, webhook ids or approval ids)."""
    return hashlib.sha256(json.dumps([run_id, ticket, line, action]).encode()).hexdigest()[:40]


# Arguments our code sends to each world tool. Checked against the world's own tool schemas during the
# build phase so a wrong field-name guess fails loudly before the shift instead of failing silently inside it.
EXPECTED_ARGS = {
    "helpdesk_get_ticket": {"ticket_id"}, "helpdesk_reply": {"ticket_id", "body"}, "helpdesk_note": {"ticket_id", "body"},
    "helpdesk_set_status": {"ticket_id", "status"}, "helpdesk_customer_returns": {"email", "days"},
    "payments_get_order": {"order_id"}, "payments_find_orders": {"email"},
    "payments_refund": {"order_id", "line_id", "amount"}, "payments_credit": {"order_id", "line_id", "amount"},
    "payments_exchange": {"order_id", "line_id"}, "payments_replacement": {"order_id", "line_id"},
    "payments_label": {"order_id", "line_id", "free"},
    "teamchat_request_approval": {"channel", "amount", "ticket_id", "summary"},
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
