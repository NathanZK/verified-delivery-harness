import json
import threading
import time

from tests.conftest import REG_SECRET, WORLD_SECRET
from tests.fakes import ticket

T1 = "2025-12-14T09:00:00Z"
CHANGE = ("Our holiday returns policy starts now. Orders delivered from November 15 to December 31 get 45 days for a full "
          "refund; other orders keep 30. Store credit for late returns gets a 10% bonus on the credit amount, after the "
          "label fee. And finance wants to see more of the refunds: the approval limit drops to $150. Everything else stays the same.")


def deliver(rig, rid, t, vnow=T1, product="o1", **kw):
    return rig.tool("deliver", {"product_id": product, "request_id": rid, "kind": "ticket.created", "virtual_now": vnow,
                                "payload": t}, **kw)


# ---- auth ---------------------------------------------------------------------------------
def test_unsigned_stale_wrong_secret_and_world_secret_are_rejected(rig):
    assert rig.http.post("/mcp", content=b"{}", headers={"content-type": "application/json"}).status_code == 401
    assert rig.rpc("tools/list", ts=int(time.time()) - 400).status_code == 401
    assert rig.rpc("tools/list", secret="whsec_" + "AAAA" * 8).status_code == 401
    assert rig.rpc("tools/list", secret=WORLD_SECRET).status_code == 401       # AUTH-4: secrets are not interchangeable
    assert rig.rpc("tools/list").status_code == 200


def test_mcp_handshake_and_four_tools(rig):
    r = rig.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert r.status_code == 200 and "Mcp-Session-Id" not in r.headers
    names = {t["name"] for t in rig.rpc("tools/list").json()["result"]["tools"]}
    assert names == {"describe", "submit_order", "order_status", "deliver"}
    d = rig.tool("describe")
    assert d["contract_version"] == "1" and d["name"] and d["version"]


def test_webhook_id_replay_returns_first_response_without_new_effects(rig):
    rig.go_live()
    t = ticket("T1", "Order A-1001. Tags on, too big, wants money back.")
    first = deliver(rig, "rq1", t, msg_id="same-wh")
    n = len(rig.fw.effects)
    again = deliver(rig, "rq-other", t, msg_id="same-wh")      # same webhook-id, different request id
    assert again == first and len(rig.fw.effects) == n


# ---- submit_order / order_status ---------------------------------------------------------------
def test_submit_order_acks_fast_even_when_world_is_slow_and_is_idempotent(rig):
    rig.fw.view_hook = lambda: time.sleep(1.5)
    t0 = time.time()
    a = rig.order()
    assert time.time() - t0 < 1.0 and a["accepted"] is True and a["product_id"] == "o1"
    b = rig.order()                                            # same order_id again
    assert b["product_id"] == "o1"
    rig.wait_state("o1", "live")
    assert len(rig.fw.effects_of("mark_build_complete")) == 1


def test_pipeline_runs_real_discovery_and_records_real_release(rig, tmp_path):
    seen = {}
    rig.fw.on_factory = lambda tool, a: seen.update({tool: rig.store.kv_get("serving:run1")})
    rig.go_live()
    asks = rig.fw.effects_of("ask_person")
    assert {a[2]["persona_id"] for a in asks} == {"rosa", "tomas", "ivy", "sam"}
    assert all(len(a[2]["question"]) <= 500 for a in asks)
    mark = rig.fw.effects_of("mark_build_complete")[0][2]
    rel = mark["release"]
    assert rel["commit_sha"] == "abc123def456" and rel["product_id"] == "o1" and rel["version"] == "1.0.0"
    assert rel["webhook_url"] == "https://harness.example/webhooks/world"
    assert seen["mark_build_complete"] is True                  # serving was enabled before the shift could start
    ev = tmp_path / "ev"
    assert "abc123def456" in (ev / "RELEASES.md").read_text()
    assert (ev / "conversations" / "o1.md").exists() and "DEFAULT" in (ev / "mold" / "halden.md").read_text()
    assert rig.tool("order_status", {"order_id": "o1"})["release"] == "1.0.0"


def test_unknown_order_status_is_failed_not_an_error(rig):
    assert rig.tool("order_status", {"order_id": "nope"})["state"] == "failed"


# ---- deliver --------------------------------------------------------------------------------------
def test_deliver_same_request_id_returns_first_result_and_changes_nothing(rig):
    rig.go_live()
    t = ticket("T1", "Order A-1001. Tags on, too big, wants money back.")
    a = deliver(rig, "rq1", t)
    n = len(rig.fw.effects)
    b = deliver(rig, "rq1", t)
    assert a == b and len(rig.fw.effects) == n
    assert a["status"] == "handled" and a["served_by_version"] == "1.0.0" and "R1" in a["summary"]
    assert len(rig.fw.effects_of("payments_refund")) == 1


def test_concurrent_duplicate_request_waits_for_first(rig):
    rig.go_live()
    orig = rig.fw.transport
    def slow(token, tool, args):
        if tool == "payments_refund":
            time.sleep(0.8)
        return orig(token, tool, args)
    rig.fw.transport = slow
    t = ticket("T1", "Order A-1001. Tags on, too big, wants money back.")
    out = []
    ths = [threading.Thread(target=lambda: out.append(deliver(rig, "rqC", t))) for _ in range(2)]
    [x.start() for x in ths]; [x.join() for x in ths]
    assert out[0] == out[1] and len(rig.fw.effects_of("payments_refund")) == 1


def test_deliver_before_any_product_is_rejected_with_reason(rig):
    r = deliver(rig, "rq0", ticket("T1", "x"), product="nobody")
    assert r["status"] == "rejected" and r["summary"]


def test_product_id_mismatch_with_one_live_run_is_served_with_diagnostic(rig):
    rig.go_live()
    r = deliver(rig, "rqM", ticket("T1", "Order A-1001. Tags on, too big, wants money back."), product="something-else")
    assert r["status"] == "handled"
    assert rig.store.diags("deliver.product_id_mismatch")


def test_unknown_kind_and_schedule_kinds_are_harmless(rig):
    rig.go_live()
    r = rig.tool("deliver", {"product_id": "o1", "request_id": "s1", "kind": "schedule.daily_summary", "virtual_now": T1, "payload": {}})
    assert r["status"] == "handled"


# ---- world webhooks -------------------------------------------------------------------------------
def approval_event(aid, decision="approved", amount=41200):
    return json.dumps({"type": "approval.decided", "timestamp": "t", "data": {"approval_id": aid, "decision": decision,
                                                                           "amount": amount, "by": "tomas"}}).encode()


def wait_for(cond, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_approval_webhook_pays_once_and_duplicates_are_harmless(rig):
    rig.go_live()
    r = deliver(rig, "rq2", ticket("T2", "Order A-1002. Unused."))
    assert r["status"] == "deferred"
    body = approval_event("AP1")
    assert rig.post("/webhooks/world", body, secret=WORLD_SECRET, msg_id="wh1").status_code == 200
    assert rig.post("/webhooks/world", body, secret=WORLD_SECRET, msg_id="wh1").status_code == 200      # retry, same id
    assert rig.post("/webhooks/world", body, secret=WORLD_SECRET, msg_id="wh2").status_code == 200      # new id, same event
    assert wait_for(lambda: len(rig.fw.effects_of("payments_refund")) == 1)
    time.sleep(0.4)
    assert len(rig.fw.effects_of("payments_refund")) == 1


def test_webhook_route_rejects_registration_secret_and_bad_signatures(rig):
    rig.go_live()
    assert rig.post("/webhooks/world", b"{}", secret=REG_SECRET).status_code == 401
    assert rig.post("/webhooks/world", b"{}", secret="whsec_" + "AAAA" * 8).status_code == 401
    assert rig.post("/webhooks/world", b"{}", secret=WORLD_SECRET, ts=int(time.time()) - 400).status_code == 401


def test_event_accepted_but_unprocessed_is_replayed_after_restart(rig):
    rig.go_live()
    deliver(rig, "rq2", ticket("T2", "Order A-1002. Unused."))
    # simulate a crash after the 2xx but before processing: store the event, never process it
    rig.core.accept_webhook  # (exists)
    rig.store.accept_webhook_event("whX", json.dumps({"run": "run1", "raw": approval_event("AP1").decode()}))
    rig.stop(); rig.start()
    assert wait_for(lambda: len(rig.fw.effects_of("payments_refund")) == 1)


def test_refund_settled_and_unknown_events_do_not_break_anything(rig):
    rig.go_live()
    ev = json.dumps({"type": "refund.settled", "timestamp": "t", "data": {"refund_id": "R1", "order_id": "A-1001", "amount": 17200, "status": "settled"}}).encode()
    assert rig.post("/webhooks/world", ev, secret=WORLD_SECRET).status_code == 200
    odd = json.dumps({"type": "something.new", "data": {}}).encode()
    assert rig.post("/webhooks/world", odd, secret=WORLD_SECRET).status_code == 200
    assert wait_for(lambda: rig.store.diags("refund.settled"))


# ---- change order -----------------------------------------------------------------------------------
def test_change_order_acks_fast_activates_v2_by_time_and_reports_live(rig):
    rig.go_live()
    before = deliver(rig, "pre", ticket("T1", "Order A-1001. Tags on, too big, wants money back."), vnow="2025-12-14T09:00:00Z")
    assert before["served_by_version"] == "1.0.0" and before["status"] == "handled"
    t0 = time.time()
    rig.order("c1", "run1", kind="change", product_id="o1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    assert time.time() - t0 < 1.0
    rig.wait_state("c1", "live")
    rep = rig.fw.effects_of("report_change_live")
    assert len(rep) == 1 and rep[0][2]["order_id"] == "c1" and rep[0][2]["version"] == "1.1.0"
    rig.fw.add_order("A-2000", "z@x.com", "2025-12-01", [{"line_id": "L1", "name": "Jacket", "price_paid": 18000, "final_sale": False, "amount_refunded": 0}])
    after = deliver(rig, "post", ticket("T9", "Order A-2000. Unused."), vnow="2025-12-14T10:05:00Z")
    assert after["status"] == "deferred" and after["served_by_version"] == "1.1.0"      # v2: $172 now needs approval


def test_unrecognised_change_text_keeps_v1_and_does_not_report_live(rig):
    rig.go_live()
    rig.order("c1", "run1", kind="change", product_id="o1", request_text="please be nicer", virtual_now="2025-12-14T10:00:00Z")
    assert rig.tool("order_status", {"order_id": "c1"})["state"] == "building"      # not failed: inspected later (Task D)
    assert rig.fw.effects_of("report_change_live") == []
    assert rig.store.version_for("2025-12-14T11:00:00Z") == "1"


def test_second_run_starts_fresh_and_is_never_refused(rig):
    rig.go_live("o1", "run1")
    deliver(rig, "rq1", ticket("T1", "Order A-1001. Tags on, too big, wants money back."))
    rig.fw.orders["A-1001"]["lines"][0]["amount_refunded"] = 0
    rig.order("o2", "run2")
    rig.wait_state("o2", "live")
    deliver(rig, "rq1", ticket("T1", "Order A-1001. Tags on, too big, wants money back."), product="o2")
    assert len(rig.fw.effects_of("payments_refund")) == 2


def test_no_secrets_in_diagnostics_or_status(rig):
    rig.go_live()
    blob = json.dumps(rig.store.db.execute("SELECT group_concat(payload) p FROM diagnostics").fetchone()["p"])
    assert WORLD_SECRET not in blob and REG_SECRET not in blob and "factory_token" not in blob
