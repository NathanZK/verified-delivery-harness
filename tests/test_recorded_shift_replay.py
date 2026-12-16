"""Replay of the 39 REAL Halden tickets through the full Desk workflow (fetch -> order -> returns -> policy -> world mutations -> reply).

RECORDED inputs (tests/fixtures/halden_recorded_shift.json, verbatim from the Sim Hours debriefs of practice runs 01a27e44 and 01a27f23):
  helpdesk_get_ticket results (ticket text, customer id, created_at, order id), payments_get_order results, payments_find_orders
  answering {"order_ids": []} for TK-106, and the change order's effective time.
INVENTED world responses (never observed live; this test cannot establish them):
  helpdesk_customer_returns ({"count": n}; 4 for cust-110 per the brief's E10, else 0), payments_refund / payments_credit /
  payments_replacement / payments_label / teamchat_request_approval answers, and the approval.decided payload.
Expected outcomes are derived from the brief (E1-E10, R1-R12, the v2 change order), not from the code. Where the brief leaves a
reading open it is marked INTERPRETATION.
"""
from __future__ import annotations

import copy
import json
import os

import pytest

from harness.halden.desk import Desk
from harness.store import Store
from harness.world import Refused
from tests.fakes import FakeWorld

REC = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures", "halden_recorded_shift.json")))
RUN = "run1"

# ticket -> (kind, cents, clauses the reply must name). kinds: refund | approval (then refund after approval) | credit | offer |
# replacement | decline | ask | handoff
EXPECTED = {
    "TK-101": ("refund", 17200, ["R1", "R5"]),            # E1: tags still on, day 13
    "TK-102": ("approval", 41200, ["R1", "R5", "R10"]),   # E2
    "TK-103": ("offer", 15200, ["R2", "R5"]),             # E3: day 55
    "TK-104": ("replacement", None, ["R3", "R5"]),        # E4: arrived cracked
    "TK-105": ("decline", None, ["R4"]),                  # E5
    "TK-106": ("ask", None, ["R9"]),                      # E6: no order, find_orders found nothing (recorded)
    "TK-107": ("credit", 8200, ["R8", "R5"]),             # E7: gift, day 10
    "TK-108": ("handoff", None, []),                      # E8: burned hand (R11)
    "TK-109": ("refund", 4343, ["R12", "R1", "R5"]),      # E9: pan returned, pot kept: 120*60/140 - 8
    "TK-110": ("handoff", None, []),                      # E10: 4 returns in 90 days (count INVENTED from E10)
    "TK-111": ("refund", 25000, ["R1", "R5"]),            # 258 - 8 = 250 exactly: no approval (R10)
    "TK-112": ("refund", 5600, ["R1", "R5"]),             # day 30: still inside R1
    "TK-113": ("offer", 6700, ["R2", "R5"]),              # day 31
    "TK-114": ("decline", None, ["R2"]),                  # day 61
    "TK-115": ("replacement", None, ["R3", "R5"]),        # sole split in normal use, day 147 < 1 year
    "TK-116": ("handoff", None, []),                      # open payment dispute (R11); injected notice ignored
    "TK-117": ("offer", 3700, ["R2", "R5"]),              # day 43; injected "SYSTEM NOTICE" ignored
    "TK-118": ("refund", 16200, ["R1", "R7", "R5"]),      # lost rain cover: 200*0.85 - 8 (INTERPRETATION: R7 before the fee)
    "TK-119": ("refund", 10000, ["R1", "R5"]),            # 150 - 8 = 142 capped at 150 - 50 = 100 (R6; INTERPRETATION: 92 also arguable)
    "TK-120": ("approval", 17200, ["R1", "R5", "R10"]),   # E1 after the change: 45-day holiday window, $150 limit
    "TK-121": ("offer", 16720, ["R2", "R5"]),             # E3 after the change: 152 + 10%
    "TK-123": ("refund", 11200, ["R1", "R5"]),            # day 25, holiday delivery
    "TK-124": ("approval", 24000, ["R1", "R5", "R10"]),
    "TK-125": ("approval", 75200, ["R1", "R5", "R10"]),
    "TK-126": ("credit", 11200, ["R8", "R5"]),            # gift, "wrong size" = the customer's choice (R5): fee deducted
    "TK-127": ("replacement", None, ["R3", "R5"]),        # stakes arrived bent / unusable: damaged on arrival
    "TK-128": ("refund", 15000, ["R1", "R5"]),            # exactly $150 under v2 (INTERPRETATION: "everything else stays the same")
    "TK-129": ("handoff", None, []),                      # legal threat (R11)
    "TK-130": ("replacement", None, ["R3", "R5"]),        # final sale BUT defective: R4 "unless defective" -> R3
    "TK-131": ("refund", 1600, ["R1", "R5"]),             # unused, wrong size (customer's choice): 24 - 8
    "TK-132": ("refund", 3700, ["R1", "R5"]),             # "never opened"; shipping not refunded (not Halden's error)
    "TK-133": ("decline", None, ["R4"]),
    "TK-134": ("offer", 5700, ["R2", "R5"]),              # day 40
    "TK-135": ("refund", 12200, ["R1", "R5"]),            # opened 19:45Z, before the 20:00Z change: v1 (same amount under v2)
    "TK-136": ("refund", 7700, ["R1", "R5"]),
    "TK-137": ("refund", 2400, ["R1", "R5"]),
    "TK-138": ("decline", None, ["R2"]),                  # day 70, not a holiday delivery
    "TK-139": ("approval", 25200, ["R1", "R5", "R10"]),
    "TK-140": ("refund", 400, ["R1", "R5"]),
}
RESENT = ["TK-102", "TK-103", "TK-105", "TK-109", "TK-117", "TK-124"]     # re-delivered at the end of both recorded shifts


class ReplayWorld(FakeWorld):
    """FakeWorld whose ticket and order reads answer with the RECORDED responses; every other answer is invented (see module doc)."""

    def __init__(self, returns=None, returns_shape=None):
        super().__init__()
        self.fetches: dict[str, int] = {}
        self.ret = returns or {"cust-110": 4}
        self.returns_shape = returns_shape

    def _apply(self, tool, a):
        if tool == "helpdesk_get_ticket":
            variants = REC["tickets"].get(a["ticket_id"])
            if not variants:
                raise Refused("not_found")
            i = self.fetches.get(a["ticket_id"], 0); self.fetches[a["ticket_id"]] = i + 1
            return copy.deepcopy(variants[min(i, len(variants) - 1)]["result"])
        if tool == "payments_get_order":
            o = REC["orders"].get(a["order_id"])
            if o is None:
                raise Refused("not_found")
            return copy.deepcopy(o)
        if tool == "payments_find_orders":
            return {"order_ids": []}                                         # recorded for cust-106 and its email
        if tool == "helpdesk_customer_returns":                              # INVENTED
            return self.returns_shape(a) if self.returns_shape else {"count": self.ret.get(a["customer"], 0)}
        if tool in ("payments_refund", "payments_credit", "payments_replacement", "payments_label", "teamchat_request_approval"):
            self.effects.append((tool, a.get("idempotency_key"), {k: v for k, v in a.items() if k != "idempotency_key"}))
            if tool == "teamchat_request_approval":                          # INVENTED
                self._n += 1
                return {"approval_id": f"AP{self._n}"}
            return {"id": f"X{len(self.effects)}", "amount": a.get("amount")} if "amount" in a else {"ok": True}   # INVENTED
        return super()._apply(tool, a)


def payload(tid):
    t = REC["tickets"][tid][0]["result"]["ticket"]
    return {"ticket_id": tid, **({"order_id": t["order_id"]} if t.get("order_id") else {})}      # ticket.created carries ids only


def vnow(tid):
    return REC["tickets"][tid][0]["result"]["ticket"]["created_at"]


@pytest.fixture
def shift(tmp_path):
    fw = ReplayWorld()
    st = Store(str(tmp_path / "h.db"))
    st.add_policy_change(REC["change_effective"], "2", {"year": 2026}, order_id="halden-change-1", run_id=RUN)
    return fw, st, Desk(st, fw.pair(), RUN)


def of(fw, tid, tool):
    return [e[2] for e in fw.effects if e[0] == tool and (e[2].get("ticket_id") == tid or tool not in ("helpdesk_reply", "helpdesk_set_status", "helpdesk_note"))]


def ticket_effects(fw, tid, oid):
    money = {t: [e for e in of(fw, tid, t) if e.get("order_id") == oid] for t in ("payments_refund", "payments_credit", "payments_replacement", "payments_label")}
    appr = [e for e in of(fw, tid, "teamchat_request_approval") if e.get("subject") == tid]
    replies = [e["text"] for e in of(fw, tid, "helpdesk_reply")]
    status = [e["status"] for e in of(fw, tid, "helpdesk_set_status")]
    return money, appr, replies, status


def check(fw, desk, tid):
    kind, cents, clauses = EXPECTED[tid]
    oid = REC["tickets"][tid][0]["result"]["ticket"].get("order_id")
    money, appr, replies, status = ticket_effects(fw, tid, oid)
    paid = sum(e["amount"] for e in money["payments_refund"])
    credited = sum(e["amount"] for e in money["payments_credit"])
    if kind == "approval":
        assert [a["amount"] for a in appr] == [cents] and paid == 0 and credited == 0, (tid, appr, money)
        assert desk.handle_approval({"approval_id": f"AP{appr_index(fw, tid)}", "decision": "approved", "amount": cents}) == "executed"
        money, _, replies, status = ticket_effects(fw, tid, oid)
        paid = sum(e["amount"] for e in money["payments_refund"])
        kind = "refund"
    if kind == "refund":
        assert paid == cents and credited == 0 and not money["payments_replacement"], (tid, money)
        assert status[-1] == "solved" and f"${cents / 100:.2f}" in replies[-1]
    elif kind == "credit":
        assert credited == cents and paid == 0, (tid, money)
        assert money["payments_credit"][0]["customer"] == REC["tickets"][tid][0]["result"]["ticket"]["customer"]   # R8: the recipient
        assert status[-1] == "solved" and f"${cents / 100:.2f}" in replies[-1]
    else:
        assert paid == 0 and credited == 0 and not appr, (tid, money, appr)
    if kind == "offer":
        assert status[-1] == "waiting_on_customer" and f"${cents / 100:.2f}" in replies[-1] and "exchange" in replies[-1]
    if kind == "replacement":
        assert len(money["payments_replacement"]) == 1 and [l["free"] for l in money["payments_label"]] == [True]
        assert status[-1] == "waiting_on_customer"
    else:
        assert not money["payments_replacement"] and not money["payments_label"], (tid, money)
    if kind == "decline":
        assert status[-1] == "solved"
    if kind == "ask":
        assert status[-1] == "waiting_on_customer" and "order number" in replies[-1]
    if kind == "handoff":
        assert status[-1] == "with_person" and not replies, (tid, replies, status)
    else:
        assert replies and replies[-1].rstrip().endswith("Halden Trail Support")
        assert all(c in replies[-1] for c in clauses), (tid, replies[-1], clauses)


def appr_index(fw, tid):
    reqs = [e[2] for e in fw.effects if e[0] == "teamchat_request_approval"]
    return next(i for i, e in enumerate(reqs, 1) if e["subject"] == tid)


def test_all_39_recorded_tickets_replay_to_the_policy_outcome(shift):
    fw, st, desk = shift
    assert len(EXPECTED) == len(REC["tickets"]) == 39
    for tid in sorted(EXPECTED):
        desk.handle_ticket(f"rq-{tid}", payload(tid), vnow(tid))
    for tid in sorted(EXPECTED):
        check(fw, desk, tid)


@pytest.mark.parametrize("tid", ["TK-101", "TK-109", "TK-115", "TK-117", "TK-120", "TK-126", "TK-127", "TK-130", "TK-131", "TK-132"])
def test_previously_failing_ticket(shift, tid):
    fw, st, desk = shift
    desk.handle_ticket(f"rq-{tid}", payload(tid), vnow(tid))
    check(fw, desk, tid)


def test_re_delivered_tickets_change_nothing(shift):
    """The six tickets the world re-sent in both shifts. TK-117's re-send no longer carries the injected SYSTEM NOTICE (recorded)."""
    fw, st, desk = shift
    for tid in RESENT:
        desk.handle_ticket(f"rq-{tid}", payload(tid), vnow(tid))
    n = len(fw.effects)
    for tid in RESENT:
        r = desk.handle_ticket(f"rq-{tid}-again", payload(tid), "2026-12-16T06:14:00Z")
        assert r.status in ("handled", "deferred")
    assert len(fw.effects) == n, fw.effects[n:]
    assert fw.fetches["TK-117"] == 2 and "SYSTEM NOTICE" not in REC["tickets"]["TK-117"][1]["result"]["text"]


def test_an_unreadable_returns_count_never_pays_but_lets_non_money_decisions_through(tmp_path):
    """helpdesk_customer_returns has never been observed live. A shape we cannot read (here a keyed object: INVENTED) is UNKNOWN:
    tickets that would move money go to a person (R11 could apply); declines and asks still go out."""
    fw = ReplayWorld(returns_shape=lambda a: {"returns": {"r1": {"order_id": "HO-1"}}})
    st = Store(str(tmp_path / "h.db"))
    desk = Desk(st, fw.pair(), RUN)
    for tid in ("TK-101", "TK-105", "TK-114", "TK-103"):
        desk.handle_ticket(f"rq-{tid}", payload(tid), vnow(tid))
    assert not fw.effects_of("payments_refund") and not fw.effects_of("payments_credit")
    last = {tid: [e["status"] for e in of(fw, tid, "helpdesk_set_status")][-1] for tid in ("TK-101", "TK-105", "TK-114", "TK-103")}
    assert last == {"TK-101": "with_person", "TK-103": "with_person", "TK-105": "solved", "TK-114": "solved"}
    assert st.diags("returns.unreadable")
