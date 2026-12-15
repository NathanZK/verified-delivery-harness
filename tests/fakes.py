"""In-memory stand-in for the Sim Hours world, for automated tests only.

It reports the assumed field names used by harness.halden.adapters and can inject failures:
"503" (raised before the effect), "lost" (effect applied, response lost), "drop" (lost before the effect), "refuse".
Real-contract shapes: every money field is an integer number of US cents, ticket.created deliveries carry only ids
(the text comes from helpdesk_get_ticket, whose nested ticket.text is empty), channels have no leading '#'.
"""
from __future__ import annotations

import threading
from decimal import Decimal as D

from harness.world import Refused, Transient, Unavailable, WorldPair


TEXTS: dict[str, dict] = {}     # ticket id -> what helpdesk_get_ticket reports; filled by ticket() or fw.tickets


class FakeWorld:
    def __init__(self, honours_keys=True):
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
        self.practice_effects = []                   # service effects made with the factory (practice) token
        self.approval_has_id = True
        self._tok = None

    # -- data ---------------------------------------------------------------------------
    def add_order(self, order_id, email, delivered, lines, shipping=0, gift=False, dispute=False, returns=0):
        self.orders[order_id] = {"order_id": order_id, "customer_email": email, "gift": gift, "delivered_at": delivered,
                                 "shipping_fee": shipping, "open_dispute": dispute, "lines": lines}
        self.returns[email] = returns

    def pair(self, **kw):
        return WorldPair("https://fake", "F", "A", transport=self.transport, sleep=lambda s: None, **kw)

    # -- helpers --------------------------------------------------------------------------
    def effects_of(self, tool):
        return [e for e in self.effects if e[0] == tool]

    def transport(self, token, tool, args):
        with self._lock:
            self.calls.append((token, tool, dict(args)))
            mode = (self.fail.get(tool) or [None])
            mode = self.fail[tool].pop(0) if self.fail.get(tool) else None
            key = args.get("idempotency_key")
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
            from harness.halden.adapters import EXPECTED_ARGS, WITH_KEY
            def prop(n, x):
                return {"type": self.amount_type} if x == "amount" else {}
            tools = {n: {"type": "object", "properties": {x: prop(n, x) for x in (args | ({"idempotency_key"} if n in WITH_KEY else set()))},
                         "required": sorted(args)} for n, args in EXPECTED_ARGS.items()}
            if "teamchat_request_approval" in tools and not self.approval_requires_ticket:
                tools["teamchat_request_approval"]["required"] = ["amount", "channel", "summary"]   # ticket_id optional by default
            if self.extra_tools:
                tools["teamchat_post"] = {"type": "object", "properties": {"channel": {}, "text": {}, "idempotency_key": {}}, "required": ["channel", "text"]}
                tools["teamchat_get_approval"] = {"type": "object", "properties": {"approval_id": {}}, "required": ["approval_id"]}
                tools["policy_list"] = {"type": "object", "properties": {}}
                tools["policy_read"] = {"type": "object", "properties": {"id": {}}, "required": ["id"]}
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
            return {"id": a.get("id"), "text": self.policy_pages[a.get("id")]}
        if tool == "teamchat_get_approval":
            return {"approval_id": a["approval_id"], "status": "pending"}
        if tool in ("mark_build_complete", "report_change_live", "practice_reset"):
            self.effects.append((tool, None, dict(a)))
            self.on_factory(tool, a)
            return {"order_id": a.get("order_id"), "version": (a.get("release") or a).get("version"), "seq": 1, "repeat": False}
        if tool == "payments_get_order":
            o = self.orders.get(a["order_id"])
            if o is None:
                raise Refused("no such order")
            return o
        if tool == "helpdesk_get_ticket":
            t = self.tickets.get(a["ticket_id"]) or TEXTS.get(a["ticket_id"]) or {}
            nested = {"id": a["ticket_id"], "text": "", "order_id": t.get("order"), "created_at": t.get("opened")}
            if t.get("email"):
                nested["customer_email"] = t["email"]
            return {"ticket": nested, "text": t.get("text", "")}
        if tool == "payments_find_orders":
            return {"orders": [o for o in self.orders.values() if o["customer_email"] == a.get("email")]}
        if tool == "helpdesk_customer_returns":
            return {"count": self.returns.get(a.get("email"), 0)}
        self.effects.append((tool, a.get("idempotency_key"), {k: v for k, v in a.items() if k != "idempotency_key"}))
        if tool in ("payments_refund", "payments_credit"):
            if tool == "payments_refund":
                o = self.orders[a["order_id"]]
                ln = next(l for l in o["lines"] if l["line_id"] == a["line_id"])
                assert isinstance(a["amount"], int) and not isinstance(a["amount"], bool), "amount must be int cents"
                rem = ln["price_paid"] + o["shipping_fee"] - ln.get("amount_refunded", 0)
                if a["amount"] > rem:
                    self.effects.pop(); raise Refused("over remaining")
                ln["amount_refunded"] = ln.get("amount_refunded", 0) + a["amount"]
            else:
                assert isinstance(a["amount"], int) and not isinstance(a["amount"], bool), "amount must be int cents"
            return {"id": f"X{len(self.effects)}", "amount": a["amount"]}
        if tool == "payments_replacement":
            return {"out_of_stock": self.stock_out}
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


def ticket(tid, text, order=None, email=None, opened=None):
    """A ticket.created payload (ids only). The text is registered where helpdesk_get_ticket finds it."""
    TEXTS[tid] = {"text": text, "order": order, "email": email, "opened": opened}
    p = {"ticket_id": tid}
    if order: p["order_id"] = order
    return p


def line(lid, name, paid, **kw):
    """paid and kit part list_price are integer cents."""
    d = {"line_id": lid, "name": name, "price_paid": paid, "final_sale": False, "amount_refunded": 0}
    d.update(kw)
    return d
