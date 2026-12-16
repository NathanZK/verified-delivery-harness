"""In-memory stand-in for the Sim Hours world, for automated tests only.

Its tool schemas are the world's REAL ones (tests/fixtures/halden_world_tools.json, captured from the live Halden Trail world) and
every call is validated against them, so a wrong argument name fails a test instead of the live run. It can inject failures:
"503" (raised before the effect), "lost" (effect applied, response lost), "drop" (lost before the effect), "refuse".
Real-contract shapes: every money field is an integer number of US cents, ticket.created deliveries carry only ids
(the text comes from helpdesk_get_ticket, whose nested ticket.text is empty), channels have no leading '#'.
"""
from __future__ import annotations

import copy
import json
import os
import threading
from decimal import Decimal as D

import jsonschema

from harness.world import Refused, Transient, Unavailable, WorldPair


REAL_TOOLS: dict[str, dict] = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures", "halden_world_tools.json")))
EXTRA_TOOLS = ("teamchat_post", "teamchat_get_approval", "policy_list", "policy_read")
TEXTS: dict[str, dict] = {}     # ticket id -> what helpdesk_get_ticket reports; filled by ticket() or fw.tickets


class FakeWorld:
    def __init__(self, honours_keys=True, wrap_actions=None):
        self.wrap_actions = (os.environ.get("FAKE_WRAP_ACTIONS") == "1") if wrap_actions is None else wrap_actions
        self.orders, self.returns = {}, {}
        self.tickets: dict[str, dict] = {}
        self.effects, self.calls = [], []
        self.fail: dict[str, list[str]] = {}
        self.honours = honours_keys
        self._seen: dict[str, dict] = {}
        self._n = 0
        self._lock = threading.Lock()
        self.stock_out = False
        self.view_hook = lambda: None
        self.on_factory = lambda tool, a: None
        self.people = [{"id": p, "name": p} for p in ("rosa", "tomas", "ivy", "sam")]
        self.answers: dict[str, str] = {}            # persona id -> ask_person reply
        self.policy_pages: dict[str, str] = {}       # policy_list / policy_read content
        self.view_extra: dict = {}
        self.amount_type = "integer"                 # JSON-schema type reported for every `amount` property
        self.extra_tools = True                      # also offer teamchat_post / teamchat_get_approval / policy_*
        self.approval_requires_ticket = False        # True: the approval tool's schema requires ticket_id
        self.only_tools: set | None = None           # restrict __list_tools__ (e.g. a non-Halden world)
        self.approval_status: dict[str, str] = {}      # approval id -> status teamchat_get_approval reports (default pending)
        self.approval_status_amount: dict[str, int] = {}
        self.refusal_style = "error"                 # "error": an MCP tool error (Refused); "wrapper": an {ok: false, error: {...}} answer
        self.find_shape = "order_ids"                # payments_find_orders answers with IDS (guide): order_ids | orders_ids | bare_list | objects
        self.practice_effects = []                   # service effects made with the factory (practice) token
        self.approval_has_id = True
        self._tok = None

    # -- data ---------------------------------------------------------------------------
    def add_order(self, order_id, email, delivered, lines, shipping=0, gift=False, dispute=False, returns=0, customer_id=None):
        lines = list(lines)
        if shipping:                       # shipping is a refundable line of its own (line_id SHIP), not a field of a product line
            lines.append({"line_id": "SHIP", "name": "Shipping", "price_paid": shipping, "final_sale": False, "amount_refunded": 0})
        self.orders[order_id] = {"order_id": order_id, "customer_email": email, "gift": gift, "delivered_at": delivered,
                                 "open_dispute": dispute, "lines": lines, "customer_id": customer_id or email}
        self.returns[email] = returns

    @staticmethod
    def order_view(o):
        """payments_get_order as the world describes it: customer, email, delivered_on, gift, dispute_open and lines with paid,
        list_price, final_sale, kit parts, refunded, credited, remaining (cents). Stored names stay internal to the fake."""
        out = []
        for l in o["lines"]:
            d = {k: v for k, v in l.items() if k not in ("price_paid", "amount_refunded")}
            paid, ref, cred = l["price_paid"], l.get("amount_refunded", 0), l.get("credited", 0)
            d.update(paid=paid, list_price=l.get("list_price", paid), refunded=ref, credited=cred, remaining=paid - ref - cred)
            out.append(d)
        return {"order_id": o["order_id"], "customer": o["customer_id"], "email": o["customer_email"], "delivered_on": o["delivered_at"],
                "gift": o["gift"], "dispute_open": o["open_dispute"], "lines": out}

    def pair(self, **kw):
        return WorldPair("https://fake", "F", "A", transport=self.transport, sleep=lambda s: None, **kw)

    # -- helpers --------------------------------------------------------------------------
    def effects_of(self, tool):
        return [e for e in self.effects if e[0] == tool]

    def transport(self, token, tool, args):
        """What the live world does: every tool answers {ok, data, error, grade}; a refusal is either an MCP tool error (raises Refused)
        or, when refusal_style == 'wrapper', an ok:false answer."""
        replayed = bool(args.get("idempotency_key") and args["idempotency_key"] in self._seen)
        try:
            resp = self._transport(token, tool, args)
        except Refused as e:
            if self.refusal_style != "wrapper":
                raise
            return {"ok": False, "data": None, "error": {"code": "refused", "message": str(e)}, "grade": None}
        if tool == "__list_tools__":
            return resp
        if self.wrap_actions and tool not in ("view", "ask_person", "mark_build_complete", "report_change_live", "practice_reset"):
            resp = {"status": "ok", "replayed": replayed, "response": resp, "tool": tool}      # the live world's action wrapper
        return {"ok": True, "data": resp, "error": None, "grade": None}

    def _transport(self, token, tool, args):
        with self._lock:
            self.calls.append((token, tool, dict(args)))
            mode = (self.fail.get(tool) or [None])
            mode = self.fail[tool].pop(0) if self.fail.get(tool) else None
            key = args.get("idempotency_key")
            if tool in REAL_TOOLS and tool != "__list_tools__":
                try:
                    jsonschema.validate(args, REAL_TOOLS[tool])
                except jsonschema.ValidationError as e:
                    raise AssertionError(f"{tool}: arguments do not match the world's real schema: {e.message}") from None
            self._tok, before = token, len(self.effects)
            if mode == "drop":      # connection lost before the call reached the world: no effect, ambiguous to the caller
                raise Transient("connection reset")
            if mode == "503":
                raise Unavailable("503 service unavailable")
            if mode == "refuse":
                raise Refused("refused")
            if key and self.honours and key in self._seen:
                resp = self._seen[key]
            else:
                resp = self._apply(tool, args)
                if token == "F" and tool not in ("view", "ask_person", "mark_build_complete", "report_change_live", "practice_reset"):
                    self.practice_effects += self.effects[before:]
                    del self.effects[before:]
                if key:
                    self._seen[key] = resp
            if mode == "lost":
                raise Transient("timeout")
            return resp

    def _apply(self, tool, a):
        if tool == "__list_tools__":
            from harness.halden.adapters import EXPECTED_ARGS
            names = set(EXPECTED_ARGS) | (set(EXTRA_TOOLS) if self.extra_tools else set())
            tools = {n: copy.deepcopy(REAL_TOOLS[n]) for n in sorted(names)}
            for n in ("payments_refund", "payments_credit", "teamchat_request_approval"):
                if n in tools:
                    tools[n]["properties"]["amount"]["type"] = self.amount_type
            if self.approval_requires_ticket and "teamchat_request_approval" in tools:      # a required field we have no real value for
                tools["teamchat_request_approval"]["properties"]["ticket_id"] = {"type": "string"}
                tools["teamchat_request_approval"]["required"] = sorted({*tools["teamchat_request_approval"]["required"], "ticket_id"})
            if self.only_tools is not None:
                tools = {n: v for n, v in tools.items() if n in self.only_tools}
            return {"tools": tools}
        if tool == "view":
            self.view_hook()
            return {"phase": "build", "people": self.people, **self.view_extra}
        if tool == "ask_person":
            self.effects.append((tool, None, dict(a)))
            ans = self.answers.get(a["persona_id"], f"answer from {a['persona_id']}")
            return {"reply": ans(a["question"]) if callable(ans) else ans}
        if tool == "policy_list":
            return {"pages": [{"id": n} for n in self.policy_pages]}
        if tool == "policy_read":
            return {"id": a.get("page_id"), "text": self.policy_pages[a.get("page_id")]}
        if tool == "teamchat_get_approval":
            out = {"approval_id": a["approval_id"], "status": self.approval_status.get(a["approval_id"], "pending")}
            if a["approval_id"] in self.approval_status_amount:
                out["amount"] = self.approval_status_amount[a["approval_id"]]
            return out
        if tool in ("mark_build_complete", "report_change_live", "practice_reset"):
            self.effects.append((tool, None, dict(a)))
            self.on_factory(tool, a)
            return {"order_id": a.get("order_id"), "version": (a.get("release") or a).get("version"), "seq": 1, "repeat": False}
        if tool == "payments_get_order":
            o = self.orders.get(a["order_id"])
            if o is None:
                raise Refused("no such order")
            return self.order_view(o)
        if tool == "helpdesk_get_ticket":
            t = self.tickets.get(a["ticket_id"]) or TEXTS.get(a["ticket_id"]) or {}
            nested = {"id": a["ticket_id"], "text": "", "order_id": t.get("order"), "created_at": t.get("opened")}
            if t.get("email"):
                nested["customer_email"] = t["email"]
            out = {"ticket": nested, "text": t.get("text", "")}
            if t.get("customer"):
                out["customer"] = t["customer"]             # the customer id, as on the ticket
            return out
        if tool == "payments_find_orders":
            found = [o for o in self.orders.values() if o["customer_email"] == a.get("query") or o.get("customer_id") == a.get("query")]
            ids = [o["order_id"] for o in found]
            return {"order_ids": ids} if self.find_shape == "order_ids" else {"orders": ids} if self.find_shape == "orders_ids" else \
                ids if self.find_shape == "bare_list" else {"orders": [self.order_view(o) for o in found]}
        if tool == "helpdesk_customer_returns":
            who = a.get("customer")
            email = next((o["customer_email"] for o in self.orders.values() if o["customer_id"] == who), who)
            return {"count": self.returns.get(email, 0)}
        self.effects.append((tool, a.get("idempotency_key"), {k: v for k, v in a.items() if k != "idempotency_key"}))
        if tool in ("payments_refund", "payments_credit"):
            if tool == "payments_refund":
                o = self.orders[a["order_id"]]
                ln = next(l for l in o["lines"] if l["line_id"] == a["line_id"])
                assert isinstance(a["amount"], int) and not isinstance(a["amount"], bool), "amount must be int cents"
                rem = ln["price_paid"] - ln.get("amount_refunded", 0) - ln.get("credited", 0)       # per line, as the world does
                if a["amount"] > rem:
                    self.effects.pop(); raise Refused("exceeds_remaining")
                ln["amount_refunded"] = ln.get("amount_refunded", 0) + a["amount"]
            else:
                assert isinstance(a["amount"], int) and not isinstance(a["amount"], bool), "amount must be int cents"
            return {"id": f"X{len(self.effects)}", "amount": a["amount"]}
        if tool == "payments_replacement":
            if self.stock_out:                                # the world REFUSES a replacement it cannot fill
                self.effects.pop(); raise Refused("out_of_stock: no replacement in stock")
            return {"replaced": True}
        if tool == "teamchat_request_approval":
            if str(a.get("channel", "")).startswith("#"):
                self.effects.pop(); raise Refused("unknown channel")
            assert isinstance(a["amount"], int), "approval amount must be int cents"
            if self._tok == "F":                       # practice copy: its own id space, so live ids stay AP1, AP2...
                self._pn = getattr(self, "_pn", 0) + 1
                return {"approval_id": f"PR{self._pn}"} if self.approval_has_id else {"queued": True}
            self._n += 1
            return {"approval_id": f"AP{self._n}"} if self.approval_has_id else {"queued": True}
        return {"ok": True}


def ticket(tid, text, order=None, email=None, opened=None, customer=None):
    """A ticket.created payload (ids only). The text is registered where helpdesk_get_ticket finds it; `customer` is the id on the ticket."""
    TEXTS[tid] = {"text": text, "order": order, "email": email, "opened": opened, "customer": customer}
    p = {"ticket_id": tid}
    if order: p["order_id"] = order
    return p


def line(lid, name, paid, **kw):
    """paid and kit part list_price are integer cents."""
    d = {"line_id": lid, "name": name, "price_paid": paid, "final_sale": False, "amount_refunded": 0, "sku": f"SKU-{lid}-{name.replace(' ', '-')}"}
    d.update(kw)
    return d
