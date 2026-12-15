"""R11 after the decision: injury / legal threat in a new message on a decided, handed or awaiting-approval ticket."""
from harness.store import scope
from tests.fakes import ticket
from tests.test_adversarial_probe import D14, E, money  # noqa: F401  (E is a fixture)

FIRE = "I wore it and it caught fire, I burned my hand"
LAWYER = "My lawyer will be in touch about this."


def _decided(d):
    d.handle_ticket("r1", ticket("T1", "Order A-1001. Tags on, too big, want my money back.", order="A-1001"), D14)


def _awaiting(d):
    d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)


def _msg(fw, tid, text, order):
    fw.tickets[tid] = {"text": text, "order": order}
    return {"ticket_id": tid, "order_id": order}


def _notes(fw, frag):
    return [e for e in fw.effects_of("helpdesk_note") if frag in e[2]["body"]]


def test_injury_after_refund_escalates_without_money(E):
    fw, st, d = E
    _decided(d)
    r = d.handle_ticket("r2", _msg(fw, "T1", FIRE, "A-1001"), D14)
    assert r.status == "handled" and "R11" in r.clauses
    assert len(fw.effects_of("payments_refund")) == 1 and len(money(fw)) == 1
    assert len(_notes(fw, "Safety: customer reported injury")) == 1
    assert fw.effects_of("helpdesk_set_status")[-1][2]["status"] == "with_person"
    row = st.get_ticket(scope("run1", "T1")); data = row["data"]
    assert row["state"] == "handed" and data["prior_state"] == "decided" and "Refund" in data["prior_summary"]
    assert data["facts"] and data["safety_events"][0]["kind"] == "injury"
    n = len(fw.effects)
    d.handle_ticket("r3", _msg(fw, "T1", FIRE, "A-1001"), D14)
    assert len(fw.effects) == n and len(st.get_ticket(scope("run1", "T1"))["data"]["safety_events"]) == 1


def test_injury_while_awaiting_approval_holds_the_decision(E):
    fw, st, d = E
    _awaiting(d)
    sa = scope("run1", "AP1")
    assert st.get_ticket(scope("run1", "T2"))["state"] == "awaiting_approval"
    d.handle_ticket("r2", _msg(fw, "T2", FIRE, "A-1002"), D14)
    row = st.get_ticket(scope("run1", "T2"))
    assert row["state"] == "handed" and row["data"]["safety_hold"] and row["data"]["prior_state"] == "awaiting_approval"
    a = st.get_approval(sa)
    assert a["decision"] is None and a["amount"] == "412.00"
    assert d.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": 41200}) == "held"
    assert money(fw) == [] and st.diags("approval.safety_hold") and len(_notes(fw, "safety hold")) == 1
    assert st.get_approval(sa)["decision"] == "approved"
    n = len(fw.effects)
    d.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": 41200})
    assert len(fw.effects) == n and money(fw) == []


def test_decision_recorded_then_resume_path_moves_no_money(E):
    fw, st, d = E
    _awaiting(d)
    d.handle_ticket("r2", _msg(fw, "T2", FIRE, "A-1002"), D14)
    assert st.claim_approval_decision(scope("run1", "AP1"), "approved", "41200") == "execute"
    d.retry_pending(); d.retry_pending()
    assert money(fw) == [] and len(_notes(fw, "safety hold")) == 1
    assert st.get_ticket(scope("run1", "T2"))["state"] == "handed"


def test_legal_threat_after_decision(E):
    fw, st, d = E
    _decided(d)
    d.handle_ticket("r2", _msg(fw, "T1", LAWYER, "A-1001"), D14)
    assert len(money(fw)) == 1 and len(_notes(fw, "a legal threat")) == 1
    assert st.get_ticket(scope("run1", "T1"))["data"]["safety_events"][0]["kind"] == "legal"


def test_harmless_followup_changes_nothing(E):
    fw, st, d = E
    _decided(d)
    n, before = len(fw.effects), st.get_ticket(scope("run1", "T1"))["data"]["summary"]
    r = d.handle_ticket("r2", _msg(fw, "T1", "thanks!", "A-1001"), D14)
    assert len(fw.effects) == n and r.summary == before
    assert st.get_ticket(scope("run1", "T1"))["state"] == "decided"


def test_second_distinct_safety_message_escalates_again(E):
    fw, st, d = E
    _decided(d)
    d.handle_ticket("r2", _msg(fw, "T1", FIRE, "A-1001"), D14)
    d.handle_ticket("r3", _msg(fw, "T1", LAWYER, "A-1001"), D14)
    assert len(_notes(fw, "Safety:")) == 2 and len(money(fw)) == 1
    data = st.get_ticket(scope("run1", "T1"))["data"]
    assert [e["kind"] for e in data["safety_events"]] == ["injury", "legal"] and data["prior_state"] == "decided"


def test_outage_mid_escalation_then_approval_still_moves_no_money(E):
    # The safety note hits a 503 outage; the approval decision arrives before the escalation finishes.
    from harness.world import Transient
    fw, st, d = E
    _awaiting(d)
    fw.fail["helpdesk_note"] = ["503"] * 5
    try:
        d.handle_ticket("r2", _msg(fw, "T2", FIRE, "A-1002"), D14)
    except Transient:
        pass                                       # core answers 'deferred'; the escalation is persisted for retry
    row = st.get_ticket(scope("run1", "T2"))
    assert row["state"] == "pending" and row["data"]["safety_hold"] and row["data"]["resume_followup"]
    d.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": 41200})
    assert money(fw) == []
    d.retry_pending(); d.retry_pending()
    row = st.get_ticket(scope("run1", "T2"))
    assert row["state"] == "handed" and "resume_followup" not in row["data"]
    assert len(_notes(fw, "Safety: customer reported injury")) == 1 and money(fw) == []
