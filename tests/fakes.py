"""In-memory stand-in for the Sim Hours world, for automated tests only.

It reports the assumed field names used by harness.halden.adapters and can inject failures:
"503" (raised before the effect), "lost" (effect applied, response lost), "refuse".
"""
from __future__ import annotations

import threading
from decimal import Decimal as D

from harness.world import Refused, Transient, Unavailable, WorldPair


class FakeWorld:
    def __init__(self, honours_keys=True):
        self.orders, self.returns = {}, {}
        self.effects, self.calls = [], []
        self.fail: dict[str, list[str]] = {}
        self.honours = honours_keys
        self._seen: dict[str, dict] = {}
        self._n = 0
        self._lock = threading.Lock()
        self.stock_out = False
        self.view_hook = lambda: None
        self.on_factory = lambda tool, a: None

    # -- data ---------------------------------------------------------------------------
    def add_order(self, order_id, email, delivered, lines, shipping="0", gift=False, dispute=False, returns=0):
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
                if key:
                    self._seen[key] = resp
            if mode == "lost":
                raise Transient("timeout")
            return resp

    def _apply(self, tool, a):
        if tool == "__list_tools__":
            from harness.halden.adapters import EXPECTED_ARGS, WITH_KEY
            return {"tools": {n: {"type": "object", "properties": {a: {} for a in (args | ({"idempotency_key"} if n in WITH_KEY else set()))},
                                  "required": sorted(args)} for n, args in EXPECTED_ARGS.items()}}
        if tool == "view":
            self.view_hook()
            return {"phase": "build", "people": [{"id": p, "name": p} for p in ("rosa", "tomas", "ivy", "sam")]}
        if tool == "ask_person":
            self.effects.append((tool, None, dict(a)))
            return {"reply": f"answer from {a['persona_id']}"}
        if tool in ("mark_build_complete", "report_change_live", "practice_reset"):
            self.effects.append((tool, None, dict(a)))
            self.on_factory(tool, a)
            return {"order_id": a.get("order_id"), "version": (a.get("release") or a).get("version"), "seq": 1, "repeat": False}
        if tool == "payments_get_order":
            o = self.orders.get(a["order_id"])
            if o is None:
                raise Refused("no such order")
            return o
        if tool == "payments_find_orders":
            return {"orders": [o for o in self.orders.values() if o["customer_email"] == a.get("email")]}
        if tool == "helpdesk_customer_returns":
            return {"count": self.returns.get(a.get("email"), 0)}
        self.effects.append((tool, a.get("idempotency_key"), {k: v for k, v in a.items() if k != "idempotency_key"}))
        if tool in ("payments_refund", "payments_credit"):
            if tool == "payments_refund":
                o = self.orders[a["order_id"]]
                ln = next(l for l in o["lines"] if l["line_id"] == a["line_id"])
                rem = D(str(ln["price_paid"])) + D(str(o["shipping_fee"])) - D(str(ln.get("amount_refunded", "0")))
                if D(a["amount"]) > rem:
                    self.effects.pop(); raise Refused("over remaining")
                ln["amount_refunded"] = str(D(str(ln.get("amount_refunded", "0"))) + D(a["amount"]))
            return {"id": f"X{len(self.effects)}", "amount": a["amount"]}
        if tool == "payments_replacement":
            return {"out_of_stock": self.stock_out}
        if tool == "teamchat_request_approval":
            self._n += 1
            return {"approval_id": f"AP{self._n}"}
        return {"ok": True}


def ticket(tid, text, order=None, email=None, opened=None):
    t = {"id": tid, "body": text}
    if order: t["order_number"] = order
    if email: t["customer_email"] = email
    if opened: t["created_at"] = opened
    return {"ticket": t}


def line(lid, name, paid, **kw):
    d = {"line_id": lid, "name": name, "price_paid": str(paid), "final_sale": False, "amount_refunded": "0"}
    d.update(kw)
    return d
