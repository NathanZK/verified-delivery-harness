"""End-to-end Halden lifecycle through the Relay runner (fake relay + fake world, no network).

Order -> release (no interview, no practice check) -> deliveries -> approval webhooks (duplicated) -> change order -> post-change
ticket -> final replay under new request ids -> process restart. Counts every world effect.
"""
import json
import time

from harness.config import Config
from harness.core import Core
from harness.halden.product import HaldenProduct
from harness.relay import RelayRunner
from harness.store import Store
from tests.fakes import FakeWorld, line, ticket
from tests.test_relay import FakeRelay

WORLD = {"mcp_url": "https://world/mcp", "factory_token": "F", "app_token": "A", "webhook_secret": "w",
         "inbound_url": "https://i", "inbound_secret": "x", "expires_at": "2099-01-01T00:00:00Z"}


def wait(pred, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.03)
    return False


class Life:
    def __init__(self, tmp_path, fw=None):
        self.tmp, self.fw = tmp_path, fw or FakeWorld()
        self.cfg = Config(db_path=str(tmp_path / "life.db"), evidence_dir=str(tmp_path / "ev"), repo_url="https://github.com/x/y",
                          deliver_budget_s=5, retry_base_s=0.01, change_deadline_s=6, relay_key="swrelay.v1.K",
                          relay_url="https://simhours.example/api/mcp/relay")
        self.n = 0
        self.boot()

    def boot(self):
        self.store = Store(self.cfg.db_path)
        self.core = Core(self.cfg, self.store, HaldenProduct(), world_factory=lambda w: self.fw.pair(), commit_fn=lambda: "c0ffee1")
        self.relay = FakeRelay(self.store)
        self.runner = RelayRunner(self.core, self.store, self.cfg, client_factory=lambda: self.relay)

    def send(self, item):
        self.runner.process_item(item)
        mid = item["message_id"]
        reply = [r for r in self.relay.replies if r["message_id"] == mid][-1]
        assert "error" not in reply, reply
        return reply["output"]

    def call(self, tool, mid=None, **args):
        self.n += 1
        return self.send({"message_id": mid or f"m{self.n}", "kind": "call", "tool": tool, "arguments": args})

    def deliver(self, rid, payload, vnow):
        return self.call("deliver", request_id=rid, product_id="halden", kind="ticket.created", virtual_now=vnow, payload=payload)

    def webhook(self, mid, data, etype="approval.decided"):
        body = json.dumps({"type": etype, "timestamp": "2025-12-14T09:00:00Z", "data": data})
        return self.send({"message_id": mid, "kind": "webhook", "body": body})

    def effects(self, tool):
        return [e for e in self.fw.effects_of(tool)]


def test_full_halden_lifecycle_over_relay_is_exactly_once(tmp_path):
    fw = FakeWorld()
    fw.add_order("A-1001", "e1@x.com", "2025-12-01", [line("L1", "Rain jacket", 18000)])
    fw.add_order("A-1002", "e2@x.com", "2025-11-28", [line("L1", "Two-person tent", 42000)])
    fw.add_order("A-1003", "e3@x.com", "2025-12-01", [line("L1", "Rain jacket", 18000)])
    L = Life(tmp_path, fw)

    # 1. order -> live, release over relay carries no https-only fields
    ack = L.call("submit_order", order_id="o1", run_id="run1", kind="new_product", product_id="halden", client_name="Halden Trail",
                 request_text="refund desk", world=WORLD, virtual_now="2025-12-14T08:00:00Z")
    assert ack["accepted"] is True
    assert wait(lambda: L.core.order_status("o1")["state"] == "live")
    assert L.call("order_status", order_id="o1")["release"] == "1.0.0"
    (mbc,) = [e for e in fw.effects if e[0] == "mark_build_complete"]
    assert set(mbc[2]["release"]) == {"version", "product_id", "repo_url", "commit_sha", "notes"}
    assert mbc[2]["release"]["product_id"] == "halden"
    assert not fw.effects_of("ask_person"), "Wednesday: answered from the brief, nobody is asked"

    # 2. E1: refund 17200 cents, no approval
    r1 = L.deliver("d1", ticket("T1", "Rain jacket, tags on, too big. I want my money back.", order="A-1001",
                                opened="2025-12-14T08:05:00Z"), "2025-12-14T08:05:00Z")
    assert r1["status"] == "handled" and r1["served_by_version"] == "1.0.0"
    assert [e[2]["amount"] for e in L.effects("payments_refund")] == [17200]

    # 3. E2: approval for 41200 on refund-approvals, deferred
    r2 = L.deliver("d2", ticket("T2", "The two-person tent is unused, still in the box. Please refund.", order="A-1002",
                                opened="2025-12-14T08:10:00Z"), "2025-12-14T08:10:00Z")
    assert r2["status"] == "deferred"
    (appr,) = L.effects("teamchat_request_approval")
    assert appr[2]["channel"] == "refund-approvals" and appr[2]["amount"] == 41200
    aid = json.loads(L.store.db.execute("SELECT extra FROM approvals").fetchone()["extra"])["raw_id"]

    # 4. approval.decided arrives twice (new message id), and the first message is re-offered
    data = {"approval_id": aid, "subject": "T2", "amount": 41200, "decision": "approved", "by": "tomas"}
    L.webhook("w1", data); L.webhook("w2", data); L.webhook("w1", data)
    assert wait(lambda: len(L.effects("payments_refund")) == 2)
    time.sleep(0.3)
    assert [e[2]["amount"] for e in L.effects("payments_refund")] == [17200, 41200]

    # 5. duplicate delivery with the same request id -> first result, nothing new
    assert L.deliver("d1", ticket("T1", "Rain jacket, tags on, too big. I want my money back.", order="A-1001"),
                     "2025-12-14T08:05:00Z") == r1

    # 6. change order arrives with no world block; switched without dropping deliveries
    L.call("submit_order", order_id="c1", run_id="run1", kind="change", product_id="halden", client_name="Halden Trail",
           request_text=("Our holiday returns policy starts now. Orders delivered from November 15 to December 31 get 45 days "
                         "for a full refund; other orders keep 30. Store credit for late returns gets a 10% bonus on the credit "
                         "amount, after the label fee. And finance wants to see more of the refunds: the approval limit drops "
                         "to $150. Everything else stays the same."),
           virtual_now="2025-12-14T12:00:00Z")
    assert wait(lambda: L.core.order_status("c1")["state"] == "live")
    assert L.core.order_status("c1")["release"] == "1.1.0"
    (rcl,) = [e for e in fw.effects if e[0] == "report_change_live"]
    assert rcl[2]["version"] == "1.1.0"

    # 7. E1-like ticket opened after the change needs approval for 17200 (v2 limit $150)
    r3 = L.deliver("d3", ticket("T3", "Rain jacket, tags on, unused. Refund please.", order="A-1003",
                                opened="2025-12-14T12:30:00Z"), "2025-12-14T12:30:00Z")
    assert r3["status"] == "deferred" and r3["served_by_version"] == "1.1.0"
    assert [e[2]["amount"] for e in L.effects("teamchat_request_approval")] == [41200, 17200]

    # 8. final replay of earlier tickets under NEW request ids: nothing new happens
    before = list(fw.effects)
    for rid, p, v in (("z1", {"ticket_id": "T1", "order_id": "A-1001"}, "2025-12-14T18:00:00Z"),
                      ("z2", {"ticket_id": "T2", "order_id": "A-1002"}, "2025-12-14T18:00:00Z"),
                      ("z3", {"ticket_id": "T3", "order_id": "A-1003"}, "2025-12-14T18:00:00Z")):
        out = L.deliver(rid, p, v)
        assert out["status"] in ("handled", "deferred")
    assert fw.effects == before, [e for e in fw.effects if e not in before]

    # 9. crash/restart: a fresh process on the same database re-sends stored replies and repeats nothing
    L.runner.stop()
    L.boot()
    L.runner.recover()
    L.send({"message_id": "w1", "kind": "webhook", "body": json.dumps({"type": "approval.decided", "data": data})})
    L.deliver("z1", {"ticket_id": "T1", "order_id": "A-1001"}, "2025-12-14T18:00:00Z")
    time.sleep(0.3)
    assert fw.effects == before
    assert [e[2]["amount"] for e in L.effects("payments_refund")] == [17200, 41200]


def test_synthetic_check_contract_over_relay_makes_no_world_calls(tmp_path):
    fw = FakeWorld()
    L = Life(tmp_path, fw)
    syn = dict(WORLD, mcp_url="synthetic://check-contract")
    L.call("submit_order", order_id="chk1", run_id="chk", kind="new_product", product_id="p-chk", world=syn,
           virtual_now="2025-12-14T08:00:00Z")
    L.call("submit_order", order_id="chk1", run_id="chk", kind="new_product", product_id="p-chk", world=syn,
           virtual_now="2025-12-14T08:00:00Z")                                     # repeat
    out = L.call("deliver", request_id="r1", product_id="p-chk", kind="ticket.created", virtual_now="2025-12-14T08:00:00Z",
                 payload={"ticket_id": "T1", "order_id": "A-1"})
    L.call("submit_order", order_id="chk2", run_id="chk", kind="change", product_id="p-chk", request_text="change something",
           virtual_now="2025-12-14T09:00:00Z")
    time.sleep(0.3)
    assert out["status"] == "rejected"
    assert L.core.order_status("chk1")["state"] == "queued" and L.core.order_status("chk2")["state"] == "queued"
    assert fw.calls == []
    assert L.store.kv_get("active_run") is None
