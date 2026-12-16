"""Recovery when an approval.decided webhook never produces a decision (lost, unparseable, never delivered).

The world sends each webhook at +0, +5 s, +30 s and +2 min and then stops; relay webhook items have never been captured, so a parse
failure is possible. Open approvals are therefore polled with teamchat_get_approval (status: pending | approved | rejected) once they
have had time to be decided, and a decision goes through the same path as a webhook (handle_approval claims it atomically).
Assumed: the status key of the answer (`status`, with `decision`/`state` accepted) and whether it repeats the amount.
"""
import pytest

import harness.halden.desk as dk
from harness.halden.desk import Desk
from harness.store import scope
from tests.fakes import ticket
from tests.test_adversarial_probe import D14, E, money  # noqa: F401  (E is a fixture)
from tests.test_safety_escalation import FIRE, _msg

WEBHOOK = {"approval_id": "AP1", "decision": "approved", "amount": 41200}


@pytest.fixture
def open_approval(E, monkeypatch):
    fw, st, d = E
    monkeypatch.setattr(dk, "APPROVAL_POLL_AFTER_S", 0.0)
    monkeypatch.setattr(dk, "APPROVAL_POLL_EVERY_S", 0.0)
    d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    assert st.get_ticket(scope("run1", "T2"))["state"] == "awaiting_approval"
    return fw, st, d


def polls(fw):
    return [c for c in fw.calls if c[1] == "teamchat_get_approval"]


def refunds(fw):
    return [e[2]["amount"] for e in fw.effects_of("payments_refund")]


def test_a_lost_approved_webhook_is_recovered_by_polling_and_pays_exactly_once(open_approval):
    fw, st, d = open_approval
    fw.approval_status["AP1"] = "approved"
    d.retry_pending()
    assert refunds(fw) == [41200] and st.get_ticket(scope("run1", "T2"))["state"] == "decided"
    assert st.diags("approval.polled") == [{"approval": "AP1", "decision": "approved"}]
    d.retry_pending(); d.retry_pending()
    assert len(polls(fw)) == 1 and refunds(fw) == [41200]                                # a decided approval is not polled again
    assert d.handle_approval(WEBHOOK) == "duplicate" and refunds(fw) == [41200]            # the webhook finally arriving changes nothing


def test_a_rejected_status_is_recovered_without_money(open_approval):
    fw, st, d = open_approval
    fw.approval_status["AP1"] = "rejected"
    d.retry_pending()
    assert refunds(fw) == [] and st.get_ticket(scope("run1", "T2"))["state"] == "handed"
    assert any("could not approve" in e[2]["text"] for e in fw.effects_of("helpdesk_reply"))


@pytest.mark.parametrize("status", ["pending", "", "weird"])
def test_a_pending_or_unknown_status_changes_nothing(open_approval, status):
    fw, st, d = open_approval
    fw.approval_status["AP1"] = status
    d.retry_pending()
    assert polls(fw) and refunds(fw) == [] and st.get_ticket(scope("run1", "T2"))["state"] == "awaiting_approval"
    assert st.get_approval(scope("run1", "AP1"))["decision"] is None


def test_polling_waits_until_the_webhook_has_had_time_to_arrive(E):
    fw, st, d = E                                                                         # the default 45 s grace period
    d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    fw.approval_status["AP1"] = "approved"
    d.retry_pending()
    assert polls(fw) == [] and refunds(fw) == []


def test_polling_is_rate_limited_per_approval(E, monkeypatch):
    fw, st, d = E
    monkeypatch.setattr(dk, "APPROVAL_POLL_AFTER_S", 0.0)
    monkeypatch.setattr(dk, "APPROVAL_POLL_EVERY_S", 3600.0)
    d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    d.retry_pending(); d.retry_pending(); d.retry_pending()
    assert len(polls(fw)) == 1


def test_a_failing_poll_is_recorded_and_retried_later_and_moves_no_money(open_approval):
    fw, st, d = open_approval
    fw.fail["teamchat_get_approval"] = ["503"] * 8
    d.retry_pending()
    assert st.diags("approval.poll_error") and refunds(fw) == []
    fw.fail["teamchat_get_approval"] = []
    fw.approval_status["AP1"] = "approved"
    d.retry_pending()
    assert refunds(fw) == [41200]


def test_a_polled_amount_that_differs_from_the_request_is_handed_to_a_person_not_paid(open_approval):
    fw, st, d = open_approval
    fw.approval_status["AP1"] = "approved"
    fw.approval_status_amount["AP1"] = 99900
    d.retry_pending()
    assert refunds(fw) == [] and st.get_ticket(scope("run1", "T2"))["state"] == "handed" and st.diags("approval.amount_mismatch")


def test_the_status_may_be_reported_under_decision_or_state(open_approval):
    fw, st, d = open_approval
    real = fw._apply
    fw._apply = lambda tool, a: ({"approval_id": a["approval_id"], "decision": "approved"} if tool == "teamchat_get_approval" else real(tool, a))
    d.retry_pending()
    assert refunds(fw) == [41200]


def test_a_polled_decision_on_an_escalated_ticket_is_held_not_paid(open_approval):
    fw, st, d = open_approval
    d.handle_ticket("r2", _msg(fw, "T2", FIRE, "A-1002"), D14)
    assert st.get_ticket(scope("run1", "T2"))["data"]["safety_hold"]
    fw.approval_status["AP1"] = "approved"
    d.retry_pending()
    assert refunds(fw) == [] and st.diags("approval.safety_hold")


def test_a_webhook_first_then_polling_does_nothing_more(open_approval):
    fw, st, d = open_approval
    assert d.handle_approval(WEBHOOK) == "executed"
    fw.approval_status["AP1"] = "approved"
    d.retry_pending()
    assert refunds(fw) == [41200] and polls(fw) == []


def test_only_this_runs_approvals_are_polled(open_approval):
    fw, st, d = open_approval
    other = Desk(st, fw.pair(), "run2")
    fw.approval_status["AP1"] = "approved"
    other.retry_pending()
    assert polls(fw) == [] and refunds(fw) == []


def test_polling_survives_a_restart(open_approval):
    fw, st, d = open_approval
    fw.approval_status["AP1"] = "approved"
    Desk(st, fw.pair(), "run1").retry_pending()                                           # a fresh process on the same store
    assert refunds(fw) == [41200]
