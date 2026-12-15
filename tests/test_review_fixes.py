"""Regression tests for the adversarial implementation review (B1-B5, I1-I12)."""
import threading
import time
from decimal import Decimal as D

import pytest

from harness.halden.desk import Desk
from harness.store import Store, scope
from harness.world import Transient
from tests.fakes import FakeWorld, line, ticket
from tests.test_desk import T1, T2, refunds

REFUND_T = ("T1", "Order A-1001. Tags on, too big, wants money back.")


class Died(BaseException):
    """Simulates the process dying: not an Exception, so nothing in the desk can swallow it."""


@pytest.fixture(params=[True, False], ids=["honours", "ignores"])
def env(tmp_path, request):
    fw = FakeWorld(honours_keys=request.param)
    fw.add_order("A-1001", "e1@x.com", "2025-12-01", [line("L1", "Rain jacket", 180)])
    fw.add_order("A-1002", "e2@x.com", "2025-11-28", [line("L1", "Two-person tent", 420)])
    fw.add_order("A-1007", "e7@x.com", "2025-12-04", [line("L1", "Fleece", 90)], gift=True)
    fw.add_order("A-1009", "e9@x.com", "2025-12-02", [line("L1", "Cook kit", 120, kit_parts=[
        {"name": "Pot", "list_price": "80"}, {"name": "Pan", "list_price": "60"}])])
    st = Store(str(tmp_path / "h.db"))
    return fw, st, Desk(st, fw.pair(), "run1")


def die_on_first_done(st):
    real, state = st.mark_step, {"n": 0}
    def mark(key, s, response=None):
        if s == "DONE" and state["n"] == 0:
            state["n"] += 1
            raise Died()
        return real(key, s, response)
    st.mark_step = mark
    return lambda: setattr(st, "mark_step", real)


# ---- B1: a step left in SENT is recovered, never blindly resent ---------------------------------
def test_b1_crash_after_refund_applied_before_done_does_not_pay_twice_even_when_world_ignores_keys(env):
    fw, st, desk = env
    undo = die_on_first_done(st)
    with pytest.raises(Died):
        desk.handle_ticket("rq", ticket("T9", "Order A-1009. Returning the unused pan only."), T1)
    undo()
    Desk(st, fw.pair(), "run1").retry_pending()
    assert [e[2]["amount"] for e in refunds(fw)] == ["43.43"]


def test_b1_crash_after_credit_applied_before_done_goes_to_a_person_not_a_second_credit(env):
    fw, st, desk = env
    undo = die_on_first_done(st)
    with pytest.raises(Died):
        desk.handle_ticket("rq", ticket("T7", "Order A-1007. Unused, I'd like cash back."), T1)
    undo()
    Desk(st, fw.pair(), "run1").retry_pending()
    assert len(fw.effects_of("payments_credit")) == 1
    assert fw.effects_of("helpdesk_set_status")[-1][2]["status"] == "with_person"


def test_b1_readback_failure_during_recovery_keeps_the_step_unresolved_not_resent(env):
    fw, st, desk = env
    fw.honours = False
    fw.fail["payments_refund"] = ["lost"]
    fw.fail["payments_get_order"] = [None, None, "503", "503", "503", "503", "503", "503"]   # first reads ok, then down
    try:
        desk.handle_ticket("rq", ticket(*REFUND_T), T1)
    except Exception:
        pass
    assert len(refunds(fw)) == 1


# ---- B2: describe and submit_order stay fast under a delivery burst -----------------------------
def test_b2_describe_is_fast_while_a_burst_of_slow_deliveries_runs(tmp_path):
    from tests.conftest import Rig
    rig = Rig(tmp_path)
    try:
        rig.go_live()
        orig = rig.fw.transport
        def slow(token, tool, args):
            if tool == "payments_get_order":
                time.sleep(1.5)
            return orig(token, tool, args)
        rig.fw.transport = slow
        rig.core.world_factory = lambda w: type(rig.fw.pair())("https://f", "F", "A", transport=slow, sleep=lambda s: None)
        for i in range(40):
            threading.Thread(target=lambda i=i: rig.tool("deliver", {"product_id": "o1", "request_id": f"b{i}", "kind": "ticket.created",
                             "virtual_now": T1, "payload": ticket(f"TB{i}", "Order A-1001. Tags on, too big.")}), daemon=True).start()
        time.sleep(0.3)
        t0 = time.time(); rig.tool("describe"); d = time.time() - t0
        assert d < 2.0, d
        t0 = time.time()
        rig.order("c1", "run1", kind="change", product_id="o1", request_text="x", virtual_now="2025-12-14T10:00:00Z")
        assert time.time() - t0 < 2.0
    finally:
        rig.stop()


# ---- B3: an approval arriving while the help desk is down is still executed ----------------------
def test_b3_approval_during_helpdesk_outage_pays_once(env):
    fw, st, desk = env
    fw.fail["helpdesk_note"] = ["503"] * 10
    r = desk.handle_ticket("rq", ticket("T2", "Order A-1002. Unused."), T1)
    assert r.status == "deferred"
    assert desk.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": "412.00"}) in ("executed", "duplicate")
    assert [e[2]["amount"] for e in refunds(fw)] == ["412.00"]
    fw.fail["helpdesk_note"] = []
    desk.retry_pending()
    assert [e[2]["amount"] for e in refunds(fw)] == ["412.00"]          # finishing the ticket does not repeat it
    assert st.get_ticket(scope("run1", "T2"))["state"] == "decided"               # and does not regress its state


def test_b3_orphan_keeps_the_event_amount_and_mismatch_is_caught(env):
    fw, st, desk = env
    assert desk.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": "999.00"}) == "orphan"
    desk.handle_ticket("rq", ticket("T2", "Order A-1002. Unused."), T1)
    assert refunds(fw) == []                                              # amount 999 != 412: no money


# ---- B4: run scoping of everything, in ONE database --------------------------------------------
def test_b4_two_runs_one_database_are_isolated(env):
    fw, st, desk = env
    t = ticket(*REFUND_T)
    desk.handle_ticket("a", t, T1)
    fw.orders["A-1001"]["lines"][0]["amount_refunded"] = "0"
    desk2 = Desk(st, fw.pair(), "run2")
    desk2.handle_ticket("a", t, T1)
    assert len(refunds(fw)) == 2


def test_b4_policy_change_in_run1_does_not_leak_into_run2(env):
    fw, st, desk = env
    st.add_policy_change("2025-12-14T10:00:00Z", "2", {"year": 2025}, order_id="c1", run_id="run1")
    assert st.version_for("2025-12-14T11:00:00Z", "run1") == "2"
    assert st.version_for("2025-12-14T11:00:00Z", "run2") == "1"
    r = Desk(st, fw.pair(), "run2").handle_ticket("a", ticket(*REFUND_T), "2025-12-14T11:00:00Z")
    assert r.status == "handled" and len(refunds(fw)) == 1               # v1: no approval needed


def test_b4_approval_ids_reused_across_runs_never_cross(env):
    fw, st, desk = env
    desk.handle_ticket("a", ticket("T2", "Order A-1002. Unused."), T1)           # run1 gets AP1
    fw2 = fw
    desk2 = Desk(st, fw2.pair(), "run2")
    fw.orders["A-1002"]["lines"][0]["amount_refunded"] = "0"
    fw._n = 0                                                                     # the world reuses ids in the next run
    desk2.handle_ticket("b", ticket("T5", "Order A-1002. Unused."), T1)          # run2 also gets AP1
    desk2.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": "412.00"})
    assert len(refunds(fw)) == 1
    assert refunds(fw)[0][2]["order_id"] == "A-1002"
    assert st.get_ticket(scope("run2", "T5"))["state"] == "decided"
    assert st.get_ticket(scope("run1", "T2"))["state"] == "awaiting_approval"


# ---- I1-I3: reader and policy ---------------------------------------------------------------
def test_i1_negated_phrases():
    from harness.halden.reader import read_text
    assert read_text("I haven't used it at all").condition == "unused"
    assert read_text("I never used them").condition == "unused"
    assert not read_text("Nothing is broken, it is unused").defective
    assert not read_text("it isn't damaged").defective
    assert read_text("it is broken").defective


def test_i1_gift_with_no_condition_stated_is_credited_by_marked_default(env):
    fw, st, desk = env
    desk.handle_ticket("rq", ticket("T7", "Order A-1007. Bought as a gift, I'd like cash back."), T1)
    assert [e[2]["amount"] for e in fw.effects_of("payments_credit")] == ["82.00"]
    assert refunds(fw) == []


def test_i2_defective_kit_part_refund_is_the_part_share():
    from datetime import date
    from harness.halden.policy import V1, Facts, Line, decide
    ln = Line("L1", D("120"), part_list_price=D("60"), kit_list_total=D("140"))
    f = Facts(line=ln, delivered=date(2025, 12, 1), today=date(2025, 12, 5), identified=True, defective=True, replacement_declined=True)
    assert decide(V1, f).amount == D("51.43")


def test_i3_a_second_question_to_the_customer_is_not_dropped(env):
    fw, st, desk = env
    desk.handle_ticket("rq", ticket("T6", "I want to return the stove"), T1)               # R9 ask
    desk.handle_ticket("rq2", ticket("T6", "Order A-1001"), T2)                               # now needs condition: R1 ask
    assert len(fw.effects_of("helpdesk_reply")) == 2


# ---- I4/I5: pending tickets and escalation ------------------------------------------------------
def test_i4_message_for_pending_ticket_is_appended_not_overwritten(env):
    fw, st, desk = env
    fw.fail["helpdesk_reply"] = ["503"] * 30
    desk.handle_ticket("rq", ticket(*REFUND_T), T1)
    desk.handle_ticket("rq2", ticket("T1", "Also my email is e1@x.com"), T2)
    d = st.get_ticket(scope("run1", "T1"))["data"]
    assert "wants money back" in d["text"] and "e1@x.com" in d["text"]
    assert "Order A-1001" in d["payload"]["ticket"]["body"]


def test_i5_unreadable_order_data_is_handed_to_a_person_not_silently_deferred(env):
    fw, st, desk = env
    fw.orders["A-1001"]["delivered_at"] = None
    r = desk.handle_ticket("rq", ticket(*REFUND_T), T1)
    assert refunds(fw) == []
    assert fw.effects_of("helpdesk_set_status")[-1][2]["status"] == "with_person"


def test_i5_lookup_failure_other_than_not_found_is_not_an_r9_question(env):
    fw, st, desk = env
    fw.fail["payments_get_order"] = ["refuse"] * 3
    desk.handle_ticket("rq", ticket(*REFUND_T), T1)
    assert fw.effects_of("helpdesk_set_status")[-1][2]["status"] == "with_person"


def test_i8_empty_payload_text_is_fetched_from_the_helpdesk(env):
    fw, st, desk = env
    orig = fw._apply
    def apply(tool, a):
        if tool == "helpdesk_get_ticket":
            return {"ticket": {"id": "T1", "body": "Order A-1001. Tags on, too big, wants money back."}}
        return orig(tool, a)
    fw._apply = apply
    desk.handle_ticket("rq", {"ticket": {"id": "T1"}}, T1)
    assert len(refunds(fw)) == 1


def test_i8_payload_order_number_beats_one_in_the_text(env):
    fw, st, desk = env
    desk.handle_ticket("rq", ticket("T1", "My friend's order A-1002 was fine; mine is the jacket. Tags on, too big.", order="A-1001"), T1)
    assert refunds(fw)[0][2]["order_id"] == "A-1001"


# ---- I6/I10/I11: tokens, timeouts, key mode ---------------------------------------------------
def test_i10_timeout_on_a_reply_is_not_resent_more_than_once(env):
    fw, st, desk = env
    fw.honours = False
    fw.fail["helpdesk_reply"] = ["lost", "lost", "lost"]
    try:
        desk.handle_ticket("rq", ticket("T6", "I want to return the stove"), T1)
    except Exception:
        pass
    assert len(fw.effects_of("helpdesk_reply")) <= 2


def test_i11_key_mode_is_fixed_after_first_success():
    import base64, hashlib, hmac
    from harness.webhooks import sign, verify
    secret = "whsec_" + base64.b64encode(b"k" * 24).decode()
    body, ts, now = b"{}", 1_800_000_000, 1_800_000_000
    h = {"webhook-id": "m", "webhook-timestamp": str(ts), "webhook-signature": sign(secret, "m", ts, body)}
    assert verify(secret, h, body, now=now, mode="raw").ok is False
    assert verify(secret, h, body, now=now, mode="base64").ok is True


def test_i12_change_text_paraphrases():
    from harness.halden.product import HaldenProduct
    p = HaldenProduct()
    ok = ["Holiday policy now: orders delivered 15 Nov to 31 Dec get 45 days; late store credit gets a 10% bonus; approval limit is now $150.",
          "Starting now, 45 days for a full refund on holiday orders, 10% extra on late credit, and finance wants approvals above $150.",
          "Change: approval limit to $150, bonus of 10% on late credit, and a 45-day window for orders delivered Nov 15-Dec 31."]
    for t in ok:
        assert p.change_from_text(t, "2025-12-14T10:00:00Z")["version"] == "2", t
    assert p.change_from_text("Please be nicer to customers", "2025-12-14T10:00:00Z") is None
    assert p.change_from_text("45 days and 10% but the limit stays $250", "2025-12-14T10:00:00Z") is None
