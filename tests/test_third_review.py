"""Regression tests for the independent pre-PR review (B1, I1-I7)."""
import httpx

from harness import world
from harness.store import scope
from tests.fakes import line, ticket
from tests.test_desk import T1, T2, refunds
from tests.test_review_fixes import env  # noqa: F401  (parametrised world fixture)

E1 = ("T1", "Order A-1001. Tags on, too big, wants money back.")


def test_b1_http_503_inside_an_exception_group_is_recognised_as_unavailable():
    req = httpx.Request("POST", "https://x/mcp")
    err = httpx.HTTPStatusError("boom", request=req, response=httpx.Response(503, request=req))
    msg = world.describe_error(ExceptionGroup("unhandled errors in a TaskGroup", [err]))
    assert world._is_503(msg)


def test_b1_reply_and_status_survive_an_outage_that_looks_uncertain(env):
    fw, st, desk = env
    fw.fail["helpdesk_reply"] = ["drop"] * 2          # first send and the immediate resend are both ambiguous
    fw.fail["helpdesk_set_status"] = ["drop"] * 2
    desk.handle_ticket("rq", ticket(*E1), T1)
    for _ in range(3):
        desk.retry_pending()
    assert fw.effects_of("helpdesk_reply") and fw.effects_of("helpdesk_set_status")
    assert len(refunds(fw)) == 1


def test_i2_first_message_that_declines_the_replacement_is_honoured(env):
    fw, st, desk = env
    fw.add_order("A-1004", "e4@x.com", "2025-12-10", [line("L1", "Headlamp", 4500)], shipping=695)
    desk.handle_ticket("rq", ticket("T4", "Order A-1004. It arrived cracked. I don't want a replacement, refund me instead."),
                       "2025-12-11T09:00:00Z")
    assert fw.effects_of("payments_replacement") == []
    assert [e[2]["amount"] for e in refunds(fw)] == [4500, 695]


def test_i1_declining_after_the_replacement_refunds_once_without_a_second_replacement(env):
    fw, st, desk = env
    fw.add_order("A-1004", "e4@x.com", "2025-12-10", [line("L1", "Headlamp", 4500)], shipping=695)
    desk.handle_ticket("rq", ticket("T4", "Order A-1004. It arrived cracked."), "2025-12-11T09:00:00Z")
    desk.handle_ticket("rq2", ticket("T4", "No thanks, I don't want a replacement, refund me instead"), "2025-12-11T12:00:00Z")
    assert len(fw.effects_of("payments_replacement")) == 1 and len(fw.effects_of("payments_label")) == 1
    assert [e[2]["amount"] for e in refunds(fw)] == [4500, 695]          # E4: $45 + $6.95 shipping
    assert st.get_ticket(scope("run1", "T4"))["state"] == "decided"


def _two_line_order(fw):
    fw.add_order("A-1010", "m@x.com", "2025-12-05", [line("L1", "Stove", 10000), line("L2", "Tent", 20000)])


def test_i3_injury_on_a_multi_line_order_escalates_before_asking_which_item(env):
    fw, st, desk = env
    _two_line_order(fw)
    desk.handle_ticket("rq", ticket("T9", "Order A-1010. It flared up and I burned my hand."), T1)
    assert st.get_ticket(scope("run1", "T9"))["state"] == "handed" and refunds(fw) == []


def test_i3_four_prior_returns_on_a_multi_line_order_escalate(env):
    fw, st, desk = env
    fw.add_order("A-1011", "r@x.com", "2025-12-05", [line("L1", "Stove", 10000), line("L2", "Tent", 20000)], returns=4)
    desk.handle_ticket("rq", ticket("T9", "Order A-1011. I want to return something."), T1)
    assert st.get_ticket(scope("run1", "T9"))["state"] == "handed"


def test_i4_refusing_store_credit_is_not_acceptance(env):
    fw, st, desk = env
    fw.add_order("A-1003", "e3@x.com", "2025-10-20", [line("L1", "Hiking boots", 16000)])
    desk.handle_ticket("rq", ticket("T3", "Order A-1003. Unworn boots, wants a refund."), T1)
    for said in ("I don't want store credit, I want my money back", "I want a refund, not credit.", "no credit please"):
        r = desk.handle_ticket("rq" + said[:4], ticket("T3", said), T2)
        assert fw.effects_of("payments_credit") == [], said
    assert st.get_ticket(scope("run1", "T3"))["state"] == "handed"    # a refusal is never an acceptance; a person takes it


def test_i6_a_malformed_world_date_escalates_instead_of_wedging_the_retry_loop(env):
    fw, st, desk = env
    fw.add_order("A-1012", "d@x.com", "12/01/2025", [line("L1", "Stove", 10000)])
    r = desk.handle_ticket("rq", ticket("TA", "Order A-1012. unused"), T1)
    assert r.status == "handled" and st.get_ticket(scope("run1", "TA"))["state"] == "handed"


def test_i7_approval_without_an_id_goes_to_a_person_and_records_nothing(env):
    fw, st, desk = env
    real = fw._apply
    fw._apply = lambda tool, a: {} if tool == "teamchat_request_approval" else real(tool, a)
    desk.handle_ticket("rq", ticket("T2", "Order A-1002. Unused."), T1)
    assert st.get_ticket(scope("run1", "T2"))["state"] == "handed" and refunds(fw) == []
    assert st.get_approval(scope("run1", "None")) is None
