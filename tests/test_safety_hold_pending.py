"""Safety invariant: once a ticket is escalated (R11 hand-off) or handed to a person, an outstanding approval can never cause an
automatic payment, however the decision arrives (late, replayed, first decision, after a restart).

Every assertion about payments looks at ATTEMPTED calls (fw.calls, including calls that fail with 503/refusal), not only
at effects that succeeded.
"""
import pytest

import harness.halden.desk as dk
from harness.halden.desk import Desk
from harness.store import scope
from harness.world import Transient
from tests.fakes import line, ticket
from tests.test_adversarial_probe import D14, E, money  # noqa: F401  (E is a fixture)
from tests.test_safety_escalation import FIRE, LAWYER, _msg, _notes

APPROVED = {"approval_id": "AP1", "decision": "approved", "amount": 41200}
MUTATING = {"payments_refund", "payments_credit", "payments_exchange", "payments_replacement", "payments_label"}


def attempts(fw):
    """Every attempted payment mutation, whether or not the world accepted it."""
    return [c for c in fw.calls if c[1] in MUTATING]


def no_payment(fw):
    assert attempts(fw) == [] and money(fw) == []


def _pending(fw, st, d):
    """The approval is requested and recorded, then the help-desk note fails: the ticket stays 'pending'."""
    fw.fail["helpdesk_note"] = ["503"] * 8
    r = d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    fw.fail["helpdesk_note"] = []
    row = st.get_ticket(scope("run1", "T2"))
    assert r.status == "deferred" and row["state"] == "pending" and row["data"]["pending"]["approval_id"] == "AP1"
    assert st.get_approval(scope("run1", "AP1"))["decision"] is None
    return row


def _followup(fw, d, text, rid="r2", tid="T2", order="A-1002"):
    return d.handle_ticket(rid, _msg(fw, tid, text, order), D14)


def _give_up(st, d, monkeypatch):
    monkeypatch.setattr(dk, "PENDING_GIVE_UP_S", -1)
    d.retry_pending()
    assert st.get_ticket(scope("run1", "T2"))["state"] == "handed"


def _exception_handoff(fw, st, d):
    fw.fail["payments_get_order"] = ["refuse"] * 3          # the order lookup is refused while re-processing: escalates
    _followup(fw, d, "any update?")
    fw.fail["payments_get_order"] = []
    assert st.get_ticket(scope("run1", "T2"))["state"] == "handed"


# ======================== blocker 3: injury / legal while the ticket is still 'pending' ===================
@pytest.mark.parametrize("pay_mode", [None, "503", "refuse"])
def test_injury_during_approval_outage_holds_the_late_approval(E, pay_mode):
    """The audit's exact failure sequence; with a failing Payments API an attempt would still be recorded in fw.calls."""
    fw, st, d = E
    _pending(fw, st, d)
    r = _followup(fw, d, FIRE)
    row = st.get_ticket(scope("run1", "T2"))
    assert r.status == "handled" and "R11" in r.clauses and row["state"] == "handed" and row["data"]["safety_hold"] is True
    if pay_mode:
        fw.fail["payments_refund"] = [pay_mode] * 5
    assert d.handle_approval(APPROVED) == "held"
    no_payment(fw)
    assert st.diags("approval.safety_hold") and len(_notes(fw, "safety hold")) == 1
    d.handle_approval(APPROVED); d.retry_pending()            # replays and the retry loop attempt nothing either
    no_payment(fw)


def test_legal_threat_during_approval_outage_holds_the_late_approval(E):
    fw, st, d = E
    _pending(fw, st, d)
    _followup(fw, d, LAWYER)
    assert st.get_ticket(scope("run1", "T2"))["data"]["safety_hold"] is True
    assert d.handle_approval(APPROVED) == "held"
    no_payment(fw)


def test_hold_is_set_before_a_failing_handoff_write(E):
    """The hand-off note itself hits the outage: the hold must already be persisted, or the approval would pay."""
    fw, st, d = E
    _pending(fw, st, d)
    fw.fail["helpdesk_note"] = ["503"] * 8
    r = _followup(fw, d, FIRE)
    assert r.status == "deferred" and st.get_ticket(scope("run1", "T2"))["state"] == "pending"      # NOT yet handed
    assert st.get_ticket(scope("run1", "T2"))["data"]["safety_hold"] is True
    assert d.handle_approval(APPROVED) == "held"
    no_payment(fw)
    fw.fail["helpdesk_note"] = []
    d.retry_pending(); d.retry_pending()                      # the outage clears: the hand-off completes, still no payment
    assert st.get_ticket(scope("run1", "T2"))["state"] == "handed"
    no_payment(fw)


def test_restart_with_ticket_still_pending_and_decision_recorded_pays_nothing(E):
    """Fails if the hold is removed: the ticket is still 'pending' (hand-off write failing), so only the hold stops the
    approval loop of a restarted process from paying."""
    fw, st, d = E
    _pending(fw, st, d)
    fw.fail["helpdesk_note"] = ["503"] * 50
    _followup(fw, d, FIRE)
    assert st.get_ticket(scope("run1", "T2"))["state"] == "pending"
    assert st.claim_approval_decision(scope("run1", "AP1"), "approved", "41200") == "execute"     # decided, never applied
    d2 = Desk(st, fw.pair(), "run1")                           # process restart: only the store survives
    d2.retry_pending(); d2.retry_pending()
    no_payment(fw)
    with pytest.raises(Exception):                            # the hold note hits the outage; the decision is still never applied
        d2.handle_approval(APPROVED)
    no_payment(fw)


def test_restart_then_fresh_approval_is_held(E):
    fw, st, d = E
    _pending(fw, st, d)
    _followup(fw, d, FIRE)
    d2 = Desk(st, fw.pair(), "run1")
    d2.retry_pending()
    assert d2.handle_approval(APPROVED) == "held"
    no_payment(fw)


def test_dispute_opening_during_approval_outage_also_holds(E):
    """Any R11 hand-off with an approval outstanding must stop the money, not only injury or a legal threat."""
    fw, st, d = E
    _pending(fw, st, d)
    fw.orders["A-1002"]["open_dispute"] = True
    d.retry_pending()
    row = st.get_ticket(scope("run1", "T2"))
    assert row["state"] == "handed" and row["data"].get("safety_hold") is True
    assert d.handle_approval(APPROVED) == "held"
    no_payment(fw)


def test_crash_between_recording_the_approval_and_storing_pending_still_holds(E):
    """The approvals table, not ticket data, decides whether an approval is open."""
    fw, st, d = E
    row = _pending(fw, st, d)
    data = dict(row["data"]); data.pop("pending")                # a crash before _store_result(pending=...)
    st.update_ticket(scope("run1", "T2"), data=data)
    assert "pending" not in st.get_ticket(scope("run1", "T2"))["data"] and st.get_approval(scope("run1", "AP1"))
    d2 = Desk(st, fw.pair(), "run1")
    _followup(fw, d2, FIRE)
    assert st.get_ticket(scope("run1", "T2"))["data"]["safety_hold"] is True
    assert d2.handle_approval(APPROVED) == "held"
    no_payment(fw)


# ======================== high 1: injury while an earlier follow-up is resuming ===========================
def _accepted_credit_with_note_outage(fw, st, d):
    d.handle_ticket("r1", ticket("TP", "Order A-2000. Never worn.", order="A-2000"), D14)         # late: offered credit or exchange
    fw.fail["helpdesk_note"] = ["503"] * 8
    try:
        d.handle_ticket("r2", ticket("TP", "I'll take the store credit.", order="A-2000"), D14)
    except Transient:
        pass
    fw.fail["helpdesk_note"] = []
    row = st.get_ticket(scope("run1", "TP"))
    assert row["state"] == "pending" and row["data"]["resume_followup"] and row["data"]["pending"]
    return row["data"]["pending"]["approval_id"]


def test_injury_during_a_resumed_followup_is_not_dropped(E):
    fw, st, d = E
    aid = _accepted_credit_with_note_outage(fw, st, d)
    r = _followup(fw, d, FIRE, rid="r3", tid="TP", order="A-2000")
    row = st.get_ticket(scope("run1", "TP"))
    assert row["state"] == "handed" and row["data"]["safety_hold"] is True and r.status == "handled"
    amt = int(round(float(st.get_approval(scope("run1", aid))["amount"]) * 100))
    assert d.handle_approval({"approval_id": aid, "decision": "approved", "amount": amt}) == "held"
    no_payment(fw)
    assert fw.effects_of("helpdesk_set_status")[-1][2]["status"] == "with_person"


def test_resumed_followup_without_a_safety_report_still_completes_the_credit_flow(E):
    fw, st, d = E
    aid = _accepted_credit_with_note_outage(fw, st, d)
    d.retry_pending()
    assert st.get_ticket(scope("run1", "TP"))["state"] == "awaiting_approval"
    amt = int(round(float(st.get_approval(scope("run1", aid))["amount"]) * 100))
    assert d.handle_approval({"approval_id": aid, "decision": "approved", "amount": amt}) == "executed"
    assert [c[1] for c in attempts(fw)] == ["payments_credit"]


# ======================== high 2 / medium 3: handed tickets ===============================================
def test_injury_after_giveup_handoff_holds_the_outstanding_approval(E, monkeypatch):
    fw, st, d = E
    _pending(fw, st, d)
    _give_up(st, d, monkeypatch)
    _followup(fw, d, FIRE)
    assert st.get_ticket(scope("run1", "T2"))["data"]["safety_hold"] is True
    assert d.handle_approval(APPROVED) == "held"
    no_payment(fw)


def test_injury_after_exception_handoff_holds_the_outstanding_approval(E):
    fw, st, d = E
    _pending(fw, st, d)
    _exception_handoff(fw, st, d)
    _followup(fw, d, FIRE, rid="r3")
    assert st.get_ticket(scope("run1", "T2"))["data"]["safety_hold"] is True
    assert d.handle_approval(APPROVED) == "held"
    no_payment(fw)


@pytest.mark.parametrize("how", ["giveup", "exception"])
def test_first_approval_decision_on_a_handed_ticket_refuses_payment_and_tells_a_person(E, monkeypatch, how):
    fw, st, d = E
    _pending(fw, st, d)
    _give_up(st, d, monkeypatch) if how == "giveup" else _exception_handoff(fw, st, d)
    replies = len(fw.effects_of("helpdesk_reply"))
    fw.fail["payments_refund"] = ["503"] * 5                      # even a failing API must not be touched
    assert d.handle_approval(APPROVED) == "handed"
    no_payment(fw)
    assert st.get_approval(scope("run1", "AP1"))["decision"] == "approved" and st.get_approval(scope("run1", "AP1"))["decided_amount"] == "41200"
    assert len(_notes(fw, "manual handling is required")) == 1 and st.diags("approval.handed_refused")
    assert st.get_ticket(scope("run1", "T2"))["state"] == "handed" and len(fw.effects_of("helpdesk_reply")) == replies   # no customer message
    n = len(fw.effects)
    assert d.handle_approval(APPROVED) == "handed"               # a replay changes nothing and does not notify twice
    d.retry_pending()
    assert len(fw.effects) == n and len(_notes(fw, "manual handling is required")) == 1
    no_payment(fw)


def test_handed_refusal_survives_a_note_outage_and_notifies_on_replay(E, monkeypatch):
    fw, st, d = E
    _pending(fw, st, d)
    _give_up(st, d, monkeypatch)
    fw.fail["helpdesk_note"] = ["503"] * 8
    with pytest.raises(Transient):
        d.handle_approval(APPROVED)
    fw.fail["helpdesk_note"] = []
    assert st.get_approval(scope("run1", "AP1"))["decision"] == "approved"      # the decision is kept
    assert d.handle_approval(APPROVED) == "handed" and len(_notes(fw, "manual handling is required")) == 1
    no_payment(fw)


# ======================== behaviour that must NOT change ====================================================
def test_no_escalation_the_late_approval_still_pays_once(E):
    fw, st, d = E
    _pending(fw, st, d)
    d.retry_pending()                                          # outage over: the note goes through, the ticket awaits approval
    row = st.get_ticket(scope("run1", "T2"))
    assert row["state"] == "awaiting_approval" and "safety_hold" not in row["data"]
    assert d.handle_approval(APPROVED) == "executed"
    assert [(c[1], c[2]["amount"]) for c in attempts(fw)] == [("payments_refund", 41200)]
    d.handle_approval(APPROVED)
    assert len(attempts(fw)) == 1 and len(fw.effects_of("payments_refund")) == 1


def test_replay_after_payment_and_a_later_handoff_is_quiet(E):
    """Money already moved; a safety report then hands the ticket off. Replaying the approval must not claim 'manual handling'."""
    fw, st, d = E
    d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    assert d.handle_approval(APPROVED) == "executed"
    _followup(fw, d, FIRE)
    assert st.get_ticket(scope("run1", "T2"))["state"] == "handed"
    n, paid = len(fw.effects), len(attempts(fw))
    assert d.handle_approval(APPROVED) == "duplicate"
    assert len(fw.effects) == n and len(attempts(fw)) == paid == 1 and not _notes(fw, "manual handling is required")


def test_ordinary_handoff_without_an_approval_sets_no_hold_and_no_payment(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T10", "Order A-1010. Too small.", order="A-1010"), D14)      # 4 returns in 90 days: R11 hand-off
    row = st.get_ticket(scope("run1", "T10"))
    assert row["state"] == "handed" and "safety_hold" not in row["data"]
    no_payment(fw)


def test_injury_after_an_ordinary_handoff_without_approval_sets_no_hold(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T10", "Order A-1010. Too small.", order="A-1010"), D14)
    d.handle_ticket("r2", _msg(fw, "T10", FIRE, "A-1010"), D14)
    assert "safety_hold" not in st.get_ticket(scope("run1", "T10"))["data"]
    no_payment(fw)


def test_rejected_approval_is_unchanged_and_sets_no_hold(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    assert st.get_ticket(scope("run1", "T2"))["state"] == "awaiting_approval"
    assert d.handle_approval({"approval_id": "AP1", "decision": "rejected"}) == "rejected"
    row = st.get_ticket(scope("run1", "T2"))
    assert row["state"] == "handed" and "safety_hold" not in row["data"]
    no_payment(fw)
    assert d.handle_approval({"approval_id": "AP1", "decision": "rejected"}) == "duplicate"


def test_injury_after_a_rejected_approval_sets_no_hold(E):
    """A rejected approval can never pay, so it is not an 'open approval' and the ordinary safety path runs unchanged."""
    fw, st, d = E
    d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    assert d.handle_approval({"approval_id": "AP1", "decision": "rejected"}) == "rejected"
    _followup(fw, d, FIRE)
    row = st.get_ticket(scope("run1", "T2"))
    assert row["state"] == "handed" and "safety_hold" not in row["data"] and len(_notes(fw, "Safety: customer reported injury")) == 1
    no_payment(fw)


def test_a_hold_on_one_ticket_does_not_block_another_tickets_approval(E):
    fw, st, d = E
    fw.add_order("A-3000", "e30@x.com", "2025-11-30", [line("L1", "Parka", 30000)])
    _pending(fw, st, d)
    _followup(fw, d, FIRE)
    d.handle_ticket("r5", ticket("T3", "Order A-3000. Unused.", order="A-3000"), D14)
    assert st.get_ticket(scope("run1", "T3"))["state"] == "awaiting_approval"
    assert d.handle_approval(APPROVED) == "held"
    assert d.handle_approval({"approval_id": "AP2", "decision": "approved", "amount": 29200}) == "executed"
    assert [c[2]["order_id"] for c in attempts(fw)] == ["A-3000"]
