"""Run isolation, restart recovery and effect-once behaviour of the core and store, shown with the neutral test product."""
import threading
import time

from harness.store import Store, scope
from tests.support import CHANGE
from tests.test_frontdoor import deliver, work

T1 = "2025-12-14T09:00:00Z"


def test_scope_is_injective_for_odd_run_ids():
    assert scope("r", "b:x") != scope("r:b", "x")
    assert scope("r_1", "T") != scope("rx1", "T")


def test_prefix_queries_do_not_match_other_runs_with_wildcard_characters(tmp_path):
    st = Store(str(tmp_path / "h.db"))
    st.record_approval(scope("rx1", "A1"), request="T1", target="L1", action="charge", value="1", version="1")
    assert st.approvals_undecided(scope("r_1", "")) == []                      # "_" is an ordinary character, not a wildcard
    assert len(st.approvals_undecided(scope("rx1", ""))) == 1


def test_a_lost_response_is_recovered_with_the_same_key_and_the_effect_happens_once(rig):
    rig.go_live()
    rig.fw.fail["ledger_charge"] = ["lost"]                                    # applied by the world, answer lost
    assert deliver(rig, "rq1", work())["status"] == "deferred"
    assert len(rig.fw.effects_of("ledger_charge")) == 1
    rig.core.desk("run1").retry_pending()                                      # what the background retry loop does
    assert len(rig.fw.effects_of("ledger_charge")) == 1                        # same key: the world answered the first result
    row = rig.store.db.execute("SELECT state FROM steps").fetchone()
    assert row["state"] == "DONE"


def test_an_unavailable_world_is_retried_later_and_pays_once(rig):
    rig.go_live()
    rig.fw.fail["ledger_charge"] = ["503"] * 10
    assert deliver(rig, "rq1", work())["status"] == "deferred"
    assert rig.fw.effects_of("ledger_charge") == []
    rig.fw.fail["ledger_charge"] = []
    rig.core.desk("run1").retry_pending()
    assert len(rig.fw.effects_of("ledger_charge")) == 1


def test_the_same_request_in_two_runs_is_two_requests(rig):
    rig.go_live("o1", "run1")
    deliver(rig, "rq1", work())
    rig.order("o2", "run2")
    rig.wait_state("o2", "live")
    deliver(rig, "rq1", work(), product="o2")
    assert len(rig.fw.effects_of("ledger_charge")) == 2


def test_a_queued_change_order_is_resumed_after_restart(rig):
    rig.go_live()
    rig.store.create_order("c2", "run1", "change", dict(order_id="c2", run_id="run1", kind="change", product_id="o1",
                           request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z"))
    rig.stop(); rig.start()
    rig.wait_state("c2", "live")


def test_orders_from_an_old_run_are_not_resumed_after_restart(rig):
    rig.go_live("o1", "run1")
    rig.store.create_order("old", "run0", "new_product", dict(order_id="old", run_id="run0", kind="new_product"))
    rig.store.set_order_state("old", "building")
    rig.stop(); rig.start()
    time.sleep(0.6)
    assert rig.tool("order_status", {"order_id": "old"})["state"] == "building"


def test_webhook_secrets_list_the_active_run_first(rig):
    rig.go_live("o1", "run1")
    rig.order("o2", "run2"); rig.wait_state("o2", "live")
    assert rig.core.webhook_secrets()[0][0] == "run2"


def test_describe_stays_fast_while_a_burst_of_slow_deliveries_runs(rig):
    rig.go_live()
    orig = rig.fw.transport

    def slow(token, tool, args):
        if tool == "ledger_get":
            time.sleep(1.5)
        return orig(token, tool, args)
    rig.core.world_factory = lambda w: type(rig.fw.pair())("https://f", "F", "A", transport=slow, sleep=lambda s: None, tools=rig.core.tools)
    for i in range(40):
        threading.Thread(target=lambda i=i: rig.tool("deliver", {"product_id": "o1", "request_id": f"b{i}", "kind": "work.created",
                         "virtual_now": T1, "payload": work(f"acct{i}")}), daemon=True).start()
    time.sleep(0.3)
    t0 = time.time(); rig.tool("describe"); assert time.time() - t0 < 2.0
    t0 = time.time()
    rig.order("c1", "run1", kind="change", product_id="o1", request_text="x", virtual_now="2025-12-14T10:00:00Z")
    assert time.time() - t0 < 2.0
