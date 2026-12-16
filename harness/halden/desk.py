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
from harness.vtime import local_date, parse_virtual
from harness.world import MONEY, Refused, Transient, Uncertain, inner_failure, peel_action

APPROVAL_CHANNEL = "refund-approvals"
PRACTICE_APPROVAL_CENTS = 100   # amount of the build-phase practice approval (product.practice)
NOT_FOUND = re.compile(r"not found|no such|unknown|does not exist|404|no order|no matching", re.I)
# A refusal that says the TOOL or the CALL is wrong (a capability / integration failure) is never "the order does not exist".
_CAPABILITY = re.compile(r"unknown[_ ]tool|no such tool|invalid[_ ]args|invalid[_ ]argument|forbidden|unauthori[sz]ed|permission|run[_ ]ended|"
                         r"not[_ ]allowed|bad[_ ]request|unsupported|schema|check arguments|rate[_ ]limit", re.I)
_NOT_FOUND_CODE = re.compile(r"not_found|no_such_(?:order|ticket|customer|item|line)|unknown_(?:order|ticket|customer|item|line|id)|"
                             r"does_not_exist|no_(?:order|match)", re.I)


_SEARCH_KEYS = ("order_ids", "orders", "ids", "items", "result")


def _search_hits(found) -> list:
    """The orders an order search found. A bare list, or an object whose first present key among _SEARCH_KEYS holds a list (possibly empty),
    or an empty object (nothing found) are the recognised shapes. Anything else is an integration failure, never 'no orders'."""
    if isinstance(found, list):
        return found
    if isinstance(found, dict):
        if not found:
            return []
        for k in _SEARCH_KEYS:
            v = found.get(k)
            if v is not None:
                if isinstance(v, list):
                    return v
                break
    raise LookupFailed("order search answered in a shape we do not recognise")


def is_not_found(e: BaseException) -> bool:
    """Is this refusal the world saying the thing we looked up does not exist?  With a machine-readable code, only a recognised not-found
    code counts; without one, the message must say so and must not describe a missing tool or bad arguments."""
    code = getattr(e, "code", None)
    if code:
        return not _CAPABILITY.search(code) and bool(_NOT_FOUND_CODE.search(code))
    text = str(e)
    return not _CAPABILITY.search(text) and bool(NOT_FOUND.search(text))
APPROVAL_POLL_AFTER_S = 45.0     # real seconds an approval may wait for its webhook (~20 virtual minutes decide, retries by +2 min) before we ask
APPROVAL_POLL_EVERY_S = 20.0     # and how often we ask about each still-open approval afterwards
SOFT_TOOLS = {"helpdesk_reply", "helpdesk_note", "helpdesk_set_status", "teamchat_post"}
PENDING_GIVE_UP_S = 900
SOFT_MAX_SENDS = 3        # total sends of one reply/note/status step before it is recorded as unconfirmed.0     # an outage must outlast this before we stop retrying and hand the ticket to a person
MONEY_ACTIONS = ("refund", "credit", "exchange", "replacement")
UNCERTAIN_MAX_RESENDS = 3   # uncertain resends of one money step before a person takes over
FAMILY = {"refund": "money", "credit": "money", "replacement": "replacement", "label": "replacement", "exchange": "exchange"}


class NeedsReview(Exception):
    """A money step whose outcome cannot be established: hand the ticket to a person."""


class TextUnavailable(Exception):
    """The help desk gave a definite refusal, or an empty message: the ticket text can never be read."""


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


def _new_part(old: str, new: str) -> str | None:
    """What a re-fetched ticket text adds to the text already decided on: None when it adds nothing (identical, or contained in it,
    e.g. the first fetch carried an injected notice the re-send no longer has); the appended part when it extends it; else all of it."""
    o, n = " ".join((old or "").split()), " ".join((new or "").split())
    if not n or n in o:
        return None
    if o and n.startswith(o):
        return n[len(o):].strip()
    seen = [x for x in (" ".join(l.split()) for l in (old or "").splitlines()) if x]
    fresh = []
    for line in (" ".join(l.split()) for l in new.splitlines()):
        if not line or line in seen:
            continue                                        # a line the customer already sent
        pre = max((x for x in seen if line.startswith(x)), key=len, default="")
        fresh.append(line[len(pre):].strip())               # a line that continues one already sent: only its new words
    return " ".join(x for x in fresh if x) or None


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
            return policy_v2(int(params.get("year", 2025)), inclusive=params.get("approval_inclusive") is True)
        return V1

    def _key(self, ticket, line, action) -> str:
        return ad.key(self.run, ticket, line, action)

    def _refunded(self, order_id: str, line_id: str) -> D:
        o = self._order_view(self.w.call("payments_get_order", {"order_id": order_id}))
        if line_id.upper() == ad.SHIP:
            return o.shipping_refunded
        return next((l.already_refunded for l in o.lines if l.line_id == line_id), D("0"))

    def _order(self, order_id: str) -> ad.OrderView:
        try:
            return self._order_view(self.w.call("payments_get_order", {"order_id": order_id}))
        except Refused as e:
            raise ad.AdapterError(f"order lookup refused: {str(e)[:100]}") from None

    def _line_sku(self, order_id: str, line_id: str):
        return next((l.sku for l in self._order(order_id).lines if l.line_id == line_id), None)

    def _customer(self, tk: str, order_id: str) -> str:
        """Who receives a store credit: the customer id on the ticket (for a gift, the recipient), else the order's customer id.
        Never guessed and never an email: no id at all is an AdapterError (the desk escalates)."""
        fetched = ((self.s.get_ticket(tk) or {}).get("data") or {}).get("fetched") or {}
        order = self._order(order_id)
        who = fetched.get("customer") or order.customer      # payments_credit takes "the customer id": an email address is never sent in its place
        if not who:
            raise ad.AdapterError("no customer id for the credit")
        return who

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
            return peel_action(json.loads(row["response"] or "{}"), tool)       # rows written before the wrapper was peeled hold it whole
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
            if tool == "payments_replacement" and "out_of_stock" in str(e).lower():
                # The world REFUSES a replacement it cannot fill: a definite, repeatable answer (R3 then refunds), not a failure.
                resp = {"out_of_stock": True}
                self.s.mark_step(sk, "DONE", response=json.dumps(resp))
                return resp
            self.s.mark_step(sk, "FAILED", response=json.dumps({"refused": str(e)[:200]}))
            raise NeedsReview(f"{action} refused: {e}") from None
        # The wrapper's own ok is not the service's confirmation of a money action: a result that says it failed, carries an error, or (for a
        # refund or credit) confirms nothing at all is never recorded as done, and so never reaches a customer as "refunded".
        bad = inner_failure(resp, tool) if tool in MONEY and isinstance(resp, dict) else None
        if bad is None and tool in ("payments_refund", "payments_credit") and not resp:
            resp = self._confirm_empty(sk, row, tool, action, order_id)       # ambiguous, not a refusal: the money may have moved
        if bad is not None:
            self.s.mark_step(sk, "FAILED", response=json.dumps({"refused": bad[1][:200]}))
            raise NeedsReview(f"{action} refused: {bad[1]}")
        self.s.mark_step(sk, "DONE", response=json.dumps(resp, default=str))
        return resp

    def _confirm_empty(self, sk, row, tool, action, order_id):
        """A refund or credit answered ok with nothing in it. That is not a refusal: it may well have executed. A refund is read back (the order's
        refunded amount against what was intended); anything the read-back cannot confirm stays NEEDS_REVIEW (never retried, never told to the
        customer) with wording that says it may have happened, so nobody repeats it by hand."""
        detail = "a credit cannot be read back"
        if tool == "payments_refund":
            delta = self._refunded(order_id, row["line"]) - D(row["refunded_before"] or "0")
            if delta == D(row["amount"]):
                return {"recovered": "read-back confirms the refund", "amount": str(delta)}
            detail = f"the order shows {delta} refunded against {row['amount']} intended"
        self.s.mark_step(sk, "NEEDS_REVIEW")
        raise NeedsReview(f"{action} unconfirmed: the answer confirmed nothing and {detail}; it may have executed, so check the order's "
                          "refunded and credited amounts before acting")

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
        # Every mutating call carries an idempotency key, so resending with the SAME key is safe; a lost response never means "failed".
        try:
            return self.w.call(tool, args, key=key)
        except Uncertain as e:
            n = int(self.s.kv_get(f"uncertain:{sk}") or 0) + 1
            self.s.kv_set(f"uncertain:{sk}", n)
            if n >= UNCERTAIN_MAX_RESENDS:
                self.s.mark_step(sk, "NEEDS_REVIEW")
                raise NeedsReview(f"{tool} still uncertain after {n} resends") from None
            raise Transient(f"{tool} still uncertain: {e}") from None   # step stays SENT; retry_pending tries again

    def _claim(self, tk, order_id, line_id, family) -> str | None:
        """Claim (order, line, action family) for this ticket. None when this ticket may proceed, else the holding ticket."""
        op = scope(self.run, json.dumps([order_id, line_id, family]))
        holder, _ = self.s.claim_op(op, self.run, str(order_id), str(line_id), family, tk)
        return None if holder == tk else holder

    def _finish_op(self, order_id, line_id, family):
        self.s.finish_op(scope(self.run, json.dumps([order_id, line_id, family])), "done")

    def _duplicate(self, tk, tid, version, order_id, family, text, extra) -> Result:
        why = f"another ticket already has {family} for this item"
        self.s.diag("duplicate.blocked", {"ticket": tid, "order": order_id, "family": family})
        self._hand_off(tid, why, version)
        return self._store_result(tk, "handed", "handled", f"Handed to a person: {why}.", text, order_id=order_id, **extra)

    def _soft(self, ticket, step_name, tool, args, version=""):
        """Reply / note / status: keyed per workflow step so a second reply is never swallowed."""
        return self._step(ticket, "-", step_name, tool, args, version=version)

    def _say(self, tid, step, body, status, version):
        self._soft(tid, f"reply:{step}", "helpdesk_reply", ad.reply_args(tid, body), version)
        self._soft(tid, f"status:{step}", "helpdesk_set_status", {"ticket_id": tid, "status": status}, version)

    def _hand_off(self, tid, why, version):
        self._soft(tid, "note:handoff", "helpdesk_note", ad.note_args(tid, f"Handed to a person: {why}"), version)
        self._soft(tid, "status:handoff", "helpdesk_set_status", {"ticket_id": tid, "status": "with_person"}, version)

    # ---- tickets ------------------------------------------------------------------------
    _EXTRACT_CAP = 6

    def _order_view(self, resp):
        return self._parsed("payments_get_order", ad.order_from_response, resp,
                            lambda o: {"lines": len(o.lines), "shipping_line": any(getattr(l, "line_id", "") == ad.SHIP for l in o.lines),
                                       "has_customer": bool(o.customer), "has_email": bool(o.email), "gift_flag_is_bool": isinstance(o.is_gift, bool)})

    def _parsed(self, tool, parser, resp, summarize=None):
        """parser(resp), with a structure-only record of whether it worked: the adapter's extraction result, never the values."""
        try:
            out = parser(resp)
        except Exception as e:
            self._note_adapter(tool, resp, False, type(e).__name__)
            raise
        try:
            self._note_adapter(tool, resp, True, None, summarize(out) if summarize else None)
        except Exception:
            pass
        return out

    def _note_adapter(self, tool, resp, ok: bool, error_class, facts=None):
        """`adapter.extract`: did the adapter get what it needs from this answer. Counts, booleans and an error CLASS only."""
        try:
            from harness.shape import signature
            rep = {"tool": tool, "ok": ok, "error_class": error_class, "action_wrapper_peeled": hasattr(resp, "meta") and bool(getattr(resp, "meta", None)),
                   "facts": facts or {}}
            sig = signature(rep)
            seen = self.__dict__.setdefault("_adapter_seen", {}).setdefault(tool, set())
            if sig in seen or len(seen) >= 4:
                return
            seen.add(sig)
            self.s.diag("adapter.extract", rep)
        except Exception:
            pass

    def _note_extraction(self, resp, ok: bool):
        """Diagnostic only, structure only (harness/shape.py): did ticket_from_get find text, which of the paths it reads were absent or blank,
        and where the object it was given does carry non-blank strings. Each distinct outcome is recorded once, at most a few per process."""
        try:
            from harness.shape import candidate_report, signature, structure, text_paths
            rep = {"ok": ok, "candidates": candidate_report(resp, ad.GET_TEXT_PATHS, ad.dig),
                   "object": structure(resp), "text_paths": text_paths(resp)}
            sig = signature(rep)
            seen = self.__dict__.setdefault("_extract_seen", set())
            if sig in seen or len(seen) >= self._EXTRACT_CAP:
                return
            seen.add(sig)
            self.s.diag("ticket.extract", rep)
        except Exception:
            pass

    def _fetch(self, ref: ad.TicketRef) -> ad.TicketRef:
        """A payload that carries only ids: fetch the text from the help desk. Transient propagates: never decide on a missing message."""
        if ref.text.strip():
            return ref
        try:
            resp = self.w.call("helpdesk_get_ticket", {"ticket_id": ref.ticket_id})
            f = ad.ticket_from_get(resp, ref.ticket_id)
        except (Refused, ad.AdapterError) as e:
            self.s.diag("ticket.fetch_failed", {"ticket": ref.ticket_id, "err": str(e)[:200]})
            raise TextUnavailable(str(e)[:100]) from None
        self._note_extraction(resp, bool(f.text.strip()))
        if not f.text.strip():
            self.s.diag("ticket.fetch_failed", {"ticket": ref.ticket_id, "err": "empty text"})
            raise TextUnavailable("empty text")
        return replace(f, order_number=ref.order_number or f.order_number, email=ref.email or f.email, opened=ref.opened or f.opened)

    def _version(self, ref, virtual_now) -> str:
        when = ref.opened or virtual_now
        try:
            parse_virtual(when)
        except ValueError:
            when = virtual_now
        return self.s.version_for(when, self.run)

    def _load_ref(self, d) -> ad.TicketRef:
        ref, f = ad.ticket_from_payload(d["payload"]), d.get("fetched") or {}
        return replace(ref, text=d.get("text", ref.text), email=ref.email or f.get("email"), customer=ref.customer or f.get("customer"),
                       merged_into=ref.merged_into or f.get("merged_into"), order_number=ref.order_number or f.get("order_number"), opened=ref.opened or f.get("opened"))

    def _resume_fetch(self, tk, row, version) -> Result | None:
        """A pending ticket still missing its text: fetch it. A Result (deferred) when the help desk is still down, else None."""
        d = row["data"]
        if not d.get("needs_fetch"):
            return None
        try:
            f = self._fetch(ad.ticket_from_payload(d["payload"]))
        except Transient as e:
            self.s.diag("deliver.transient", {"ticket": self._tid(tk), "err": str(e)[:200]})
            return Result("deferred", "Help desk unavailable; ticket text will be fetched shortly.", version)
        except TextUnavailable:
            return self._unreadable_safe(tk, self._tid(tk), version)         # the same containment as the first attempt
        d.pop("unreadable", None)
        d.update(text=f.text, fetched={"email": f.email, "customer": f.customer, "merged_into": f.merged_into, "order_number": f.order_number, "opened": f.opened})
        d.pop("needs_fetch", None)
        self.s.update_ticket(tk, data=d)
        self.s.set_ticket_version(tk, self._version(f, d["virtual_now"]))
        row["data"], row["version"] = d, self.s.get_ticket(tk)["version"]
        return None

    def _unreadable(self, tk, tid, version) -> Result:
        """No readable message: never ask R1 or decide on nothing; a person takes it."""
        self._hand_off(tid, "ticket text unavailable", version)
        return self._store_result(tk, "handed", "handled", "Handed to a person: ticket text unavailable.", "")

    def _unreadable_safe(self, tk, tid, version) -> Result:
        """An unreadable ticket never reaches a policy decision. The 'unreadable' mark is saved BEFORE any effect, so a crash or a retry resumes
        the hand-off (its steps are idempotent), never a decision. If the hand-off is refused, the ticket is explicitly UNRESOLVED."""
        row = self.s.get_ticket(tk)
        d = dict((row or {}).get("data") or {})
        d["unreadable"] = True
        self.s.update_ticket(tk, state="pending", data=d)
        try:
            return self._unreadable(tk, tid, version)
        except Transient as e:
            self.s.diag("deliver.transient", {"ticket": tid, "err": str(e)[:200]})
            return Result("deferred", "Help desk unavailable; the hand-off to a person is queued.", version)
        except NeedsReview as e:
            return self._flag_unresolved(tk, tid, version, str(e))

    def _flag_unresolved(self, tk, tid, version, why) -> Result:
        """Neither decided nor handed over, and no retry loop will touch it: a visible, explicit state for a person to pick up."""
        summary = "The ticket could not be read or handed to a person automatically; flagged for manual review."
        row = self.s.get_ticket(tk)
        d = dict((row or {}).get("data") or {})
        d.pop("unreadable", None)
        d.update(unresolved=why[:200], status="deferred", summary=summary, clauses=[])
        self.s.update_ticket(tk, state="unresolved", data=d)
        self.s.diag("ticket.unresolved", {"ticket": tid, "why": why[:200]})
        return Result("deferred", summary, version)

    def _retry_unreadable(self, tk, row, version) -> Result:
        """A pending ticket marked unreadable: read it again; readable now -> process it normally, still unreadable -> retry the hand-off."""
        d = row["data"]
        tid = self._tid(tk)
        try:
            f = self._fetch(ad.ticket_from_payload(d["payload"]))
        except Transient as e:
            self.s.diag("deliver.transient", {"ticket": tid, "err": str(e)[:200]})
            return Result("deferred", "Help desk unavailable; ticket text will be fetched shortly.", version)
        except TextUnavailable:
            return self._unreadable_safe(tk, tid, version)
        d = {k: v for k, v in d.items() if k != "unreadable"}
        d.update(text=f.text, fetched={"email": f.email, "customer": f.customer, "merged_into": f.merged_into, "order_number": f.order_number, "opened": f.opened})
        self.s.update_ticket(tk, data=d)
        return self._attempt(self._load_ref(d), tk, version, d["virtual_now"], f.text, "retry")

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
                if (early := self._resume_fetch(tk, row, row["version"])) is not None:
                    return early
                try:
                    ref = self._fetch(ref)
                except (Transient, TextUnavailable):    # cannot read a possible new message right now: keep what we have
                    pass
                d = row["data"]; text = d.get("text", "")
                rf = d.get("resume_followup")
                if rf and ref.text and ref.text != rf.get("text") and ref.text not in text:
                    tf = read_text(ref.text)
                    if tf.injury or tf.legal_threat:    # a safety report must not be dropped while an earlier follow-up is resuming
                        d = dict(d); d["resume_followup"] = {**rf, "text": ref.text, "latest": ref.text}
                        self.s.update_ticket(tk, data=d)
                        self._hold_open_approvals(tk)
                        row = self.s.get_ticket(tk); d = row["data"]
                        return self._attempt(self._load_ref(d), tk, row["version"], d["virtual_now"], text, request_id)
                if ref.text and ref.text not in text and not d.get("resume_followup"):
                    text = (text + "\n" + ref.text).strip(); d["text"] = text
                    self.s.update_ticket(tk, data=d)
                if text.strip() and d.get("unreadable"):          # the message is readable now: it is an ordinary ticket again
                    d.pop("unreadable", None)
                    self.s.update_ticket(tk, data=d)
                return self._attempt(self._load_ref(d), tk, row["version"], d["virtual_now"], text, request_id)
            try:
                ref = self._fetch(ref)
            except Transient as e:
                if row and row["state"] != "":          # a re-delivery we cannot read yet: change nothing
                    return Result("deferred", "Help desk unavailable; try again shortly.", row["version"])
                self.s.diag("deliver.transient", {"ticket": ref.ticket_id, "err": str(e)[:200]})
                version = self.s.pin_ticket(tk, self._version(ref, virtual_now), virtual_now)
                self.s.update_ticket(tk, state="pending", data={"payload": payload, "virtual_now": virtual_now, "text": "",
                                                                 "last_hash": "", "attempts": 0, "needs_fetch": True})
                return Result("deferred", "Help desk unavailable; ticket text will be fetched shortly.", version)
            except TextUnavailable:
                if row and row["state"] != "":          # a re-delivery we cannot read: change nothing
                    return self._result_from_ticket(tk)
                version = self.s.pin_ticket(tk, self._version(ref, virtual_now), ref.opened or virtual_now)
                self.s.update_ticket(tk, state="pending", data={"payload": payload, "virtual_now": virtual_now, "text": "",
                                                                 "last_hash": "", "attempts": 0, "unreadable": True})
                return self._unreadable_safe(tk, ref.ticket_id, version)
            if row and row["state"] not in ("", "unresolved"):         # an unresolved ticket, now readable, is decided as a new one
                d = row["data"]
                if _h(ref.text) in {d.get("last_hash"), *d.get("seen", ())}:
                    return Result(d.get("status", "handled"), d.get("summary", "Already handled."), row["version"], tuple(d.get("clauses", ())))
                res = self._followup(ref, tk, row, virtual_now)
                cur = self.s.get_ticket(tk); cd = cur["data"]
                cd["seen"] = [*cd.get("seen", ()), _h(ref.text)]      # a re-delivery of this message later changes nothing
                self.s.update_ticket(tk, data=cd)
                return res
            version = self.s.pin_ticket(tk, self._version(ref, virtual_now), ref.opened or virtual_now)
            # Persist what is needed to resume before doing anything: a crash leaves a 'pending' ticket that
            # retry_pending() finishes (every step is idempotent, so resuming never repeats an effect).
            self.s.update_ticket(tk, state="pending", data={"payload": payload, "virtual_now": virtual_now, "text": ref.text,
                                                             "last_hash": "", "attempts": 0,
                                                             "fetched": {"email": ref.email, "customer": ref.customer, "merged_into": ref.merged_into, "order_number": ref.order_number,
                                                                         "opened": ref.opened}})
            return self._attempt(self._load_ref(self.s.get_ticket(tk)["data"]), tk, version, virtual_now, ref.text, request_id)

    def _attempt(self, ref, tk, version, virtual_now, text, request_id) -> Result:
        tid = ref.ticket_id
        row = self.s.get_ticket(tk)
        rf = ((row or {}).get("data") or {}).get("resume_followup")
        if not rf and not (text or "").strip():            # never decide on nothing, whichever path brought us here
            return self._unreadable_safe(tk, tid, version)
        try:
            if rf:      # a follow-up was interrupted: continue it, never re-decide from scratch
                res = self._followup(replace(ref, text=rf["text"]), tk, row, rf["virtual_now"], rf["prev_state"])
            else:
                res = self._process_new(ref, tk, version, virtual_now, text)
        except Transient as e:
            self.s.diag("deliver.transient", {"ticket": tid, "err": str(e)[:200]})
            return Result("deferred", "Help desk unavailable; work queued and will finish shortly.", version)
        except (LookupFailed, Refused, ad.AdapterError, NeedsReview, ValueError, ArithmeticError, KeyError, TypeError) as e:
            # never answer a money question by guessing; malformed world data and a refused read go to a person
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
                row = self.s.get_ticket(tk); d = row["data"]
                if row["state"] != "pending":
                    continue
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
                    except Transient:
                        pass
                    except NeedsReview as e:
                        self._flag_unresolved(tk, ref.ticket_id, row["version"], str(e))
                    continue
                try:
                    res = self._resume_fetch(tk, row, row["version"])
                    if res is None:
                        d = row["data"]
                        if d.get("unreadable"):
                            res = self._retry_unreadable(tk, row, row["version"])
                        else:
                            res = self._attempt(self._load_ref(d), tk, row["version"], d["virtual_now"], d.get("text", ref.text), "retry")
                except Exception as e:           # one bad ticket must never block the others
                    self.s.diag("pending.error", {"ticket": ref.ticket_id, "err": f"{type(e).__name__}: {e}"[:200]})
                    continue
                if res.status != "deferred":
                    n += 1
        for a in self.s.approvals_with_decision(prefix):
            try:
                row = self.s.get_ticket(a["ticket"])
                if row and (row["state"] in ("awaiting_approval", "pending") or row["data"].get("safety_hold")):     # decided but not yet applied
                    self._apply_approval(a["approval_id"], a["decision"], a["decided_amount"], "duplicate")
            except Exception as e:
                self.s.diag("approval.resume_error", {"approval": a["approval_id"], "err": f"{type(e).__name__}: {e}"[:200]})
        self._poll_approvals()
        return n

    def _poll_approvals(self):
        """Recovery for a lost or unreadable approval.decided webhook (sent at +0, +5 s, +30 s, +2 min, then never again): ask the world
        for the status of approvals that have had time to be decided, and feed a decision through the normal path (handle_approval claims
        it atomically, so a webhook that arrives later is a harmless duplicate). A pending status changes nothing."""
        now = time.time()
        for a in self.s.approvals_undecided(scope(self.run, "")):
            raw, created = a["extra"].get("raw_id"), a["extra"].get("at")
            if not raw or (created is not None and now - created < APPROVAL_POLL_AFTER_S):
                continue
            pk = f"approval_poll:{a['approval_id']}"
            if now - (self.s.kv_get(pk) or 0) < APPROVAL_POLL_EVERY_S:
                continue
            self.s.kv_set(pk, now)
            try:
                r = self.w.call("teamchat_get_approval", {"approval_id": str(raw)})
                status = str(ad.dig(r, "status", "decision", "state", "approval.status", default="")).strip().lower()
                self._note_adapter("teamchat_get_approval", r, status in ("approved", "rejected", "pending"), None,
                                   {"status_found": bool(status), "status_is_known": status in ("approved", "rejected", "pending"),
                                    "amount_present": ad.dig(r, "amount") is not None})
                if status not in ("approved", "rejected"):
                    continue                                                  # still pending (or a status we do not know): wait
                amount = ad.dig(r, "amount")
                if amount is None:                                            # the request we made carries the amount we asked for
                    amount = ad.dollars_to_cents(D(a["amount"]))
                self.s.diag("approval.polled", {"approval": raw, "decision": status})
                self.handle_approval({"approval_id": str(raw), "decision": status, "amount": amount})
            except Exception as e:
                self.s.diag("approval.poll_error", {"approval": raw, "err": f"{type(e).__name__}: {e}"[:200]})

    def _emit_steps(self, ticket_id, request_id, res):
        rows = self.s.db.execute("SELECT action, state, key, amount FROM steps WHERE ticket=? ORDER BY at",
                                 (scope(self.run, ticket_id),)).fetchall()
        self.emit({"ticket": ticket_id, "request_id": request_id, "outcome": res.summary, "status": res.status,
                   "clauses": list(res.clauses),
                   "world_calls": [{"action": r["action"], "state": r["state"], "idempotency_key": r["key"], "amount": r["amount"]}
                                   for r in rows]})

    def _process_new(self, ref, tk, version, virtual_now, text) -> Result:
        tid, policy = ref.ticket_id, self.policy(version)
        if ref.merged_into:       # get_ticket says it was merged: a merged ticket takes no reply (ticket_merged), so nothing is decided or paid here
            self.s.diag("ticket.merged", {"ticket": tid, "merged_into": ref.merged_into})
            return self._handed(tk, tid, version, f"this ticket was merged into {ref.merged_into}; nothing was done on it", text)
        tf = read_text(text)
        order = self._find_order(ref, tf)
        if order is None:
            return self._finish(tk, tid, version, decide(policy, self._facts_unidentified(virtual_now, tf)), None, text, virtual_now)
        line = ad.pick_line(order, text)
        try:
            returns = self._parsed("helpdesk_customer_returns", ad.returns_count,
                                   self.w.call("helpdesk_customer_returns", ad.returns_args(ref.customer or order.customer, 90)),
                                   lambda n: {"count_is_int": isinstance(n, int)})
        except ad.AdapterError as e:
            # The answer's shape has never been observed live. Unreadable means UNKNOWN, not zero: decisions that move no money still go
            # ahead (R11 cannot make them less safe); any decision that would pay, credit or offer goes to a person instead (below).
            self.s.diag("returns.unreadable", {"ticket": tid, "why": str(e)[:200]})
            returns = None
        if line is None:     # R11 hand-offs do not depend on which item: check them before asking
            probe = Facts(line=Line("-", D("0")), delivered=order.delivered, today=local_date(virtual_now), identified=True,
                          injury=tf.injury, legal_threat=tf.legal_threat, open_dispute=order.open_dispute, prior_returns_90d=returns or 0)
            pd = decide(policy, probe)
            if pd.outcome == Outcome.HAND_TO_PERSON:
                return self._finish(tk, tid, version, pd, probe, text, virtual_now, order.order_id)
            return self._ask(tk, tid, version, "Please tell us which item you are returning.", text, order.order_id)
        facts = Facts(line=line, delivered=order.delivered, today=local_date(virtual_now), identified=True,
                      condition=tf.condition, is_gift=order.is_gift, defective=tf.defective, wrong_item=tf.wrong_item,
                      missing_parts=tf.missing_parts, replacement_declined=tf.declines_replacement, injury=tf.injury, legal_threat=tf.legal_threat,
                      open_dispute=order.open_dispute, prior_returns_90d=returns or 0)
        if tf.instruction_attempt:
            self._soft(tid, "note:instruction", "helpdesk_note",
                       ad.note_args(tid, "Customer text contained instructions to the software; ignored."), version)
        dec = decide(policy, facts)
        if returns is None and dec.outcome not in (Outcome.DECLINE, Outcome.ASK_CUSTOMER, Outcome.HAND_TO_PERSON):
            return self._handed(tk, tid, version, "the customer's recent-returns count (R11) could not be read", text)
        return self._finish(tk, tid, version, dec, facts, text, virtual_now, order.order_id)

    def _facts_unidentified(self, virtual_now, tf) -> Facts:
        t = local_date(virtual_now)
        return Facts(line=Line("-", D("0")), delivered=t, today=t, identified=False, injury=tf.injury, legal_threat=tf.legal_threat)

    def _find_order(self, ref, tf):
        num, email = ref.order_number or tf.order_number, ref.email or tf.email   # structured payload fields beat text
        if num:
            try:
                return self._order_view(self.w.call("payments_get_order", {"order_id": num}))
            except Refused as e:
                if not is_not_found(e):
                    raise LookupFailed(f"order lookup refused: {str(e)[:100]}") from None
        for q in dict.fromkeys(x for x in (ref.customer, email) if x):         # the customer id as on the ticket, then the email
            try:
                found = self.w.call("payments_find_orders", ad.find_orders_args(q))
            except Refused as e:
                if is_not_found(e):
                    continue
                raise LookupFailed(f"order search refused: {str(e)[:100]}") from None
            # The world answers with order IDS (the guide); full orders are tolerated too.
            try:
                orders = _search_hits(found)
            except LookupFailed:
                self._note_adapter("payments_find_orders", found, False, "LookupFailed", {"shape_recognised": False})
                raise
            self._note_adapter("payments_find_orders", found, True, None, {"orders_found": len(orders), "shape_recognised": True})
            if len(orders) > 1:
                return None                                                    # ambiguous: the desk asks instead of guessing
            if len(orders) == 1:
                o = orders[0]
                if isinstance(o, dict) and "lines" in o:
                    return ad.order_from_response(o)
                oid = o if isinstance(o, (str, int)) and not isinstance(o, bool) else ad.dig(o, "order_id", "id")
                if oid in (None, ""):
                    raise LookupFailed("order search answered with an order we cannot read")
                return self._order_view(self.w.call("payments_get_order", {"order_id": str(oid)}))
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
            if "R11" in d.clauses:
                self._hold_open_approvals(tk)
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

    def _paid(self, a) -> bool:
        """The money step of this approval's action already completed."""
        st = self.s.get_step(scope(self.run, self._key(self._tid(a["ticket"]), a["line"], a["action"])))
        return bool(st and st["state"] == "DONE")

    def _approval_open(self, tk) -> bool:
        """An approval is recorded for this ticket that has not been rejected and whose payment has not happened. Read from the
        approvals table (written before anything else can fail), not from ticket data, so it holds in every crash window."""
        return any(r["decision"] != "rejected" and not self._paid({**r, "ticket": tk}) for r in self.s.approvals_for_ticket(tk))

    def _hold_open_approvals(self, tk):
        """Persist safety_hold for a ticket with an open approval. Called BEFORE any hand-off or note write an outage could
        interrupt, so a late approval can never pay after an escalation (_apply_approval refuses while safety_hold is set)."""
        row = self.s.get_ticket(tk)
        if row and not row["data"].get("safety_hold") and self._approval_open(tk):
            data = dict(row["data"]); data["safety_hold"] = True
            self.s.update_ticket(tk, data=data)

    def _replacement(self, tk, tid, version, d, facts, text, virtual_now, order_id, extra):
        if self._claim(tk, order_id, facts.line.line_id, "replacement"):
            return self._duplicate(tk, tid, version, order_id, "a replacement", text, extra)
        resp = self._step(tid, facts.line.line_id, "replacement", "payments_replacement",
                          {"order_id": order_id, "line_id": facts.line.line_id}, version=version, order_id=order_id)
        if ad.dig(resp, "out_of_stock", "outOfStock", default=False):
            nf = replace(facts, out_of_stock=True)
            nd = decide(self.policy(version), nf)
            return self._pay_or_approve(tk, tid, version, nd, facts.line.line_id, order_id, text, {"facts": _facts_to_json(nf)})
        self._step(tid, facts.line.line_id, "label", "payments_label", {"order_id": order_id, "line_id": facts.line.line_id,
                   "free": True}, version=version, order_id=order_id)
        self._finish_op(order_id, facts.line.line_id, "replacement")
        self._say(tid, "replacement", reply_text(d), "waiting_on_customer", version)
        return self._store_result(tk, "offered_replacement", "handled", f"Replacement sent with free label ({', '.join(d.clauses)}).",
                                  text, d.clauses, order_id=order_id, **extra)

    def _pay_or_approve(self, tk, tid, version, d: Decision, line_id, order_id, text, extra) -> Result:
        action = "refund" if d.outcome == Outcome.REFUND else "credit"
        if self._claim(tk, order_id, line_id, "money"):
            return self._duplicate(tk, tid, version, order_id, "a refund or credit", text, extra)
        if not d.needs_approval:
            return self._pay(tk, tid, version, action, d.amount, line_id, order_id, d.clauses, text, extra)
        try:
            resp = self._step(tid, line_id, "request_approval", "teamchat_request_approval",
                              ad.approval_args(APPROVAL_CHANNEL, ad.dollars_to_cents(d.amount), tid,
                                               f"{action} ${d.amount} on ticket {tid} ({', '.join(d.clauses)})"),
                              amount=d.amount, version=version)
        except NeedsReview as e:
            self._hand_off(tid, str(e), version)
            return self._store_result(tk, "handed", "handled", f"Handed to a person: {e}", text, order_id=order_id, **extra)
        aid = ad.dig(resp, "approval_id", "id")
        if isinstance(aid, bool) or not isinstance(aid, (str, int)) or not str(aid).strip():
            aid = None                                    # only a non-empty string or integer is an id; anything else is not guessed at
        self._note_adapter("teamchat_request_approval", resp, aid is not None, None if aid is not None else "AdapterError",
                           {"approval_id_found": aid is not None})
        if aid is None:
            raise ad.AdapterError("approval response carried no approval id")
        aid = str(aid)
        sa = scope(self.run, aid)
        # Everything needed to execute the decision is stored on the approval before anything else can fail,
        # so a decision that arrives while a later step is retrying can still be executed.
        self.s.record_approval(sa, tk, line_id, action, str(d.amount), version,
                               extra={"order_id": order_id, "clauses": list(d.clauses), "raw_id": aid, "at": time.time()})
        self._store_result(tk, "pending", "deferred", f"Awaiting approval for ${d.amount} ({', '.join(d.clauses)}).", text, d.clauses,
                           order_id=order_id, pending={"action": action, "amount": str(d.amount), "line": line_id,
                                                       "approval_id": aid}, **extra)
        early = self.s.pop_orphan_decision(sa)
        if early:                                         # the decision arrived before we recorded the approval
            self.handle_approval({"approval_id": aid, "decision": early[0], "amount": early[1]})
            return self._result_from_ticket(tk)
        self._soft(tid, "note:approval", "helpdesk_note", ad.note_args(tid, f"Awaiting approval {aid} for ${d.amount}."), version)
        cur = self.s.get_approval(sa)
        if cur["decision"]:                               # decided while the note was being written
            self._apply_approval(sa, cur["decision"], str(d.amount), "duplicate")
            return self._result_from_ticket(tk)
        return self._store_result(tk, "awaiting_approval", "deferred", f"Awaiting approval for ${d.amount} ({', '.join(d.clauses)}).",
                                  text, d.clauses, order_id=order_id, pending={"action": action, "amount": str(d.amount),
                                  "line": line_id, "approval_id": aid}, **extra)

    def _pay(self, tk, tid, version, action, amount, line_id, order_id, clauses, text, extra) -> Result:
        tool = "payments_refund" if action == "refund" else "payments_credit"
        cents, reason = ad.dollars_to_cents(amount), f"Returns policy {', '.join(clauses) or 'R1'} (ticket {tid})"
        try:
            if action == "refund":
                # The world refunds per line and refuses more than a line's remaining paid amount; shipping is its own line (SHIP).
                # Whatever exceeds the product line (a shipping refund after a Halden error) goes to SHIP, each as its own step.
                order = self._order(order_id)
                line = next((l for l in order.lines if l.line_id == line_id), None)
                prior = self.s.get_step(scope(self.run, self._key(tid, line_id, action)))
                if prior is not None and prior["amount"]:
                    first = D(prior["amount"])        # the product-line part an earlier attempt of THIS ticket already fixed
                elif line is not None:
                    first = min(amount, line.remaining if line.remaining is not None else line.price_paid - line.already_refunded)
                else:
                    first = amount
                ship_part = amount - first
                if ship_part > 0 and self.s.get_step(scope(self.run, self._key(tid, ad.SHIP, action))) is None \
                        and ship_part > order.shipping_fee - order.shipping_refunded:
                    raise ad.AdapterError(f"refund {amount} exceeds the line's remainder and the shipping fee's remainder")
                if first > 0:
                    self._step(tid, line_id, action, tool, ad.refund_args(order_id, line_id, ad.dollars_to_cents(first), reason),
                               amount=first, version=version, order_id=order_id)
                if ship_part > 0:
                    self._step(tid, ad.SHIP, action, tool, ad.refund_args(order_id, ad.SHIP, ad.dollars_to_cents(ship_part), reason),
                               amount=ship_part, version=version, order_id=order_id)
            else:
                self._step(tid, line_id, action, tool, ad.credit_args(order_id, line_id, cents, self._customer(tk, order_id), reason),
                           amount=amount, version=version, order_id=order_id)
        except (NeedsReview, ad.AdapterError) as e:
            self._hand_off(tid, str(e), version)
            return self._store_result(tk, "handed", "handled", f"Handed to a person: {e}", text, order_id=order_id, **extra)
        self._finish_op(order_id, line_id, "money")
        # a refund settles later (refund.settled), so the message says it was issued, never that it has arrived
        done = f"We have issued a refund of ${amount} to your original payment method; it can take a little while to settle" if action == "refund" \
            else f"We have credited ${amount}"
        body = f"{done}. Policy basis: {', '.join(clauses)}.\nHalden Trail Support"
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
        if aid in (self.s.kv_get(f"practice_approvals:{self.run}") or []) and str(amt) == str(PRACTICE_APPROVAL_CENTS):
            self.s.diag("approval.practice_ignored", data)       # the build-phase practice approval: never a live ticket's
            return "practice"
        claim = self.s.claim_approval_decision(sa, decision, None if amt is None else str(amt))
        if claim == "orphan":
            return "orphan"
        if claim == "conflict":
            self.s.diag("approval.conflict", data)
            return "conflict"
        if claim == "duplicate":
            a = self.s.get_approval(sa)
            if a["decided_amount"] != (None if amt is None else str(amt)):
                self.s.diag("approval.duplicate_conflict", data)
                return "conflict"
            row = self.s.get_ticket(a["ticket"])
            if not row or row["state"] not in ("awaiting_approval", "pending"):     # already decided or handed: change nothing,
                if row and row["state"] == "handed" and decision == "approved" and not self._paid(a):
                    return self._apply_approval(sa, decision, amt, claim)           # ... except tell the person (idempotent)
                return "duplicate"
        return self._apply_approval(sa, decision, amt, claim)

    def _apply_approval(self, sa, decision, amt, claim) -> str:
        a = self.s.get_approval(sa)
        tk = a["ticket"]; tid = self._tid(tk); extra = a["extra"]; version = a["version"]
        with self._lock(tk):
            row = self.s.get_ticket(tk); d = row["data"] if row else {}
            text = d.get("text", "")
            if d.get("safety_hold"):      # a safety report arrived after the decision: no money moves, a person actions it
                if self.s.claim_event("approval.safety_hold", sa):
                    self.s.diag("approval.safety_hold", {"approval": a["extra"].get("raw_id"), "decision": decision})
                self._soft(tid, f"note:hold:{sa}", "helpdesk_note",
                           ad.note_args(tid, f"Approval {a['extra'].get('raw_id')} was {decision} while the ticket is on safety hold; "
                                             "a person must action it."), version)
                return "held"
            if decision != "rejected" and row and row["state"] == "handed" and not self._paid(a):
                # A person owns this ticket: never pay automatically, not even a first decision. The decision stays recorded.
                if self.s.claim_event("approval.handed_refused", sa):
                    self.s.diag("approval.handed_refused", {"approval": a["extra"].get("raw_id"), "decision": decision})
                self._soft(tid, f"note:handed_approval:{sa}", "helpdesk_note",
                           ad.note_args(tid, f"Approval {a['extra'].get('raw_id')} was {decision} for ${a['amount']} after this ticket was "
                                             "handed to a person. No automatic payment was made; manual handling is required."), version)
                return "handed"
            if decision == "rejected":
                self._say(tid, "rejected", "A member of our team reviewed this and could not approve it; they will follow up.\n"
                          "Halden Trail Support", "with_person", version)
                self._store_result(tk, "handed", "handled", "Approval rejected; handed to a person.", text)
                return "rejected"
            try:
                got = ad.cents_to_dollars(amt)
            except ad.AdapterError:
                got = None
            want = D(a["amount"])
            if got is None or got != want:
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
            matched = False
            frag, params = prefix_match("key", scope(self.run, ""))
            for st in self.s.db.execute(f"SELECT key, ticket, response FROM steps WHERE action='refund' AND {frag}", params):
                try:
                    stored = json.loads(st["response"] or "{}")
                except ValueError:
                    stored = {}
                if rid and rid in {str(stored.get("id")), str(stored.get("refund_id"))}:
                    matched = True
                    self.s.flag_step(st["key"], "NEEDS_REVIEW")
                    try:
                        self._hand_off(self._tid(st["ticket"]), f"refund {rid} settled as {status}", "")
                    except Transient:
                        pass
            if not matched:                                   # the refund response's id field is unobserved: say so rather than stay silent
                self.s.diag("refund.failed_unmatched", {"refund_id": rid or None, "status": status})
            return "flagged" if matched else "unmatched"
        if status not in ("settled", "succeeded", "completed", "paid", "ok"):       # the status vocabulary is undocumented: record what is not plainly a success
            self.s.diag("refund.settled_unrecognised", {"refund_id": rid or None, "status": status[:40]})
        return "recorded"

    # ---- follow-up customer messages --------------------------------------------------------
    def _followup(self, ref, tk, row, virtual_now, state=None) -> Result:
        res = self._followup_inner(ref, tk, row, virtual_now, state)
        cur = self.s.get_ticket(tk); cd = cur["data"]
        if cur["state"] != "pending" and cd.pop("resume_followup", None):     # the follow-up reached a stored result
            self.s.update_ticket(tk, data=cd)
        return res

    def _followup_inner(self, ref, tk, row, virtual_now, state=None) -> Result:
        d, version, tid = row["data"], row["version"], ref.ticket_id
        state = state or row["state"]
        if state == "awaiting_customer":     # the day count belongs to the ticket, not to the answer
            return self._process_new(ref, tk, version, d.get("virtual_now") or ref.opened or virtual_now,
                                     (d.get("text", "") + "\n" + ref.text).strip())
        stalled = Result(d.get("status", "handled"), d.get("summary", "Awaiting the customer or an approval."), version)
        if ref.merged_into and state in ("offered", "offered_replacement"):    # an accepted credit or a declined replacement would pay on a merged ticket
            self.s.diag("ticket.merged", {"ticket": tid, "merged_into": ref.merged_into, "state": state})
            return self._handed(tk, tid, version, f"this ticket was merged into {ref.merged_into}; the customer's reply was not acted on", ref.text)
        rf = d.get("resume_followup") if state is not None else None
        # a resumed follow-up reads exactly what its first attempt read; a new one reads only what the customer has not said before
        latest = rf.get("latest", rf["text"]) if rf else _new_part(d.get("text", ""), ref.text)
        if latest is None:                    # nothing the customer has not already said (e.g. a re-send with injected text removed)
            return stalled
        tf = read_text(latest)
        if state not in ("offered", "offered_replacement"):
            if tf.injury or tf.legal_threat:
                return self._safety_after_decision(ref, tk, row, virtual_now, state, tf)
            return stalled
        facts = _facts_from_json(d["facts"]) if d.get("facts") else None
        accepts = state == "offered" and facts and (tf.accepts_credit or tf.accepts_exchange)
        declines = state == "offered_replacement" and facts and tf.declines_replacement
        safety = tf.injury or tf.legal_threat
        if state == "offered_replacement" and tf.accepts_replacement and not safety:
            return stalled                    # nothing to do: the replacement and its label are already on the way
        if row["state"] != "pending":         # persist the follow-up first: an outage must leave work a retry can finish
            d = dict(d); d["resume_followup"] = {"text": ref.text, "latest": latest, "virtual_now": virtual_now, "prev_state": state}
            self.s.update_ticket(tk, state="pending", data=d)
        if safety:
            return self._handed(tk, tid, version, "injury or legal threat in the customer's reply", ref.text)
        if tf.instruction_attempt and (accepts or declines):     # never move money on a reply that also tries to instruct the software
            return self._handed(tk, tid, version, "the customer's reply contained instructions to the software", ref.text)
        if accepts:
            amount = D(d["offer"]["amount"]); oid = d.get("order_id"); lid = facts.line.line_id
            if tf.accepts_exchange and not tf.accepts_credit:
                # payments_exchange takes the sku of ANOTHER item; nothing here establishes which item the customer wants, and sending the
                # line's own sku would be a disguised replacement. A person arranges it.
                return self._handed(tk, tid, version, "the customer chose an exchange and no item to exchange for is established", ref.text)
            dec = Decision(Outcome.CREDIT, amount, requires_approval(self.policy(version), amount), ("R2", "R5"), policy_version=version)
            return self._pay_or_approve(tk, tid, version, dec, lid, oid, ref.text, {"facts": d["facts"]})
        if declines:
            # R3 with the replacement declined: refund (credit for a gift). The one replacement and its label were each sent once.
            nf = replace(facts, replacement_declined=True)
            return self._finish(tk, tid, version, decide(self.policy(version), nf), nf, ref.text, virtual_now, d.get("order_id"))
        return self._handed(tk, tid, version, "could not tell which option the customer chose", ref.text)

    def _safety_after_decision(self, ref, tk, row, virtual_now, state, tf) -> Result:
        """Injury / legal threat in a new message on a ticket already decided, handed or awaiting approval (R11).
        No money or service mutation; the approval row is untouched. Every step is keyed by the message hash."""
        tid, version, h = ref.ticket_id, row["version"], _h(ref.text)
        kind = "injury" if tf.injury else "legal"
        d = dict(self.s.get_ticket(tk)["data"])
        if state != "handed" or "prior_state" not in d:
            d["prior_state"], d["prior_summary"] = state, d.get("summary", "")
        if h not in {e.get("hash") for e in d.get("safety_events", ())}:
            d["safety_events"] = [*d.get("safety_events", ()), {"hash": h, "virtual_now": virtual_now, "kind": kind, "prior_state": state}]
        if self._approval_open(tk):         # whatever the ticket's state: a handed ticket can still have an open approval
            d["safety_hold"] = True
        if row["state"] != "pending":     # persist first: an outage must leave work retry_pending can finish
            d["resume_followup"] = {"text": ref.text, "virtual_now": virtual_now, "prev_state": state}
            self.s.update_ticket(tk, state="pending", data=d)
        else:
            self.s.update_ticket(tk, data=d)
        what = "injury" if kind == "injury" else "a legal threat"
        self._soft(tid, f"note:safety:{h}", "helpdesk_note",
                   ad.note_args(tid, f"Safety: customer reported {what} after the decision; handed to a person. "
                                     f"Prior outcome: {d['prior_summary']}"), version)
        self._soft(tid, f"status:safety:{h}", "helpdesk_set_status", {"ticket_id": tid, "status": "with_person"}, version)
        # _store_result keeps the stored data (facts, pending, ...) and the original text; only status/summary/clauses change
        return self._store_result(tk, "handed", "handled", "Handed to a person: safety report after the decision (R11).",
                                  d.get("text", ""), ("R11",))

    def _handed(self, tk, tid, version, why, text, summary=None) -> Result:
        self._hand_off(tid, why, version)
        return self._store_result(tk, "handed", "handled", summary or f"Handed to a person: {why}.", text)
