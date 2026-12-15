"""Restart, retry and ordering behaviour of the order pipeline and the change order (B5, I6, I9, I12)."""
import json
import time

from tests.conftest import WORLD_SECRET
from tests.fakes import ticket
from tests.test_frontdoor import CHANGE, deliver, wait_for

T1 = "2025-12-14T09:00:00Z"


def seed_order(rig, order_id="o1", run_id="run1", state="building"):
    payload = dict(order_id=order_id, run_id=run_id, kind="new_product", client_name="c", request_text="r", virtual_now=T1,
                   product_id=None)
    rig.store.create_order(order_id, run_id, "new_product", payload)
    rig.store.set_order_state(order_id, state, stage="x")
    rig.store.kv_set(f"worlds:{run_id}", [rig.world_block()])
    rig.store.kv_set(f"product:{order_id}", run_id); rig.store.kv_set(f"order_product:{order_id}", order_id)
    rig.store.kv_set("active_run", run_id)


def test_b5_order_interrupted_mid_pipeline_resumes_after_restart(rig):
    seed_order(rig)
    rig.stop(); rig.start()
    rig.wait_state("o1", "live")
    assert len(rig.fw.effects_of("mark_build_complete")) == 1


def test_b5_report_change_live_is_retried_until_it_succeeds(rig):
    rig.go_live()
    rig.fw.fail["report_change_live"] = ["refuse", "refuse"]
    rig.order("c1", "run1", kind="change", product_id="o1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    rig.wait_state("c1", "live")
    assert len(rig.fw.effects_of("report_change_live")) == 1


def test_b5_change_waits_for_the_build_to_complete_before_reporting(rig):
    rig.fw.view_hook = lambda: time.sleep(1.0)
    rig.order()
    rig.order("c1", "run1", kind="change", product_id="o1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    rig.wait_state("c1", "live", timeout=15)
    kinds = [e[0] for e in rig.fw.effects if e[0] in ("mark_build_complete", "report_change_live")]
    assert kinds == ["mark_build_complete", "report_change_live"]


def test_b5_change_order_interrupted_before_reporting_is_finished_after_restart(rig):
    rig.go_live()
    rig.store.create_order("c1", "run1", "change", dict(order_id="c1", run_id="run1", kind="change", product_id="o1",
                           request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z"))
    rig.store.add_policy_change("2025-12-14T10:00:00Z", "2", {"year": 2025}, order_id="c1", run_id="run1")
    rig.store.set_order_state("c1", "deploying", stage="change")
    rig.stop(); rig.start()
    rig.wait_state("c1", "live")
    assert len(rig.fw.effects_of("report_change_live")) == 1


def test_mark_build_complete_is_retried(rig):
    rig.fw.fail["mark_build_complete"] = ["refuse", "refuse"]
    rig.go_live()
    assert len(rig.fw.effects_of("mark_build_complete")) == 1


def test_schema_mismatch_fails_the_order_loudly_before_the_shift(rig):
    orig = rig.fw._apply
    def apply(tool, a):
        if tool == "__list_tools__":
            r = orig(tool, a)
            r["tools"]["helpdesk_reply"]["required"] = ["ticket_id", "message_text"]
            return r
        return orig(tool, a)
    rig.fw._apply = apply
    rig.order()
    st = rig.wait_state("o1", "failed")
    assert "SCHEMA MISMATCH" in st["note"] and "message_text" in st["note"]
    assert rig.fw.effects_of("mark_build_complete") == []


def test_i6_newest_tokens_from_a_change_order_are_used(rig):
    seen = []
    rig.core.world_factory = lambda w: (seen.append(w["app_token"]), rig.fw.pair())[1]
    rig.go_live()
    blk = rig.world_block(); blk["app_token"] = "A-NEW"
    rig.tool("submit_order", dict(order_id="c1", run_id="run1", kind="change", product_id="o1", request_text=CHANGE,
                                  world=blk, virtual_now="2025-12-14T10:00:00Z"))
    rig.core.world("run1")
    assert seen[-1] == "A-NEW"


def test_i9_a_webhook_claim_left_in_progress_by_a_dead_process_is_reclaimed(rig):
    assert rig.store.claim_webhook("w-dead") == ("new", None)
    assert rig.store.claim_webhook("w-dead")[0] == "in_progress"
    assert rig.store.claim_webhook("w-dead", stale_before=time.time() + 1) == ("new", None)


def test_aut5_key_mode_is_recorded_after_first_success_and_then_fixed(rig):
    assert rig.store.kv_get("key_mode:registration") is None
    rig.rpc("tools/list")
    assert rig.store.kv_get("key_mode:registration") == "base64"
    assert rig.rpc("tools/list").status_code == 200


def test_i12_change_asks_finance_the_boundary_question_and_logs_the_answer(rig):
    rig.go_live()
    rig.order("c1", "run1", kind="change", product_id="o1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    rig.wait_state("c1", "live")
    qs = [e for e in rig.fw.effects_of("ask_person") if e[2]["persona_id"] == "tomas" and "$150" in e[2]["question"]]
    assert len(qs) == 1 and rig.store.diags("change.question")


def test_i12_failed_refund_settlement_flags_the_ticket_for_a_person(rig):
    rig.go_live()
    deliver(rig, "rq", ticket("T1", "Order A-1001. Tags on, too big, wants money back."))
    rid = json.loads(rig.store.db.execute("SELECT response FROM steps WHERE action='refund'").fetchone()["response"])["id"]
    ev = json.dumps({"type": "refund.settled", "timestamp": "t", "data": {"refund_id": rid, "order_id": "A-1001", "amount": "172.00", "status": "failed"}}).encode()
    assert rig.post("/webhooks/world", ev, secret=WORLD_SECRET).status_code == 200
    assert wait_for(lambda: rig.store.db.execute("SELECT state FROM steps WHERE action='refund'").fetchone()["state"] == "NEEDS_REVIEW")
    assert wait_for(lambda: rig.fw.effects_of("helpdesk_set_status")[-1][2]["status"] == "with_person")


def test_delivery_evidence_records_clause_ids_and_version_on_every_answer(rig, tmp_path):
    rig.go_live()
    deliver(rig, "rq", ticket("T1", "Order A-1001. Tags on, too big, wants money back."))
    lines = [json.loads(l) for l in (tmp_path / "ev" / "deliveries" / "run1.jsonl").read_text().splitlines()]
    rec = next(r for r in lines if r.get("request_id") == "rq")
    assert "R1" in rec["clauses"] and rec["served_by_version"] == "1.0.0"
