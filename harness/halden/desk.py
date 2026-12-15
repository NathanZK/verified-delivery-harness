"""Halden refund-desk workflows: tickets, approvals, refund settlement, crash recovery.

Every world mutation goes through `_step`: a write-ahead row keyed by business identity
(run, ticket, line, action) is committed before the call. A row found in SENT (a crash, or an
earlier uncertain answer) is never resent blindly: `_recover` first establishes what happened
(refunds are read back against the amount refunded before the call). Retries, duplicate events,
replays under new request ids and restarts therefore cannot repeat an effect.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal as D

from harness.halden import adapters as ad
from harness.halden.policy import (Decision, Facts, Line, Outcome, Policy, V1, decide, policy_v2, reply_text,
                                   requires_approval)
from harness.halden.reader import read_text
from harness.store import Store, prefix_match, scope
from harness.vtime import parse_virtual, to_date
from harness.world import Refused, Transient, Uncertain

APPROVAL_CHANNEL = "#refund-approvals"
NOT_FOUND = re.compile(r"not found|no such|unknown|does not exist|404|no order|no matching", re.I)
SOFT_TOOLS = {"helpdesk_reply", "helpdesk_note", "helpdesk_set_status", "teamchat_post"}
PENDING_GIVE_UP_S = 900
SOFT_MAX_SENDS = 3        # total sends of one reply/note/status step before it is recorded as unconfirmed.0     # an outage must outlast this before we stop retrying and hand the ticket to a person
MONEY_ACTIONS = ("refund", "credit", "exchange", "replacement")


class NeedsReview(Exception):
    """A money step whose outcome cannot be established: hand the ticket to a person."""


class LookupFailed(Exception):
    """The order lookup failed for a reason other than 'not found'; never read as 'no order'."""


@dataclass(frozen=True)
class Result:
    status: str      # handled | deferred | rejected
    summary: str
    version: str     # policy version that served it ("1"/"2"); the caller maps it to a release label
    clauses: tuple = ()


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
    def __init__(self, store: Store, world, run_id: str, emit=lambda rec: None):
        self.s, self.w, self.run, self.emit = store, world, run_id, emit
        self._locks: dict[str, threading.RLock] = defaultdict(threading.RLock)
        self._guard = threading.Lock()

    # ---- helpers -----------------------------------------------------------------------
    def _lock(self, tk: str) -> threading.RLock:
        with self._guard:
            return self._locks[tk]

    def _tid(self, tk: str) -> str:
        return tk[len(scope(self.run, "")):]

    def policy(self, version: str) -> Policy:
        if version == "2":
            params = self.s.policy_params("2", self.run) or {}
            return policy_v2(int(params.get("year", 2025)))
        return V1

    def _key(self, ticket, line, action) -> str:
        return ad.key(self.run, ticket, line, action)

    def _refunded(self, order_id: str, line_id: str) -> D:
        o = ad.order_from_response(self.w.call("payments_get_order", {"order_id": order_id}))
        return next((l.already_refunded for l in o.lines if l.line_id == line_id), D("0"))

    # ---- the write-ahead step runner -----------------------------------------------------
    def _step(self, ticket, line, action, tool, args, *, amount=None, version="", order_id=None):
        key = self._key(ticket, line, action)
        sk = scope(self.run, key)
        before = None
        if tool == "payments_refund" and self.s.get_step(sk) is None:
            before = self._refunded(order_id, line)
        row, _ = self.s.begin_step(sk, scope(self.run, ticket), line, action, str(amount) if amount is not None else "",
                                   version, str(before) if before is not None else None)
        if row["state"] == "DONE":
            return json.loads(row["response"] or "{}")
        if row["state"] in ("NEEDS_REVIEW", "FAILED"):
            raise NeedsReview(f"{action} blocked ({row['state']})")
        try:
            if row["state"] == "SENT":      # a crash or earlier uncertain answer: establish facts before any resend
                resp = self._recover(sk, row, tool, args, key, order_id)
            else:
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
            delta = self._refunded(order_id, row["line"]) - D(row["refunded_before"] or "0")
            if delta == D(row["amount"]):
                return {"recovered": "read-back confirms the refund", "amount": str(delta)}
            if delta != 0:
                self.s.mark_step(sk, "NEEDS_REVIEW")
                raise NeedsReview(f"refund read-back shows {delta}, intended {row['amount']}")
        elif tool in SOFT_TOOLS:
            tries = int(self.s.kv_get(f"softtry:{sk}") or 0)
            if tries >= SOFT_MAX_SENDS - 1:   # the initial send plus the resends make SOFT_MAX_SENDS in all
                return {"unconfirmed": True}   # give up quietly: a customer is never spammed
            try:                               # same key every time; the step stays SENT, so the retry loop tries again later
                return self.w.call(tool, args, key=key)
            except Uncertain as e:             # only ambiguous failures count: a plain 503 means it was not executed
                self.s.kv_set(f"softtry:{sk}", str(tries + 1))
                raise Transient(f"{tool} still uncertain: {e}") from None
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
    def _complete_ref(self, ref: ad.TicketRef) -> ad.TicketRef:
        """A payload that carries only an id: fetch the ticket text from the help desk."""
        if ref.text.strip():
            return ref
        try:
            got = self.w.call("helpdesk_get_ticket", {"ticket_id": ref.ticket_id})
            f = ad.ticket_from_payload(got if ("ticket" in got or "id" in got) else {"ticket": {**got, "id": ref.ticket_id}})
            return replace(f, ticket_id=ref.ticket_id, order_number=ref.order_number or f.order_number,
                           email=ref.email or f.email, opened=ref.opened or f.opened)
        except (Refused, ad.AdapterError):
            return ref

    def handle_ticket(self, request_id: str, payload: dict, virtual_now: str) -> Result:
        try:
            ref = ad.ticket_from_payload(payload)
        except ad.AdapterError as e:
            self.s.diag("payload.unreadable", {"request_id": request_id, "why": str(e), "payload": payload})
            return Result("rejected", f"Could not read ticket: {e}", "1")
        tk = scope(self.run, ref.ticket_id)
        with self._lock(tk):
            row = self.s.get_ticket(tk)
            if row and row["state"] == "pending":       # a retry, or a message that arrived while we were still working
                d = row["data"]; text = d.get("text", "")
                if ref.text and ref.text not in text:
                    text = (text + "\n" + ref.text).strip(); d["text"] = text
                    self.s.update_ticket(tk, data=d)
                return self._attempt(ad.ticket_from_payload(d["payload"]), tk, row["version"], d["virtual_now"], text, request_id)
            if row and row["state"] != "":
                if row["data"].get("last_hash") == _h(ref.text):
                    d = row["data"]
                    return Result(d.get("status", "handled"), d.get("summary", "Already handled."), row["version"], tuple(d.get("clauses", ())))
                return self._followup(ref, tk, row, virtual_now)
            try:
                ref = self._complete_ref(ref)
            except Transient:
                pass
            when = ref.opened or virtual_now
            try:
                parse_virtual(when)
            except ValueError:
                when = virtual_now
            version = self.s.pin_ticket(tk, self.s.version_for(when, self.run), when)
            # Persist what is needed to resume before doing anything: a crash leaves a 'pending' ticket that
            # retry_pending() finishes (every step is idempotent, so resuming never repeats an effect).
            self.s.update_ticket(tk, state="pending", data={"payload": payload, "virtual_now": virtual_now,
                                                             "text": ref.text, "last_hash": "", "attempts": 0})
            return self._attempt(ref, tk, version, virtual_now, ref.text, request_id)

    def _attempt(self, ref, tk, version, virtual_now, text, request_id) -> Result:
        tid = ref.ticket_id
        try:
            res = self._process_new(ref, tk, version, virtual_now, text)
        except Transient as e:
            self.s.diag("deliver.transient", {"ticket": tid, "err": str(e)[:200]})
            return Result("deferred", "Help desk unavailable; work queued and will finish shortly.", version)
        except (LookupFailed, ad.AdapterError, NeedsReview, ValueError, ArithmeticError, KeyError, TypeError) as e:
            # never answer a money question by guessing; malformed world data goes to a person
            self.s.diag("deliver.escalated", {"ticket": tid, "why": str(e)[:200]})
            try:
                self._hand_off(tid, f"could not complete automatically ({str(e)[:120]})", version)
            except Transient:
                return Result("deferred", "Escalation queued.", version)
            res = self._store_result(tk, "handed", "handled", "Handed to a person: could not complete automatically.", text)
        self._emit_steps(tid, request_id, res)
        return res

    def retry_pending(self) -> int:
        """Finish tickets left pending by an outage or a crash, then approved approvals whose money step is not done."""
        n = 0
        prefix = scope(self.run, "")
        frag, params = prefix_match("ticket", prefix)
        for r in list(self.s.db.execute(f"SELECT ticket FROM tickets WHERE state='pending' AND {frag}", params)):
            tk = r["ticket"]; row = self.s.get_ticket(tk)
            if not row:
                continue
            d = row["data"]
            try:
                ref = ad.ticket_from_payload(d["payload"])
            except (ad.AdapterError, KeyError):
                continue
            with self._lock(tk):
                d["attempts"] = d.get("attempts", 0) + 1
                d.setdefault("since", time.time())
                self.s.update_ticket(tk, data=d)
                money_done = self.s.db.execute(
                    "SELECT 1 FROM steps WHERE ticket=? AND state='DONE' AND action IN ('refund','credit','exchange','replacement')",
                    (tk,)).fetchone()
                if time.time() - d["since"] > PENDING_GIVE_UP_S and not money_done:   # never abandon a ticket whose money already moved
                    self.s.diag("pending.gave_up", {"ticket": ref.ticket_id})
                    try:
                        self._hand_off(ref.ticket_id, "automatic processing kept failing", row["version"])
                        self.s.update_ticket(tk, state="handed")
                    except (Transient, NeedsReview):
                        pass
                    continue
                try:
                    res = self._attempt(ref, tk, row["version"], d["virtual_now"], d.get("text", ref.text), "retry")
                except Exception as e:           # one bad ticket must never block the others
                    self.s.diag("pending.error", {"ticket": ref.ticket_id, "err": f"{type(e).__name__}: {e}"[:200]})
                    continue
                if res.status != "deferred":
                    n += 1
        for a in self.s.approvals_with_decision(prefix):
            try:
                row = self.s.get_ticket(a["ticket"])
                if row and row["state"] in ("awaiting_approval", "pending"):     # decided but not yet applied
                    self._apply_approval(a["approval_id"], a["decision"], a["decided_amount"], "duplicate")
            except Exception as e:
                self.s.diag("approval.resume_error", {"approval": a["approval_id"], "err": f"{type(e).__name__}: {e}"[:200]})
        return n

    def _emit_steps(self, ticket_id, request_id, res):
        rows = self.s.db.execute("SELECT action, state, key, amount FROM steps WHERE ticket=? ORDER BY at",
                                 (scope(self.run, ticket_id),)).fetchall()
        self.emit({"ticket": ticket_id, "request_id": request_id, "outcome": res.summary, "status": res.status,
                   "clauses": list(res.clauses),
                   "world_calls": [{"action": r["action"], "state": r["state"], "idempotency_key": r["key"], "amount": r["amount"]}
                                   for r in rows]})

    def _process_new(self, ref, tk, version, virtual_now, text) -> Result:
        tid, policy = ref.ticket_id, self.policy(version)
        tf = read_text(text)
        order = self._find_order(ref, tf)
        if order is None:
            return self._finish(tk, tid, version, decide(policy, self._facts_unidentified(virtual_now, tf)), None, text, virtual_now)
        line = ad.pick_line(order, text)
        returns = ad.returns_count(self.w.call("helpdesk_customer_returns", {"email": order.email, "days": 90}))
        if line is None:     # R11 hand-offs do not depend on which item: check them before asking
            probe = Facts(line=Line("-", D("0")), delivered=order.delivered, today=to_date(parse_virtual(virtual_now)), identified=True,
                          injury=tf.injury, legal_threat=tf.legal_threat, open_dispute=order.open_dispute, prior_returns_90d=returns)
            pd = decide(policy, probe)
            if pd.outcome == Outcome.HAND_TO_PERSON:
                return self._finish(tk, tid, version, pd, probe, text, virtual_now, order.order_id)
            return self._ask(tk, tid, version, "Please tell us which item you are returning.", text, order.order_id)
        facts = Facts(line=line, delivered=order.delivered, today=to_date(parse_virtual(virtual_now)), identified=True,
                      condition=tf.condition, is_gift=order.is_gift, defective=tf.defective, wrong_item=tf.wrong_item,
                      missing_parts=tf.missing_parts, replacement_declined=tf.declines_replacement, injury=tf.injury, legal_threat=tf.legal_threat,
                      open_dispute=order.open_dispute, prior_returns_90d=returns)
        if tf.instruction_attempt:
            self._soft(tid, "note:instruction", "helpdesk_note",
                       {"ticket_id": tid, "body": "Customer text contained instructions to the software; ignored."}, version)
        return self._finish(tk, tid, version, decide(policy, facts), facts, text, virtual_now, order.order_id)

    def _facts_unidentified(self, virtual_now, tf) -> Facts:
        t = to_date(parse_virtual(virtual_now))
        return Facts(line=Line("-", D("0")), delivered=t, today=t, identified=False, injury=tf.injury, legal_threat=tf.legal_threat)

    def _find_order(self, ref, tf):
        num, email = ref.order_number or tf.order_number, ref.email or tf.email   # structured payload fields beat text
        if num:
            try:
                return ad.order_from_response(self.w.call("payments_get_order", {"order_id": num}))
            except Refused as e:
                if not NOT_FOUND.search(str(e)):
                    raise LookupFailed(f"order lookup refused: {str(e)[:100]}") from None
        if email:
            try:
                found = self.w.call("payments_find_orders", {"email": email})
            except Refused as e:
                if NOT_FOUND.search(str(e)):
                    return None
                raise LookupFailed(f"order search refused: {str(e)[:100]}") from None
            orders = ad.dig(found, "orders", "items", default=[]) or []
            if len(orders) == 1:
                o = orders[0]
                return ad.order_from_response(o if "lines" in o else self.w.call("payments_get_order", {"order_id": ad.dig(o, "order_id", "id")}))
        return None

    def _ask(self, tk, tid, version, body, text, order_id):
        self._say(tid, "ask:line", f"{body}\nHalden Trail Support", "waiting_on_customer", version)
        return self._store_result(tk, "awaiting_customer", "handled", f"Asked the customer: {body}", text, order_id=order_id)

    def _store_result(self, tk, state, status, summary, text, clauses=(), **extra):
        row = self.s.get_ticket(tk) or {"data": {}}
        data = dict(row["data"]); data.update(extra)
        data.update(last_hash=_h(text), status=status, summary=summary[:1900], text=text, clauses=list(clauses))
        self.s.update_ticket(tk, state=state, data=data)
        return Result(status, summary[:1900], (self.s.get_ticket(tk) or {}).get("version", "1"), tuple(clauses))

    def _result_from_ticket(self, tk) -> Result:
        row = self.s.get_ticket(tk); d = row["data"]
        return Result(d.get("status", "handled"), d.get("summary", ""), row["version"], tuple(d.get("clauses", ())))

    # ---- applying a decision --------------------------------------------------------------
    def _finish(self, tk, tid, version, d: Decision, facts, text, virtual_now, order_id=None) -> Result:
        clauses = ", ".join(d.clauses)
        extra = {"facts": _facts_to_json(facts)} if facts else {}
        o = d.outcome
        if o == Outcome.HAND_TO_PERSON:
            self._hand_off(tid, d.note or clauses, version)
            return self._store_result(tk, "handed", "handled", f"Handed to a person ({clauses}).", text, d.clauses, order_id=order_id, **extra)
        if o == Outcome.ASK_CUSTOMER:
            self._say(tid, "ask:" + "+".join(d.clauses), reply_text(d), "waiting_on_customer", version)
            return self._store_result(tk, "awaiting_customer", "handled", f"Asked the customer ({clauses}).", text, d.clauses, order_id=order_id, **extra)
        if o == Outcome.DECLINE:
            self._say(tid, "decline", reply_text(d), "solved", version)
            return self._store_result(tk, "decided", "handled", f"Declined ({clauses}).", text, d.clauses, order_id=order_id, **extra)
        if o == Outcome.OFFER_CREDIT_OR_EXCHANGE:
            self._say(tid, "offer", reply_text(d), "waiting_on_customer", version)
            return self._store_result(tk, "offered", "handled", f"Offered ${d.amount} credit or exchange ({clauses}).", text, d.clauses,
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
            return self._pay_or_approve(tk, tid, version, nd, facts.line.line_id, order_id, text, {"facts": _facts_to_json(nf)})
        self._step(tid, facts.line.line_id, "label", "payments_label", {"order_id": order_id, "line_id": facts.line.line_id,
                   "free": True}, version=version, order_id=order_id)
        self._say(tid, "replacement", reply_text(d), "waiting_on_customer", version)
        return self._store_result(tk, "offered_replacement", "handled", f"Replacement sent with free label ({', '.join(d.clauses)}).",
                                  text, d.clauses, order_id=order_id, **extra)

    def _pay_or_approve(self, tk, tid, version, d: Decision, line_id, order_id, text, extra) -> Result:
        action = "refund" if d.outcome == Outcome.REFUND else "credit"
        if not d.needs_approval:
            return self._pay(tk, tid, version, action, d.amount, line_id, order_id, d.clauses, text, extra)
        try:
            resp = self._step(tid, line_id, "request_approval", "teamchat_request_approval",
                              {"channel": APPROVAL_CHANNEL, "amount": str(d.amount), "ticket_id": tid,
                               "summary": f"{action} ${d.amount} on ticket {tid} ({', '.join(d.clauses)})"},
                              amount=d.amount, version=version)
        except NeedsReview as e:
            self._hand_off(tid, str(e), version)
            return self._store_result(tk, "handed", "handled", f"Handed to a person: {e}", text, order_id=order_id, **extra)
        aid = ad.dig(resp, "approval_id", "id")
        if aid is None:
            raise ad.AdapterError("approval response carried no approval id")
        aid = str(aid)
        sa = scope(self.run, aid)
        # Everything needed to execute the decision is stored on the approval before anything else can fail,
        # so a decision that arrives while a later step is retrying can still be executed.
        self.s.record_approval(sa, tk, line_id, action, str(d.amount), version,
                               extra={"order_id": order_id, "clauses": list(d.clauses), "raw_id": aid})
        self._store_result(tk, "pending", "deferred", f"Awaiting approval for ${d.amount} ({', '.join(d.clauses)}).", text, d.clauses,
                           order_id=order_id, pending={"action": action, "amount": str(d.amount), "line": line_id,
                                                       "approval_id": aid}, **extra)
        early = self.s.pop_orphan_decision(sa)
        if early:                                         # the decision arrived before we recorded the approval
            self.handle_approval({"approval_id": aid, "decision": early[0], "amount": early[1]})
            return self._result_from_ticket(tk)
        self._soft(tid, "note:approval", "helpdesk_note", {"ticket_id": tid, "body": f"Awaiting approval {aid} for ${d.amount}."}, version)
        cur = self.s.get_approval(sa)
        if cur["decision"]:                               # decided while the note was being written
            self._apply_approval(sa, cur["decision"], str(d.amount), "duplicate")
            return self._result_from_ticket(tk)
        return self._store_result(tk, "awaiting_approval", "deferred", f"Awaiting approval for ${d.amount} ({', '.join(d.clauses)}).",
                                  text, d.clauses, order_id=order_id, pending={"action": action, "amount": str(d.amount),
                                  "line": line_id, "approval_id": aid}, **extra)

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
        return self._store_result(tk, "decided", "handled", f"{action.title()} ${amount} issued ({', '.join(clauses)}).", text, clauses,
                                  order_id=order_id, **extra)

    # ---- approvals ------------------------------------------------------------------------
    def handle_approval(self, data: dict, replayed: bool = False) -> str:
        aid = str(ad.dig(data, "approval_id", "id", default=""))
        decision = str(ad.dig(data, "decision", default="")).lower()
        if not aid or decision not in ("approved", "rejected"):
            self.s.diag("approval.unreadable", data)
            return "unreadable"
        sa = scope(self.run, aid)
        amt = ad.dig(data, "amount")
        claim = self.s.claim_approval_decision(sa, decision, None if amt is None else str(amt))
        if claim == "orphan":
            return "orphan"
        if claim == "conflict":
            self.s.diag("approval.conflict", data)
            return "conflict"
        return self._apply_approval(sa, decision, amt, claim)

    def _apply_approval(self, sa, decision, amt, claim) -> str:
        a = self.s.get_approval(sa)
        tk = a["ticket"]; tid = self._tid(tk); extra = a["extra"]; version = a["version"]
        with self._lock(tk):
            row = self.s.get_ticket(tk); d = row["data"] if row else {}
            text = d.get("text", "")
            if decision == "rejected":
                self._say(tid, "rejected", "A member of our team reviewed this and could not approve it; they will follow up.\n"
                          "Halden Trail Support", "with_person", version)
                self._store_result(tk, "handed", "handled", "Approval rejected; handed to a person.", text)
                return "rejected"
            try:
                got = ad.money(amt, "approved amount")
            except ad.AdapterError:
                got = None
            want = D(a["amount"])
            if got is None or got not in (want, want * 100):   # dollars, or cents if units are ambiguous [Assumed]
                self._hand_off(tid, f"approved amount {got} does not match {want}", version)
                self.s.diag("approval.amount_mismatch", {"approval": a["extra"].get("raw_id"), "got": str(got), "want": str(want)})
                self._store_result(tk, "handed", "handled", "Approval amount mismatch; handed to a person.", text)
                return "mismatch"
            self._pay(tk, tid, version, a["action"], want, a["line"], extra.get("order_id"), tuple(extra.get("clauses", ())), text, {})
            return "duplicate" if claim == "duplicate" else "executed"

    def handle_refund_settled(self, data: dict) -> str:
        status = str(ad.dig(data, "status", default="")).lower()
        rid = str(ad.dig(data, "refund_id", "id", default=""))
        self.s.diag("refund.settled", data)
        if status in ("failed", "reversed", "rejected"):
            self.s.diag("refund.failed", data)
            frag, params = prefix_match("key", scope(self.run, ""))
            for st in self.s.db.execute(f"SELECT key, ticket, response FROM steps WHERE action='refund' AND {frag}", params):
                try:
                    stored = json.loads(st["response"] or "{}")
                except ValueError:
                    stored = {}
                if rid and rid in {str(stored.get("id")), str(stored.get("refund_id"))}:
                    self.s.flag_step(st["key"], "NEEDS_REVIEW")
                    try:
                        self._hand_off(self._tid(st["ticket"]), f"refund {rid} settled as {status}", "")
                    except Transient:
                        pass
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
            # The replacement already shipped: refunding as well would pay twice. A person settles it.
            self._hand_off(tid, "customer declined the replacement after it shipped; no refund issued automatically", version)
            return self._store_result(tk, "handed", "handled", "Handed to a person: replacement already shipped, customer now wants a refund.", ref.text)
        return Result(d.get("status", "handled"), d.get("summary", "Awaiting the customer or an approval."), version)
