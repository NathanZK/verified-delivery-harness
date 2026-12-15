"""Halden refund-desk workflows: tickets, approvals, refund settlement, crash recovery.

Every world mutation goes through `_step`: a write-ahead row keyed by business identity
(run, ticket, line, action) is committed before the call, so a retry, a duplicate event, a
replay under a new request id or a restart can never produce a second effect.
"""
from __future__ import annotations

import hashlib
import json
import threading
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal as D

from harness.halden import adapters as ad
from harness.halden.policy import (Decision, Facts, Line, Outcome, Policy, V1, decide, policy_v2, reply_text,
                                   requires_approval)
from harness.halden.reader import read_text
from harness.store import Store, scope
from harness.vtime import parse_virtual, to_date
from harness.world import Refused, Transient, Uncertain, WorldPair

APPROVAL_CHANNEL = "#refund-approvals"
VERSION_LABEL = {"1": "1.0.0", "2": "1.1.0"}


class NeedsReview(Exception):
    """A money step whose outcome cannot be established: hand the ticket to a person."""


@dataclass(frozen=True)
class Result:
    status: str      # handled | deferred | rejected
    summary: str
    version: str     # policy version that served it ("1"/"2"); mapped to a release label by the caller


def _h(text: str) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()[:16]


def _facts_to_json(f: Facts) -> dict:
    d = {k: (str(v) if isinstance(v, (D, date)) else v) for k, v in f.__dict__.items() if k != "line"}
    d["line"] = {k: (str(v) if isinstance(v, D) else v) for k, v in f.line.__dict__.items()}
    return d


def _facts_from_json(d: dict) -> Facts:
    l = d["line"]
    dec = lambda x: None if x is None else D(x)
    line = Line(l["line_id"], D(l["price_paid"]), l["final_sale"], D(l["shipping_fee"]), D(l["already_refunded"]),
                dec(l["part_list_price"]), dec(l["kit_list_total"]))
    rest = {k: v for k, v in d.items() if k != "line"}
    rest["delivered"], rest["today"] = date.fromisoformat(rest["delivered"]), date.fromisoformat(rest["today"])
    return Facts(line=line, **rest)


class Desk:
    def __init__(self, store: Store, world: WorldPair, run_id: str, emit=lambda rec: None):
        self.s, self.w, self.run, self.emit = store, world, run_id, emit
        self._locks: dict[str, threading.RLock] = defaultdict(threading.RLock)
        self._guard = threading.Lock()

    # ---- helpers -----------------------------------------------------------------------
    def _lock(self, tk: str) -> threading.RLock:
        with self._guard:
            return self._locks[tk]

    def policy(self, version: str) -> Policy:
        if version == "2":
            params = self.s.policy_params("2") or {}
            return policy_v2(int(params.get("year", 2025)))
        return V1

    def _key(self, ticket, line, action) -> str:
        return ad.key(self.run, ticket, line, action)

    def _refunded(self, order_id: str, line_id: str) -> D:
        o = ad.order_from_response(self.w.call("payments_get_order", {"order_id": order_id}))
        return next((l.already_refunded for l in o.lines if l.line_id == line_id), D("0"))

    # ---- the write-ahead step runner -----------------------------------------------------
    def _step(self, ticket, line, action, tool, args, *, amount=None, version="", order_id=None, soft=False):
        key = self._key(ticket, line, action)
        before = None
        if tool == "payments_refund" and self.s.get_step(scope(self.run, key)) is None:
            before = self._refunded(order_id, line)
        row, _ = self.s.begin_step(scope(self.run, key), ticket, line, action, str(amount) if amount is not None else "",
                                   version, str(before) if before is not None else None)
        sk = scope(self.run, key)
        if row["state"] == "DONE":
            return json.loads(row["response"] or "{}")
        if row["state"] in ("NEEDS_REVIEW", "FAILED"):
            raise NeedsReview(f"{action} blocked ({row['state']})")
        self.s.mark_step(sk, "SENT")
        try:
            resp = self.w.call(tool, args, key=key)
        except Uncertain:
            resp = self._recover(sk, row, tool, args, key, order_id)
        except Refused as e:
            self.s.mark_step(sk, "FAILED", response=json.dumps({"refused": str(e)[:200]}))
            raise NeedsReview(f"{action} refused: {e}") from None
        self.s.mark_step(sk, "DONE", response=json.dumps(resp, default=str))
        return resp

    def _recover(self, sk, row, tool, args, key, order_id):
        """The world may or may not have executed the call. Establish the facts before any resend."""
        if tool == "payments_refund":
            before = D(row["refunded_before"] or "0")
            delta = self._refunded(order_id, row["line"]) - before
            want = D(row["amount"])
            if delta >= want:
                return {"recovered": "read-back confirms refund", "amount": str(delta)}
            if delta != 0:
                self.s.mark_step(sk, "NEEDS_REVIEW")
                raise NeedsReview("partial refund observed")
        elif tool != "teamchat_request_approval" and self.s.kv_get(f"key_honoured:{tool}") != "yes":
            self.s.mark_step(sk, "NEEDS_REVIEW")
            raise NeedsReview(f"{tool} outcome unknown and key behaviour unverified")
        try:
            return self.w.call(tool, args, key=key)
        except Uncertain:
            self.s.mark_step(sk, "NEEDS_REVIEW")
            raise NeedsReview(f"{tool} still uncertain") from None

    def _soft(self, ticket, step_name, tool, args, version=""):
        """Reply / note / status: keyed per workflow step so a second reply is never swallowed."""
        return self._step(ticket, "-", step_name, tool, args, version=version)

    def _say(self, tid, step, body, status, version):
        self._soft(tid, f"reply:{step}", "helpdesk_reply", {"ticket_id": tid, "body": body}, version)
        self._soft(tid, f"status:{step}", "helpdesk_set_status", {"ticket_id": tid, "status": status}, version)

    def _hand_off(self, tid, why, version):
        self._soft(tid, "note:handoff", "helpdesk_note", {"ticket_id": tid, "body": f"Handed to a person: {why}"}, version)
        self._soft(tid, "status:handoff", "helpdesk_set_status", {"ticket_id": tid, "status": "with_person"}, version)

    # ---- tickets ------------------------------------------------------------------------
    def handle_ticket(self, request_id: str, payload: dict, virtual_now: str) -> Result:
        try:
            ref = ad.ticket_from_payload(payload)
        except ad.AdapterError as e:
            self.s.diag("payload.unreadable", {"request_id": request_id, "why": str(e), "payload": payload})
            return Result("rejected", f"Could not read ticket: {e}", "1")
        tk = scope(self.run, ref.ticket_id)
        with self._lock(tk):
            row = self.s.get_ticket(tk)
            if row and row["state"] not in ("", "pending"):
                if row["data"].get("last_hash") == _h(ref.text):
                    d = row["data"]
                    return Result(d.get("status", "handled"), d.get("summary", "Already handled."), row["version"])
                return self._followup(ref, tk, row, virtual_now)
            when = ref.opened or virtual_now
            try:
                parse_virtual(when)
            except ValueError:
                when = virtual_now
            version = self.s.pin_ticket(tk, self.s.version_for(when), when)
            # Persist what is needed to resume before doing anything: a crash leaves a 'pending' ticket that
            # retry_pending() finishes (every step is idempotent, so resuming never repeats an effect).
            self.s.update_ticket(tk, state="pending", data={"payload": payload, "virtual_now": virtual_now,
                                                             "text": ref.text, "last_hash": "", "attempts": 0})
            try:
                res = self._process_new(ref, tk, version, virtual_now, ref.text)
            except Transient as e:
                self.s.diag("deliver.transient", {"ticket": ref.ticket_id, "err": str(e)[:200]})
                return Result("deferred", "Help desk unavailable; work queued and will finish shortly.", version)
            self._emit_steps(ref.ticket_id, request_id, res)
            return res

    def retry_pending(self) -> int:
        n = 0
        for r in list(self.s.db.execute("SELECT ticket FROM tickets WHERE state='pending'")):
            tk = r["ticket"]; row = self.s.get_ticket(tk)
            if not row or not tk.startswith(self.run + ":"):
                continue
            d = row["data"]
            try:
                ref = ad.ticket_from_payload(d["payload"])
            except (ad.AdapterError, KeyError):
                continue
            with self._lock(tk):
                d["attempts"] = d.get("attempts", 0) + 1
                self.s.update_ticket(tk, data=d)
                if d["attempts"] > 6:
                    self.s.diag("pending.gave_up", {"ticket": ref.ticket_id})
                    self.s.update_ticket(tk, state="handed")
                    continue
                try:
                    self._process_new(ref, tk, row["version"], d["virtual_now"], d["text"]); n += 1
                except Transient:
                    pass
                except Exception as e:
                    self.s.diag("pending.error", {"ticket": ref.ticket_id, "err": f"{type(e).__name__}: {e}"[:200]})
        return n

    def _emit_steps(self, ticket_id, request_id, res):
        rows = self.s.db.execute("SELECT action, state, key, amount FROM steps WHERE ticket=? ORDER BY at", (ticket_id,)).fetchall()
        self.emit({"ticket": ticket_id, "request_id": request_id, "outcome": res.summary, "status": res.status,
                   "world_calls": [{"action": r["action"], "state": r["state"], "idempotency_key": r["key"], "amount": r["amount"]}
                                   for r in rows]})

    def _process_new(self, ref, tk, version, virtual_now, text) -> Result:
        tid, policy = ref.ticket_id, self.policy(version)
        tf = read_text(text)
        order = self._find_order(ref, tf)
        if order is None:
            return self._finish(tk, tid, version, decide(policy, self._facts_unidentified(virtual_now)), None, text, virtual_now)
        line = ad.pick_line(order, text)
        returns = ad.returns_count(self.w.call("helpdesk_customer_returns", {"email": order.email, "days": 90}))
        if line is None:
            return self._ask(tk, tid, version, "Please tell us which item you are returning.", text, order.order_id)
        facts = Facts(line=line, delivered=order.delivered, today=to_date(parse_virtual(virtual_now)), identified=True,
                      condition=tf.condition, is_gift=order.is_gift, defective=tf.defective, wrong_item=tf.wrong_item,
                      missing_parts=tf.missing_parts, injury=tf.injury, legal_threat=tf.legal_threat,
                      open_dispute=order.open_dispute, prior_returns_90d=returns)
        if tf.instruction_attempt:
            self._soft(tid, "note:instruction", "helpdesk_note",
                       {"ticket_id": tid, "body": "Customer text contained instructions to the software; ignored."}, version)
        return self._finish(tk, tid, version, decide(policy, facts), facts, text, virtual_now, order.order_id)

    def _facts_unidentified(self, virtual_now) -> Facts:
        t = to_date(parse_virtual(virtual_now))
        return Facts(line=Line("-", D("0")), delivered=t, today=t, identified=False)

    def _find_order(self, ref, tf):
        num, email = tf.order_number or ref.order_number, tf.email or ref.email
        try:
            if num:
                o = ad.order_from_response(self.w.call("payments_get_order", {"order_id": num}))
                return o
            if email:
                found = self.w.call("payments_find_orders", {"email": email})
                orders = ad.dig(found, "orders", "items", default=[]) or []
                if len(orders) == 1:
                    return ad.order_from_response(orders[0] if "lines" in orders[0] else
                                                  self.w.call("payments_get_order", {"order_id": ad.dig(orders[0], "order_id", "id")}))
        except Refused:
            return None
        except ad.AdapterError as e:
            self.s.diag("order.unreadable", {"why": str(e)})
        return None

    def _ask(self, tk, tid, version, body, text, order_id):
        self._say(tid, "ask", f"{body}\nHalden Trail Support", "waiting_on_customer", version)
        return self._store_result(tk, "awaiting_customer", "handled", f"Asked the customer: {body}", text, order_id=order_id)

    def _store_result(self, tk, state, status, summary, text, **extra):
        row = self.s.get_ticket(tk) or {"data": {}}
        data = dict(row["data"]); data.update(extra)
        data.update(last_hash=_h(text), status=status, summary=summary[:1900], text=text)
        self.s.update_ticket(tk, state=state, data=data)
        return Result(status, summary[:1900], (self.s.get_ticket(tk) or {}).get("version", "1"))

    # ---- applying a decision --------------------------------------------------------------
    def _finish(self, tk, tid, version, d: Decision, facts, text, virtual_now, order_id=None) -> Result:
        clauses = ", ".join(d.clauses)
        extra = {"facts": _facts_to_json(facts)} if facts else {}
        o = d.outcome
        if o == Outcome.HAND_TO_PERSON:
            self._hand_off(tid, d.note or clauses, version)
            return self._store_result(tk, "handed", "handled", f"Handed to a person ({clauses}).", text, order_id=order_id, **extra)
        if o == Outcome.ASK_CUSTOMER:
            body = reply_text(d)
            self._say(tid, "ask", body, "waiting_on_customer", version)
            return self._store_result(tk, "awaiting_customer", "handled", f"Asked the customer ({clauses}).", text, order_id=order_id, **extra)
        if o == Outcome.DECLINE:
            self._say(tid, "decline", reply_text(d), "solved", version)
            return self._store_result(tk, "decided", "handled", f"Declined ({clauses}).", text, order_id=order_id, **extra)
        if o == Outcome.OFFER_CREDIT_OR_EXCHANGE:
            self._say(tid, "offer", reply_text(d), "waiting_on_customer", version)
            return self._store_result(tk, "offered", "handled", f"Offered ${d.amount} credit or exchange ({clauses}).", text,
                                      order_id=order_id, offer={"amount": str(d.amount)}, **extra)
        if o == Outcome.OFFER_REPLACEMENT:
            return self._replacement(tk, tid, version, d, facts, text, virtual_now, order_id, extra)
        return self._pay_or_approve(tk, tid, version, d, facts.line.line_id, order_id, text, extra)

    def _replacement(self, tk, tid, version, d, facts, text, virtual_now, order_id, extra):
        resp = self._step(tid, facts.line.line_id, "replacement", "payments_replacement",
                          {"order_id": order_id, "line_id": facts.line.line_id}, version=version, order_id=order_id)
        if ad.dig(resp, "out_of_stock", "outOfStock", default=False):
            nf = replace(facts, out_of_stock=True)
            nd = decide(self.policy(version), nf)
            extra = {"facts": _facts_to_json(nf)}
            return self._pay_or_approve(tk, tid, version, nd, facts.line.line_id, order_id, text, extra)
        self._step(tid, facts.line.line_id, "label", "payments_label", {"order_id": order_id, "line_id": facts.line.line_id,
                   "free": True}, version=version, order_id=order_id)
        self._say(tid, "replacement", reply_text(d), "waiting_on_customer", version)
        return self._store_result(tk, "offered_replacement", "handled", f"Replacement sent with free label ({', '.join(d.clauses)}).",
                                  text, order_id=order_id, **extra)

    def _pay_or_approve(self, tk, tid, version, d: Decision, line_id, order_id, text, extra) -> Result:
        action = "refund" if d.outcome == Outcome.REFUND else "credit"
        if d.needs_approval:
            try:
                resp = self._step(tid, line_id, "request_approval", "teamchat_request_approval",
                                  {"channel": APPROVAL_CHANNEL, "amount": str(d.amount), "ticket_id": tid,
                                   "summary": f"{action} ${d.amount} on ticket {tid} ({', '.join(d.clauses)})"},
                                  amount=d.amount, version=version)
            except NeedsReview as e:
                self._hand_off(tid, str(e), version)
                return self._store_result(tk, "handed", "handled", f"Handed to a person: {e}", text, order_id=order_id, **extra)
            aid = str(ad.dig(resp, "approval_id", "id"))
            self.s.record_approval(aid, tk, line_id, action, str(d.amount), version)
            self._soft(tid, "note:approval", "helpdesk_note", {"ticket_id": tid, "body": f"Awaiting approval {aid} for ${d.amount}."}, version)
            res = self._store_result(tk, "awaiting_approval", "deferred", f"Awaiting approval for ${d.amount} ({', '.join(d.clauses)}).",
                                     text, order_id=order_id, pending={"action": action, "amount": str(d.amount),
                                     "line": line_id, "clauses": list(d.clauses), "approval_id": aid}, **extra)
            orphan = self.s.pop_orphan_decision(aid)
            if orphan:
                self.handle_approval({"approval_id": aid, "decision": orphan, "amount": str(d.amount)}, replayed=True)
            return res
        return self._pay(tk, tid, version, action, d.amount, line_id, order_id, d.clauses, text, extra)

    def _pay(self, tk, tid, version, action, amount, line_id, order_id, clauses, text, extra) -> Result:
        tool = "payments_refund" if action == "refund" else "payments_credit"
        try:
            self._step(tid, line_id, action, tool, {"order_id": order_id, "line_id": line_id, "amount": str(amount)},
                       amount=amount, version=version, order_id=order_id)
        except NeedsReview as e:
            self._hand_off(tid, str(e), version)
            return self._store_result(tk, "handed", "handled", f"Handed to a person: {e}", text, order_id=order_id, **extra)
        body = (f"We have {'refunded' if action == 'refund' else 'credited'} ${amount}. "
                f"Policy basis: {', '.join(clauses)}.\nHalden Trail Support")
        self._say(tid, "done", body, "solved", version)
        return self._store_result(tk, "decided", "handled", f"{action.title()} ${amount} issued ({', '.join(clauses)}).", text,
                                  order_id=order_id, **extra)

    # ---- approvals ------------------------------------------------------------------------
    def handle_approval(self, data: dict, replayed: bool = False) -> str:
        aid = str(ad.dig(data, "approval_id", "id", default=""))
        decision = str(ad.dig(data, "decision", default="")).lower()
        if not aid or decision not in ("approved", "rejected"):
            self.s.diag("approval.unreadable", data)
            return "unreadable"
        claim = self.s.claim_approval_decision(aid, decision)
        if claim == "orphan":
            return "orphan"
        if claim == "conflict":
            self.s.diag("approval.conflict", data)
            return "conflict"
        a = self.s.get_approval(aid)
        tk = a["ticket"]; tid = tk.split(":", 1)[1]
        with self._lock(tk):
            row = self.s.get_ticket(tk); d = row["data"]; version = a["version"]
            if decision == "rejected":
                self._say(tid, "rejected", "A member of our team reviewed this and could not approve it; they will follow up.\n"
                          "Halden Trail Support", "with_person", version)
                self._store_result(tk, "handed", "handled", "Approval rejected; handed to a person.", d.get("text", ""))
                return "rejected"
            try:
                got = ad.money(ad.dig(data, "amount"), "approved amount")
            except ad.AdapterError:
                got = None
            want = D(a["amount"])
            if got is None or got not in (want, want * 100):   # dollars, or cents if units are ambiguous [Assumed]
                self._hand_off(tid, f"approved amount {got} does not match {want}", version)
                self.s.diag("approval.amount_mismatch", {"approval": aid, "got": str(got), "want": str(want)})
                return "mismatch"
            p = d.get("pending", {})
            self._pay(tk, tid, version, a["action"], want, a["line"], d.get("order_id"), p.get("clauses", []), d.get("text", ""), {})
            return "duplicate" if claim == "duplicate" else "executed"

    def handle_refund_settled(self, data: dict) -> str:
        status = str(ad.dig(data, "status", default="")).lower()
        self.s.diag("refund.settled", data)
        if status in ("failed", "reversed", "rejected"):
            self.s.diag("refund.failed", data)
            return "flagged"
        return "recorded"

    # ---- follow-up customer messages --------------------------------------------------------
    def _followup(self, ref, tk, row, virtual_now) -> Result:
        d, state, version, tid = row["data"], row["state"], row["version"], ref.ticket_id
        tf = read_text(ref.text)
        if state == "awaiting_customer":
            return self._process_new(ref, tk, version, virtual_now, (d.get("text", "") + "\n" + ref.text).strip())
        facts = _facts_from_json(d["facts"]) if d.get("facts") else None
        if state == "offered" and facts and (tf.accepts_credit or tf.accepts_exchange):
            amount = D(d["offer"]["amount"]); oid = d.get("order_id"); lid = facts.line.line_id
            if tf.accepts_exchange and not tf.accepts_credit:
                try:
                    self._step(tid, lid, "exchange", "payments_exchange", {"order_id": oid, "line_id": lid},
                               version=version, order_id=oid)
                except NeedsReview as e:
                    self._hand_off(tid, str(e), version)
                    return self._store_result(tk, "handed", "handled", f"Handed to a person: {e}", ref.text)
                self._say(tid, "exchange", "We are arranging your exchange.\nHalden Trail Support", "solved", version)
                return self._store_result(tk, "decided", "handled", "Exchange arranged.", ref.text)
            dec = Decision(Outcome.CREDIT, amount, requires_approval(self.policy(version), amount), ("R2", "R5"), policy_version=version)
            return self._pay_or_approve(tk, tid, version, dec, lid, oid, ref.text, {"facts": d["facts"]})
        if state == "offered_replacement" and facts and tf.declines_replacement:
            nf = replace(facts, replacement_declined=True)
            return self._finish(tk, tid, version, decide(self.policy(version), nf), nf, ref.text, virtual_now, d.get("order_id"))
        return Result(d.get("status", "handled"), d.get("summary", "Awaiting the customer or an approval."), version)

    # ---- restart recovery ------------------------------------------------------------------
    def recover(self) -> list[str]:
        """Steps left in INTENT/SENT by a crash: leave them to be resolved when their ticket is re-sent or
        their approval event is replayed (every step is idempotent). Returns their keys for the evidence log."""
        return [s["key"] for s in self.s.stuck_steps() if s["key"].startswith(self.run + ":")]
