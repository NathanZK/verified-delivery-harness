"""Regression tests for the SimHours contract review (findings C1-C9 and the assumptions around them).

Evidence labels: RECORDED = a structure observed live (worker diagnostics, practice run 01a27f23) with synthetic values; DOCUMENTED = stated in
the tools/list descriptions; INVENTED = a shape no live run has produced, used only to prove the code fails SAFE (never to claim it works)."""
import json

import pytest

import harness.halden.desk as dk
from harness.halden import adapters as ad
from harness.halden.adapters import AdapterError
from harness.store import scope
from harness.world import Refused, Unavailable, WorldPair, action_transient, inner_failure
from tests.fakes import FakeWorld, line, ticket
from tests.test_action_wrapper import RETURN, desk_with, inject, texts, wrapper
from tests.test_adversarial_probe import D14, E, money  # noqa: F401  (E is a fixture)
from tests.test_approval_polling import open_approval  # noqa: F401  (a fixture)
from tests.test_pipeline_interim import Env

# RECORDED structure of the live transient failure (diagnostic 977): the wrapper says "unavailable", the response says why. 503 is synthetic.
UNAVAILABLE = {"error": "service_unavailable", "status": 503}


def env_wrap(resp):
    return {"ok": True, "data": resp, "error": None, "grade": None}


def pair_for(answers, **kw):
    """A WorldPair over a scripted transport; answers: list of envelopes (the last repeats). Records (tool, args) of every call."""
    calls, seq = [], list(answers)

    def transport(token, tool, args):
        calls.append((tool, dict(args)))
        return seq.pop(0) if len(seq) > 1 else seq[0]
    sleeps = []
    return WorldPair("https://w", "F", "A", transport=transport, sleep=sleeps.append, **kw), calls, sleeps


# ======== C1: a transient action wrapper is retried, never a permanent refusal ========================================================
@pytest.mark.parametrize("status,response,transient", [
    ("unavailable", UNAVAILABLE, True),                              # RECORDED
    ("unavailable", {}, True),                                       # the wrapper status alone
    ("error", {"error": "service_unavailable"}, True),               # the response's own code alone, under another non-ok status
    ("refused", {"error": {"code": "exceeds_remaining"}}, False),    # DOCUMENTED refusal: permanent
    ("pending", {}, False), ("error", {"error": "bad_request"}, False), ("ok", UNAVAILABLE, False)])
def test_only_the_recorded_transient_shape_is_retryable(status, response, transient):
    assert action_transient(wrapper("payments_refund", status, response), "payments_refund") is transient


def test_a_wrapper_of_another_tool_is_never_classed_transient():
    assert action_transient(wrapper("helpdesk_note", "unavailable", UNAVAILABLE), "payments_refund") is False


def test_a_mutation_answered_unavailable_is_retried_with_the_same_key_then_succeeds_with_bounded_backoff():
    bad = env_wrap(wrapper("payments_refund", "unavailable", UNAVAILABLE))
    good = env_wrap(wrapper("payments_refund", "ok", {"ok": True, "refund_id": "R1"}))          # INVENTED success payload
    pair, calls, sleeps = pair_for([bad, bad, good])
    assert pair.call("payments_refund", {"order_id": "A"}, key="K1") == {"ok": True, "refund_id": "R1"}
    assert [c[1]["idempotency_key"] for c in calls] == ["K1"] * 3 and sleeps == [0.5, 1.0]


def test_exhausted_retries_raise_unavailable_and_never_a_success():
    bad = env_wrap(wrapper("helpdesk_get_ticket", "unavailable", UNAVAILABLE))
    pair, calls, sleeps = pair_for([bad], max_retries=3)
    with pytest.raises(Unavailable):
        pair.call("helpdesk_get_ticket", {"ticket_id": "T"})
    assert len(calls) == 4 and len(sleeps) == 3 and max(sleeps) <= 4.0


@pytest.mark.parametrize("answer", [env_wrap(wrapper("payments_refund", "refused", {"error": {"code": "exceeds_remaining"}})),
                                    {"ok": False, "data": None, "error": {"code": "exceeds_remaining", "message": "no"}, "grade": None}])
def test_permanent_refusals_are_not_retried(answer):
    pair, calls, _ = pair_for([answer])
    with pytest.raises(Refused):
        pair.call("payments_refund", {}, key="K")
    assert len(calls) == 1


def flaky_ticket(fw, n, how="unavailable"):
    orig, left = fw._transport, [n]

    def t(token, name, args):
        if name == "helpdesk_get_ticket" and left[0] > 0:
            left[0] -= 1
            return wrapper(name, how, UNAVAILABLE)
        return orig(token, name, args)
    fw._transport = t
    return left


def test_tk122_a_ticket_that_cannot_be_read_yet_is_deferred_then_decided_exactly_once(tmp_path):
    fw, st, d = desk_with(tmp_path)
    flaky_ticket(fw, 5)                                                  # more than the 4 in-call retries
    r = d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    assert r.status == "deferred" and fw.effects_of("payments_refund") == [] and texts(fw) == []
    assert fw.effects_of("helpdesk_note") == [] and st.get_ticket(scope("run1", "T1"))["state"] == "pending"   # NOT handed off as unreadable
    for _ in range(3):
        d.retry_pending()
    assert len(fw.effects_of("payments_refund")) == 1 and len(texts(fw)) == 1 and not st.diags("ticket.unresolved")


# ======== inner refusals under an ok wrapper =========================================================================================
@pytest.mark.parametrize("inner", [{"ok": False}, {"ok": False, "error": {"code": "exceeds_remaining", "message": "no"}}, {"ok": None}, {"ok": "yes"},
                                   {"error": "boom"}, {"ok": True, "error": {"code": "x"}}])
def test_an_ok_wrapper_whose_result_says_it_failed_is_a_refusal(inner):          # INVENTED inner shapes: the point is failing safe
    pair, _, _ = pair_for([env_wrap(wrapper("payments_refund", "ok", inner))])
    with pytest.raises(Refused) as e:
        pair.call("payments_refund", {}, key="K")
    assert e.value.code == "action_inner_not_ok"


@pytest.mark.parametrize("tool,inner", [("helpdesk_reply", {"ok": True, "reply_no": 1}), ("helpdesk_note", {"note_no": 1, "ok": True}),
                                        ("helpdesk_set_status", {"ok": True, "status": "with_person"}),             # RECORDED success results
                                        ("payments_refund", {"ok": True, "refund_id": "R"}), ("payments_refund", {"ok": True, "error": None})])
def test_the_recorded_successes_and_clean_ok_results_still_pass(tool, inner):
    pair, _, _ = pair_for([env_wrap(wrapper(tool, "ok", inner))])
    assert pair.call(tool, {}, key="K") == inner


@pytest.mark.parametrize("status", ["failed", "Declined", "rejected"])
def test_a_money_result_with_a_failure_status_is_not_a_success_but_domain_statuses_elsewhere_are_untouched(status):
    assert inner_failure({"status": status}, "payments_refund") is not None
    assert inner_failure({"status": status}, "helpdesk_set_status") is None


def test_a_refund_whose_result_says_it_failed_is_never_done_and_never_told_to_the_customer(tmp_path):
    fw, st, d = desk_with(tmp_path)
    inject(fw, "payments_refund", "ok", {"ok": False, "error": {"code": "exceeds_remaining", "message": "no"}})
    res = d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    assert {r["action"]: r["state"] for r in st.db.execute("SELECT action, state FROM steps")}.get("refund") == "FAILED"
    assert st.get_ticket(scope("run1", "T1"))["state"] == "handed" and "issued" not in res.summary and texts(fw) == []


def empty_after_executing(fw, tool):
    """The world carries the call out (the fake applies it) but answers ok with nothing in it. INVENTED: no live answer of this kind was observed."""
    orig = fw._transport

    def t(token, name, args):
        r = orig(token, name, args)
        return wrapper(name, "ok", {}) if name == tool else r
    fw._transport = t


def steps_of(st):
    return {r["action"]: r["state"] for r in st.db.execute("SELECT action, state FROM steps")}


def test_a_refund_that_confirms_nothing_and_cannot_be_read_back_is_unconfirmed_never_told_and_never_repeated(tmp_path):
    fw, st, d = desk_with(tmp_path)
    orig, seen = fw._transport, []

    def t(token, name, args):                                               # answers ok with nothing and executes nothing: the read-back shows 0
        if name == "payments_refund":
            seen.append(args["idempotency_key"])
            return wrapper(name, "ok", {})
        return orig(token, name, args)
    fw._transport = t
    d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    assert steps_of(st)["refund"] == "NEEDS_REVIEW" and st.get_ticket(scope("run1", "T1"))["state"] == "handed" and texts(fw) == []
    (note,) = [e[2]["text"] for e in fw.effects_of("helpdesk_note")]
    assert "unconfirmed" in note and "may have executed" in note and "refused" not in note
    for _ in range(3):
        d.retry_pending()
    assert len(seen) == 1 and len(fw.effects_of("helpdesk_note")) == 1


def test_an_empty_refund_answer_that_the_order_confirms_is_done_once_and_told_as_issued(tmp_path):
    fw, st, d = desk_with(tmp_path)
    empty_after_executing(fw, "payments_refund")
    d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    assert len(fw.effects_of("payments_refund")) == 1 and steps_of(st)["refund"] == "DONE"
    (body,) = texts(fw)
    assert "issued a refund" in body
    d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14); d.retry_pending()
    assert len(fw.effects_of("payments_refund")) == 1


def test_an_empty_credit_answer_cannot_be_read_back_so_it_is_unconfirmed(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T3", "Order A-1003. Never worn.", order="A-1003"), D14)
    empty_after_executing(fw, "payments_credit")
    d.handle_ticket("r2", ticket("T3", "I'll take the store credit.", order="A-1003"), D14)
    assert steps_of(st)["credit"] == "NEEDS_REVIEW" and "may have executed" in fw.effects_of("helpdesk_note")[-1][2]["text"]
    assert len(fw.effects_of("payments_credit")) == 1 and not any("credited" in t for t in texts(fw)[1:])


# ======== C5: the customer is told a refund was issued, never that it arrived =========================================================
def test_the_refund_message_does_not_claim_settlement(tmp_path):
    fw, st, d = desk_with(tmp_path)
    d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    (body,) = texts(fw)
    assert "We have issued a refund of $" in body and "settle" in body and "We have refunded" not in body


def test_refund_settled_events_are_recorded_safely_when_they_match_nothing_or_say_something_unknown(tmp_path):
    fw, st, d = desk_with(tmp_path)
    assert d.handle_refund_settled({"refund_id": "R-X", "status": "failed"}) == "unmatched"          # INVENTED payload; the event name is DOCUMENTED
    assert st.diags("refund.failed_unmatched")[0]["refund_id"] == "R-X"
    assert d.handle_refund_settled({"refund_id": "R-X", "status": "weird"}) == "recorded" and st.diags("refund.settled_unrecognised")
    n = len(st.diags("refund.settled_unrecognised"))
    assert d.handle_refund_settled({"refund_id": "R-X", "status": "settled"}) == "recorded" and len(st.diags("refund.settled_unrecognised")) == n
    assert d.handle_refund_settled({}) == "recorded"                                                      # an empty event is recorded, never a crash


# ======== C3: a merged ticket is never decided ======================================================================================
def merged(fw, into="TK-9"):
    orig = fw._transport

    def t(token, name, args):
        r = orig(token, name, args)
        if name == "helpdesk_get_ticket":
            r = {**r, "merged_into": into}               # RECORDED field (blank on an unmerged ticket); the value is synthetic
        return r
    fw._transport = t


@pytest.mark.parametrize("raw,want", [("", None), ("  ", None), (None, None), ("TK-9", "TK-9"), (7, "7"), ({"id": "x"}, "{'id': 'x'}")])
def test_merged_into_is_blank_only_when_it_is_blank(raw, want):
    got = ad.ticket_from_get({"text": "hi there", "merged_into": raw, "ticket": {"id": "T"}}, "T").merged_into
    assert got == want


def test_a_merged_ticket_gets_no_decision_no_reply_and_no_money(tmp_path):
    fw, st, d = desk_with(tmp_path)
    merged(fw)
    res = d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    assert st.get_ticket(scope("run1", "T1"))["state"] == "handed" and "merged into TK-9" in res.summary
    assert texts(fw) == [] and not [c for c in fw.calls if c[1].startswith("payments_") and c[1] != "payments_get_order"] and st.diags("ticket.merged")
    assert any("merged into TK-9" in e[2]["text"] for e in fw.effects_of("helpdesk_note"))


def test_a_ticket_found_merged_after_a_deferred_fetch_is_still_not_decided(tmp_path):
    fw, st, d = desk_with(tmp_path)
    flaky_ticket(fw, 5)
    d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    merged(fw)
    for _ in range(3):
        d.retry_pending()
    assert st.get_ticket(scope("run1", "T1"))["state"] == "handed" and fw.effects_of("payments_refund") == [] and texts(fw) == []


def test_a_reply_on_a_ticket_merged_after_the_credit_offer_pays_nothing(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T3", "Order A-1003. Never worn.", order="A-1003"), D14)
    assert st.get_ticket(scope("run1", "T3"))["state"] == "offered"
    merged(fw)
    d.handle_ticket("r2", ticket("T3", "I'll take the store credit.", order="A-1003"), D14)
    assert fw.effects_of("payments_credit") == [] and st.get_ticket(scope("run1", "T3"))["state"] == "handed" and st.diags("ticket.merged")
    assert any("merged into TK-9" in e[2]["text"] for e in fw.effects_of("helpdesk_note"))


def test_a_declined_replacement_on_a_merged_ticket_does_not_refund(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T4", "Order A-1004. The headlamp arrived cracked.", order="A-1004"), D14)
    assert st.get_ticket(scope("run1", "T4"))["state"] == "offered_replacement"
    merged(fw)
    d.handle_ticket("r2", ticket("T4", "I don't want a replacement, refund instead.", order="A-1004"), D14)
    assert fw.effects_of("payments_refund") == [] and st.get_ticket(scope("run1", "T4"))["state"] == "handed"


# ======== C4: an accepted exchange needs another item; none is established, so a person does it ======================================
def test_an_accepted_exchange_is_handed_to_a_person_with_no_exchange_call_and_no_promise(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T3", "Order A-1003. Never worn.", order="A-1003"), D14)
    assert any("exchange" in t for t in texts(fw))                      # the offer (credit or exchange) is still made
    d.handle_ticket("r2", ticket("T3", "I would like an exchange please.", order="A-1003"), D14)
    assert fw.effects_of("payments_exchange") == [] and st.get_ticket(scope("run1", "T3"))["state"] == "handed"
    assert not any("arranging your exchange" in t for t in texts(fw))


# ======== C6: a refused read is contained ============================================================================================
def test_a_refused_returns_lookup_hands_the_ticket_over_instead_of_looping(tmp_path):
    fw, st, d = desk_with(tmp_path)
    fw.fail["helpdesk_customer_returns"] = ["refuse"] * 10
    d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    n = len([c for c in fw.calls if c[1] == "helpdesk_customer_returns"])
    for _ in range(3):
        d.retry_pending()
    assert st.get_ticket(scope("run1", "T1"))["state"] == "handed" and fw.effects_of("payments_refund") == []
    assert len([c for c in fw.calls if c[1] == "helpdesk_customer_returns"]) == n


# ======== C7: the ticket's customer survives a deferred fetch =======================================================================
def test_a_gift_credit_after_a_deferred_fetch_goes_to_the_ticket_customer_not_the_purchaser(tmp_path):
    fw, st, d = desk_with(tmp_path)
    fw.add_order("G-1", "buyer@x.com", "2025-12-04", [line("L1", "Fleece", 9000)], gift=True, customer_id="cust-buyer")
    flaky_ticket(fw, 5)
    d.handle_ticket("r1", ticket("TG", "A gift, not used, does not fit.", order="G-1", customer="cust-recipient"), D14)
    for _ in range(3):
        d.retry_pending()
    (cr,) = [e[2] for e in fw.effects_of("payments_credit")]
    assert cr["customer"] == "cust-recipient"


# ======== C8: a customer id is never an email ========================================================================================
def test_no_customer_id_means_a_hand_off_not_an_email_in_its_place(tmp_path):
    fw, st, d = desk_with(tmp_path)
    fw.orders["A-1001"]["customer_id"] = None                           # the order carries no customer id; the ticket carries none either
    d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001", email="e1@x.com"), D14)
    assert not [c for c in fw.calls if c[1] == "helpdesk_customer_returns"] and fw.effects_of("payments_refund") == []
    assert st.get_ticket(scope("run1", "T1"))["state"] == "handed"
    assert not any("@" in json.dumps(c[2]) for c in fw.calls if c[1] in ("helpdesk_customer_returns", "payments_credit"))


@pytest.mark.parametrize("resp,ok", [({"count": 3}, 3), ({"count": "4"}, 4), ({"returns": [1, 2]}, 2), ({"count": 2.5}, None), ({"count": -1}, None),
                                     ({"count": True}, None), ({"total": 120.5}, None), ({"count": "n/a"}, None)])
def test_a_return_count_is_a_whole_number_or_an_adapter_error(resp, ok):
    if ok is None:
        with pytest.raises(AdapterError):
            ad.returns_count(resp)
    else:
        assert ad.returns_count(resp) == ok


# ======== C9: release.repo_url is https or null =====================================================================================
@pytest.mark.parametrize("repo,want", [("", None), ("git@github.com:x/y.git", None), ("http://github.com/x/y", None), ("https://github.com/x/y", "https://github.com/x/y")])
def test_the_release_never_sends_an_empty_or_non_https_repo_url(tmp_path, repo, want):
    e = Env(tmp_path)
    e.cfg.repo_url = repo
    e.order("o1", "run1")
    e.wait("o1", "live")
    (call,) = e.calls("mark_build_complete")
    assert call[2]["release"]["repo_url"] == want


# ======== quantity: paid may be a unit price when qty > 1 (not established), so no money moves ======================================
def test_a_line_with_quantity_above_one_is_handed_over_and_a_single_unit_is_not(tmp_path):
    fw, st, d = desk_with(tmp_path)
    fw.add_order("Q-2", "q2@x.com", "2025-12-10", [line("L1", "Tent", 20000, qty=2)])
    fw.add_order("Q-1", "q1@x.com", "2025-12-10", [line("L1", "Tent", 20000, qty=1)])
    d.handle_ticket("r1", ticket("TQ2", "Order Q-2. Unused.", order="Q-2"), D14)
    assert fw.effects_of("payments_refund") == [] and st.get_ticket(scope("run1", "TQ2"))["state"] == "handed"
    d.handle_ticket("r2", ticket("TQ1", "Order Q-1. Unused.", order="Q-1"), D14)
    assert len(fw.effects_of("payments_refund")) == 1


@pytest.mark.parametrize("qty", [0, "2", 2.0, True, None])
def test_an_unreadable_quantity_is_refused_but_a_missing_one_is_accepted(qty):
    base = {"order": {"id": "O", "customer": "c", "email": "e@x.com", "delivered_on": "2025-12-01", "gift": False, "dispute_open": False,
                      "lines": {"L1": {"line_id": "L1", "sku": "S", "name": "Tent", "paid": 100, "list_price": 100, "final_sale": False,
                                       "parts": [], "refunded": 0, "credited": 0, "remaining": 100}}}}
    if qty is not None:
        base["order"]["lines"]["L1"]["qty"] = qty
    o = ad.order_from_response(base)
    if qty is None:
        assert ad.pick_line(o, "tent") is not None
    else:
        with pytest.raises(AdapterError):
            ad.pick_line(o, "tent")


# ======== approvals: nothing is granted without an explicit, readable confirmation ===================================================
@pytest.mark.parametrize("bad", ["", "   ", True, False, {"id": "x"}, [1], None])
def test_an_approval_response_without_a_usable_id_records_no_approval_and_hands_the_ticket_over(E, bad):          # INVENTED shapes
    fw, st, d = E
    inject(fw, "teamchat_request_approval", "ok", {"approval_id": bad})
    d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    assert st.db.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0 and fw.effects_of("payments_refund") == []
    assert st.get_ticket(scope("run1", "T2"))["state"] == "handed"


def test_an_integer_approval_id_is_accepted_as_text(E):
    fw, st, d = E
    inject(fw, "teamchat_request_approval", "ok", {"approval_id": 17})
    d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    assert st.db.execute("SELECT count(*) FROM approvals").fetchone()[0] == 1 and st.get_ticket(scope("run1", "T2"))["state"] == "awaiting_approval"


def test_an_approval_request_that_answered_ok_with_an_inner_failure_records_nothing(E):
    fw, st, d = E
    inject(fw, "teamchat_request_approval", "ok", {"ok": False, "error": "no_such_channel"})
    d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    assert st.db.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0 and st.get_ticket(scope("run1", "T2"))["state"] == "handed"


@pytest.mark.parametrize("status", ["granted", "approve", "yes", "denied", "", "approved?", "pending"])
def test_an_unknown_polled_status_never_grants_and_keeps_waiting(open_approval, status):                  # INVENTED statuses: documented ones are pending/approved/rejected
    fw, st, d = open_approval
    fw.approval_status["AP1"] = status
    for _ in range(3):
        d.retry_pending()
    assert fw.effects_of("payments_refund") == [] and st.get_ticket(scope("run1", "T2"))["state"] == "awaiting_approval"


@pytest.mark.parametrize("data", [{"approval_id": "AP1", "decision": "maybe", "amount": 41200}, {"approval_id": "AP1", "approved": True, "amount": 41200},
                                  {"decision": "approved", "amount": 41200}, {}])
def test_an_approval_decision_that_is_not_explicit_is_unreadable_and_pays_nothing(open_approval, data):
    fw, st, d = open_approval
    assert d.handle_approval(data) == "unreadable" and fw.effects_of("payments_refund") == []


def test_an_approved_decision_whose_amount_is_missing_or_different_pays_nothing(open_approval):
    fw, st, d = open_approval
    d.handle_approval({"approval_id": "AP1", "decision": "approved"})
    assert fw.effects_of("payments_refund") == [] and st.get_ticket(scope("run1", "T2"))["state"] == "handed"


# ======== webhooks and duplicates ===================================================================================================
@pytest.mark.parametrize("raw", ["[1, 2]", '"text"', "5", '{"type": 7, "data": {}}', '{"type": "approval.decided", "data": [1]}'])
def test_a_webhook_we_cannot_read_is_recorded_and_closed_never_retried_forever(tmp_path, raw):
    e = Env(tmp_path)
    e.order("o1", "run1"); e.wait("o1", "live")
    assert e.core.accept_webhook("m1", "run1", raw) == "new" and e.core.accept_webhook("m1", "run1", raw) == "seen"     # duplicate delivery: once
    e.core.process_event("m1")
    assert e.store.diags("webhook.malformed") and not e.store.unprocessed_events()


def test_an_unknown_event_type_is_recorded_and_closed(tmp_path):
    e = Env(tmp_path)
    e.order("o1", "run1"); e.wait("o1", "live")
    e.core.accept_webhook("m2", "run1", json.dumps({"type": "something.new", "data": {"x": 1}}))
    e.core.process_event("m2")
    assert e.store.diags("webhook.unknown_type") and not e.store.unprocessed_events()
