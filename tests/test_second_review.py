"""Regression tests for the second adversarial review pass."""
import time

import pytest

from harness.halden.desk import Desk
from harness.store import Store, scope
from tests.fakes import FakeWorld, line, ticket
from tests.test_desk import T1, refunds
from tests.test_review_fixes import env  # noqa: F401  (parametrised world fixture)
from tests.test_frontdoor import CHANGE


def test_b1_mismatched_approval_is_never_paid_by_the_background_loop(env):
    fw, st, desk = env
    desk.handle_ticket("rq", ticket("T2", "Order A-1002. Unused."), T1)
    assert desk.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": 500}) == "mismatch"
    desk.retry_pending(); desk.retry_pending()
    assert refunds(fw) == []


def test_b1_orphan_with_wrong_amount_is_never_paid_later(env):
    fw, st, desk = env
    desk.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": 99900})
    desk.handle_ticket("rq", ticket("T2", "Order A-1002. Unused."), T1)
    desk.retry_pending()
    assert refunds(fw) == []


def test_b1_background_loop_stops_touching_finished_approvals(env):
    fw, st, desk = env
    desk.handle_ticket("rq", ticket("T2", "Order A-1002. Unused."), T1)
    desk.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": 41200})
    n = len(fw.calls)
    desk.retry_pending(); desk.retry_pending()
    assert len(fw.calls) == n


def test_soft_reply_that_stays_uncertain_is_not_resent_every_cycle(env):
    fw, st, desk = env
    fw.honours = False
    fw.fail["helpdesk_reply"] = ["lost"] * 50
    desk.handle_ticket("rq", ticket("T6", "I want to return the stove"), T1)
    for _ in range(5):
        desk.retry_pending()
    assert len(fw.effects_of("helpdesk_reply")) <= 3


def test_i1_a_long_helpdesk_outage_does_not_hand_off_a_ticket_whose_refund_is_done(env):
    fw, st, desk = env
    fw.fail["helpdesk_reply"] = ["503"] * 500
    desk.handle_ticket("rq", ticket("T1", "Order A-1001. Tags on, too big, wants money back."), T1)
    for _ in range(12):
        desk.retry_pending()
    assert len(refunds(fw)) == 1
    assert st.get_ticket(scope("run1", "T1"))["state"] == "pending"                 # still retrying, not given up
    fw.fail["helpdesk_reply"] = []
    desk.retry_pending()
    assert fw.effects_of("helpdesk_set_status")[-1][2]["status"] == "solved"


def test_i4_rejected_decision_whose_reply_failed_is_finished_by_the_loop(env):
    fw, st, desk = env
    desk.handle_ticket("rq", ticket("T2", "Order A-1002. Unused."), T1)
    fw.fail["helpdesk_reply"] = ["503"] * 20
    try:
        desk.handle_approval({"approval_id": "AP1", "decision": "rejected", "amount": 41200})
    except Exception:
        pass
    fw.fail["helpdesk_reply"] = []
    desk.retry_pending()
    assert any("could not approve" in e[2]["body"] for e in fw.effects_of("helpdesk_reply"))
    assert refunds(fw) == []


def test_scope_is_injective_for_odd_run_ids():
    assert scope("r", "b:x") != scope("r:b", "x")
    assert scope("r_1", "T") != scope("rx1", "T")


def test_prefix_queries_do_not_match_other_runs_with_wildcard_characters(tmp_path):
    fw = FakeWorld()
    fw.add_order("A-1001", "e1@x.com", "2025-12-01", [line("L1", "Rain jacket", 18000)])
    fw.add_order("A-1002", "e2@x.com", "2025-11-28", [line("L1", "Tent", 42000)])
    st = Store(str(tmp_path / "h.db"))
    d1, d2 = Desk(st, fw.pair(), "r_1"), Desk(st, fw.pair(), "rx1")
    fw.fail["helpdesk_reply"] = ["503"] * 500
    d1.handle_ticket("a", ticket("T1", "Order A-1001. Tags on, too big, wants money back."), T1)
    fw.fail["helpdesk_reply"] = []
    assert d2.retry_pending() == 0                       # another run's pending ticket is none of its business
    assert st.get_ticket(scope("r_1", "T1"))["state"] == "pending"


def test_refund_settled_matches_the_refund_id_exactly(env):
    fw, st, desk = env
    desk.handle_ticket("rq", ticket("T1", "Order A-1001. Tags on, too big, wants money back."), T1)
    desk.handle_refund_settled({"refund_id": "X", "status": "failed"})            # a prefix of the real id
    assert st.db.execute("SELECT state FROM steps WHERE action='refund'").fetchone()["state"] == "DONE"


# ---- core / front door -------------------------------------------------------------------------
def test_b2_unreadable_change_order_is_not_failed_and_not_reported_live(rig):
    rig.go_live()
    r = rig.order("c1", "run1", kind="change", product_id="o1", request_text=CHANGE, virtual_now="")
    assert r["accepted"] is True
    assert rig.tool("order_status", {"order_id": "c1"})["state"] == "building"      # previous version keeps serving
    assert rig.fw.effects_of("report_change_live") == []


def test_b2_queued_change_order_is_resumed_after_restart(rig):
    rig.go_live()
    rig.store.create_order("c2", "run1", "change", dict(order_id="c2", run_id="run1", kind="change", product_id="o1",
                           request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z"))
    rig.stop(); rig.start()
    rig.wait_state("c2", "live")


def test_b3_extra_arguments_are_dropped_not_fatal_and_missing_required_is_fatal(rig):
    orig = rig.fw._apply
    def apply(tool, a):
        if tool == "__list_tools__":
            r = orig(tool, a)
            r["tools"]["teamchat_request_approval"] = {"type": "object", "properties": {"amount": {}, "summary": {}, "idempotency_key": {}},
                                                      "required": ["amount", "summary"]}
            return r
        return orig(tool, a)
    rig.fw._apply = apply
    rig.go_live()
    from tests.test_frontdoor import deliver
    deliver(rig, "r2", ticket("T2", "Order A-1002. Unused."))
    sent = rig.fw.effects_of("teamchat_request_approval")[0][2]
    assert set(sent) == {"amount", "summary"}                                 # unlisted ticket_id/channel were dropped


def test_i3_finance_question_is_asked_once_even_when_reporting_is_retried(rig):
    rig.go_live()
    rig.fw.fail["report_change_live"] = ["refuse"] * 3
    rig.order("c1", "run1", kind="change", product_id="o1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    rig.wait_state("c1", "live")
    qs = [e for e in rig.fw.effects_of("ask_person") if e[2]["persona_id"] == "tomas" and "$150" in e[2]["question"]]
    assert len(qs) == 1


def test_orders_from_an_old_run_are_not_resumed_after_restart(rig):
    rig.go_live("o1", "run1")
    rig.store.create_order("old", "run0", "new_product", dict(order_id="old", run_id="run0", kind="new_product"))
    rig.store.set_order_state("old", "building")
    rig.stop(); rig.start()
    time.sleep(0.6)
    assert rig.tool("order_status", {"order_id": "old"})["state"] == "building"


def test_webhook_for_shared_secret_goes_to_the_active_run(rig):
    rig.go_live("o1", "run1")
    rig.order("o2", "run2"); rig.wait_state("o2", "live")
    secrets = rig.core.webhook_secrets()
    assert secrets[0][0] == "run2"


def test_give_up_is_by_elapsed_time_and_never_for_a_ticket_whose_money_moved(env, monkeypatch):
    import harness.halden.desk as dk
    fw, st, desk = env
    fw.fail["helpdesk_reply"] = ["503"] * 500
    desk.handle_ticket("rq", ticket("T1", "Order A-1001. Tags on, too big, wants money back."), T1)       # refund done, reply failing
    fw.fail["helpdesk_reply"] = ["503"] * 500
    desk.handle_ticket("rq2", ticket("T6", "I want to return the stove"), T1)                              # nothing paid, reply failing
    monkeypatch.setattr(dk, "PENDING_GIVE_UP_S", -1)
    desk.retry_pending()
    assert st.get_ticket(scope("run1", "T1"))["state"] == "pending"      # money moved: keep retrying
    assert st.get_ticket(scope("run1", "T6"))["state"] in ("handed", "pending")
