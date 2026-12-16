import json
import time

import pytest

from harness.config import Config
from harness.core import Core
from harness.halden.product import HaldenProduct
from harness.relay import RelayError, RelayRunner, parse_item, redact, sanitize_output
from harness.store import Store
from tests.fakes import FakeWorld, line

KEY = "swrelay.v1.SECRETKEY123"


class FakeRelay:
    def __init__(self, store=None):
        self.queue, self.acks, self.replies = [], [], []
        self.fail_replies = 0
        self.store = store

    def call(self, tool, args):
        if tool == "endpoint_inbox_next":
            return self.queue.pop(0) if self.queue else {"item": None}
        if tool == "endpoint_inbox_ack":
            if self.store:                          # ack only after the raw item is durable
                r = self.store.db.execute("SELECT 1 FROM relay_messages WHERE message_id=?", (args["message_id"],)).fetchone()
                assert r is not None
            self.acks.append(args["message_id"])
            return {"ok": True}
        if tool == "endpoint_reply":
            if self.fail_replies:
                self.fail_replies -= 1
                raise RelayError("reply down")
            self.replies.append(args)
            return {"ok": True}
        raise AssertionError(tool)


class Rig:
    def __init__(self, tmp_path):
        self.fw = FakeWorld()
        self.fw.add_order("A-1001", "e1@x.com", "2025-12-01", [line("L1", "Rain jacket", 180)])
        self.cfg = Config(db_path=str(tmp_path / "r.db"), evidence_dir=str(tmp_path / "ev"), deliver_budget_s=5,
                          retry_base_s=0.01, relay_key=KEY, relay_url="https://x/relay")
        self.store = Store(self.cfg.db_path)
        self.core = Core(self.cfg, self.store, HaldenProduct(), world_factory=lambda w: self.fw.pair(), commit_fn=lambda: "abc1234")
        self.relay = FakeRelay(self.store)
        self.runner = RelayRunner(self.core, self.store, self.cfg, client_factory=lambda: self.relay)

    def world(self):
        return {"mcp_url": "https://world/mcp", "factory_token": "F", "app_token": "A", "webhook_secret": "w",
                "inbound_url": "https://i", "inbound_secret": "x", "expires_at": "2099-01-01T00:00:00Z"}

    def call(self, mid, tool, **args):
        return {"message_id": mid, "kind": "call", "tool": tool, "arguments": args}

    def row(self, mid):
        return self.store.db.execute("SELECT * FROM relay_messages WHERE message_id=?", (mid,)).fetchone()


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_describe_call_and_health(rig):
    rig.runner.process_item(rig.call("m1", "describe"))
    rig.runner.process_item({"message_id": "m2", "kind": "health"})
    assert rig.relay.acks == ["m1", "m2"]
    assert [r["message_id"] for r in rig.relay.replies] == ["m1", "m2"]
    assert rig.relay.replies[0]["output"]["contract_version"] == "1"
    assert rig.relay.replies[1]["output"]["name"] == rig.cfg.name
    assert rig.row("m1")["state"] == "replied"


def test_output_sent_as_string_when_schema_says_so(rig):
    rig.runner.record_tools({"endpoint_reply": {"properties": {"message_id": {}, "output": {"type": "string"}, "error": {}}},
                             "endpoint_inbox_next": {"properties": {"wait_s": {}}}, "endpoint_inbox_ack": {"properties": {"message_id": {}}}})
    assert rig.store.diags("relay.tools") and not rig.store.diags("relay.schema_mismatch")
    rig.runner.process_item(rig.call("m1", "describe"))
    assert json.loads(rig.relay.replies[0]["output"])["contract_version"] == "1"


def test_schema_mismatch_is_diagnosed(rig):
    rig.runner.record_tools({"endpoint_reply": {"properties": {"message_id": {}}}})
    assert rig.store.diags("relay.schema_mismatch")


def test_submit_order_reoffer_resends_stored_output_and_creates_once(rig):
    item = rig.call("m1", "submit_order", order_id="o1", run_id="r1", kind="new_product", client_name="Halden",
                    request_text="desk", world=rig.world(), virtual_now="2025-12-14T08:00:00Z")
    rig.runner.process_item(item)
    first = rig.relay.replies[0]["output"]
    assert first["accepted"] is True
    rig.runner.process_item(item)
    assert len(rig.relay.replies) == 2 and rig.relay.replies[1]["output"] == first
    assert rig.store.db.execute("SELECT count(*) FROM orders WHERE order_id='o1'").fetchone()[0] == 1
    assert rig.relay.acks == ["m1", "m1"]


def test_deliver_duplicate_message_handled_once(rig):
    calls = []
    rig.core.deliver = lambda a: calls.append(a) or {"request_id": a["request_id"], "status": "handled"}
    item = rig.call("d1", "deliver", request_id="q1", product_id="p", kind="ticket.created", payload={"ticket_id": "T"})
    rig.runner.process_item(item)
    rig.runner.process_item(item)
    assert len(calls) == 1 and calls[0]["payload"] == {"ticket_id": "T"}
    assert len(rig.relay.replies) == 2


def test_missing_argument_and_unknown_tool_reply_errors(rig):
    rig.runner.process_item(rig.call("m1", "deliver"))
    rig.runner.process_item(rig.call("m2", "nuke"))
    assert rig.relay.replies[0] == {"message_id": "m1", "error": {"code": "missing_argument", "message": "missing argument request_id"}}
    assert rig.relay.replies[1]["error"] == {"code": "unknown_tool", "message": "unknown tool"}
    assert rig.store.diags("relay.unknown_tool")


def test_webhook_routed_once(rig):
    rig.store.kv_set("active_run", "r1")
    got = []
    rig.core.accept_webhook = lambda mid, run, body: got.append((mid, run, body)) or "new"
    body = json.dumps({"type": "approval.decided", "timestamp": "t", "data": {"approval_id": "A1"}})
    item = {"message_id": "w1", "kind": "webhook", "body": body, "headers": {"Webhook-Id": "wh_9"}}
    rig.runner.process_item(item)
    rig.runner.process_item(item)
    assert got == [("wh_9", "r1", body)]
    assert rig.relay.replies[0]["output"] == {"ok": True}


def test_webhook_duplicate_message_creates_one_event_in_core(rig):
    rig.store.kv_set("active_run", "r1")
    body = {"type": "unknown.thing", "data": {}}
    rig.runner.process_item({"message_id": "w1", "kind": "webhook", "payload": body})   # dict body is json-encoded
    rig.runner.process_item({"message_id": "w2", "kind": "webhook", "payload": body, "headers": {"webhook-id": "w1"}})
    assert rig.store.db.execute("SELECT count(*) FROM webhook_events").fetchone()[0] == 1


def test_webhook_no_run_and_bad_body(rig):
    rig.runner.process_item({"message_id": "w1", "kind": "webhook", "body": json.dumps({"type": "x"})})
    rig.store.kv_set("active_run", "r1")
    rig.runner.process_item({"message_id": "w2", "kind": "webhook", "body": "not json"})
    rig.runner.process_item({"message_id": "w3", "kind": "webhook", "body": json.dumps({"nope": 1})})
    assert [r["error"] for r in rig.relay.replies][0] == {"code": "no_active_run", "message": "no active run"}
    assert all("error" in r for r in rig.relay.replies)
    assert rig.store.diags("relay.webhook_no_run") and len(rig.store.diags("relay.webhook_bad_body")) == 2


def test_crash_recovery_handles_received_row_once(rig):
    raw = rig.call("m1", "describe")
    rig.store.db.execute("INSERT INTO relay_messages(message_id,kind,raw,state,at,updated) VALUES('m1','call',?,'received',0,0)", (json.dumps(raw),))
    r2 = RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: rig.relay)
    r2.recover()
    r2.pool.shutdown(wait=True)
    assert len(rig.relay.replies) == 1 and rig.relay.replies[0]["message_id"] == "m1"
    assert rig.row("m1")["state"] == "replied"
    r3 = RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: rig.relay)
    r3.recover()
    r3.pool.shutdown(wait=True)
    assert len(rig.relay.replies) == 1


def test_failed_reply_is_retried_then_marked_replied(rig):
    rig.relay.fail_replies = 1
    rig.runner.process_item(rig.call("m1", "describe"))
    assert rig.row("m1")["state"] == "done" and rig.row("m1")["attempts"] == 1 and not rig.relay.replies
    rig.runner.retry_pending(force=True)
    assert rig.row("m1")["state"] == "replied" and len(rig.relay.replies) == 1


def test_reply_gives_up_after_max_attempts(rig):
    rig.relay.fail_replies = 99
    rig.runner.process_item(rig.call("m1", "describe"))
    for _ in range(12):
        rig.runner.retry_pending(force=True)
    assert rig.row("m1")["attempts"] == 10 and rig.store.diags("relay.reply_gave_up")


def test_malformed_items_never_crash(rig):
    rig.runner.process_item({"kind": "call", "tool": "describe", "token": "T0PSECRET"})
    rig.runner.process_item("garbage")
    rig.runner.process_item({"message_id": "u1", "kind": "mystery"})
    assert rig.store.diags("relay.malformed") and "T0PSECRET" not in json.dumps(rig.store.diags("relay.malformed"))
    assert rig.relay.replies == [{"message_id": "u1", "error": {"code": "unknown_kind", "message": "unknown kind: mystery"}}]
    assert rig.store.diags("relay.shape")


def test_nul_stripped_and_oversize_rejected(rig):
    assert "\x00" not in sanitize_output({"a": ["x\x00y"]})
    rig.core.deliver = lambda a: {"summary": "s" * 70000, "status": "handled"}
    rig.runner.process_item(rig.call("d1", "deliver", request_id="q"))
    assert len(rig.relay.replies[0]["output"]["summary"]) == 2000
    rig.core.deliver = lambda a: {"blob": "x" * 70000}
    rig.runner.process_item(rig.call("d2", "deliver", request_id="q2"))
    assert rig.relay.replies[1] == {"message_id": "d2", "error": {"code": "output_too_large", "message": "output too large"}}
    assert rig.store.diags("relay.output_too_large")


def test_probe_has_no_side_effects(rig):
    rig.core.submit_order = lambda a: pytest.fail("probe must not submit")
    rig.runner.process_item({"message_id": "p1", "kind": "probe"})
    rig.runner.process_item({"message_id": "p2", "kind": "probe", "tool": "submit_order", "arguments": {"order_id": "o"}})
    assert rig.relay.replies[0]["output"]["contract_version"] == "1"
    assert rig.relay.replies[1]["error"] == {"code": "probe_unsupported", "message": "probe not supported"} and rig.store.diags("relay.probe_unhandled")


def test_parse_item_variants_and_redaction():
    it = parse_item({"item": {"id": "x", "type": "call", "params": {"name": "deliver", "arguments": {"request_id": "r"}}}})
    assert (it.message_id, it.kind, it.tool, it.arguments) == ("x", "call", "deliver", {"request_id": "r"})
    assert redact({"world": {"factory_token": "F", "k": 1}, "idempotency_key": "i"}) == {"world": {"factory_token": "[redacted]", "k": 1}, "idempotency_key": "i"}


def test_poll_loop_end_to_end_and_stop(rig):
    rig.cfg.relay_wait_s = 0
    rig.relay.queue.append({"item": rig.call("m1", "describe")})
    rig.runner.start()
    end = time.time() + 3
    while time.time() < end and not rig.relay.replies:
        time.sleep(0.02)
    rig.runner.stop()
    assert rig.relay.replies and rig.relay.replies[0]["message_id"] == "m1"


def test_config_clamps(monkeypatch):
    monkeypatch.setenv("RELAY_POLLERS", "99"); monkeypatch.setenv("RELAY_WAIT_S", "-4")
    c = Config.from_env()
    assert (c.relay_pollers, c.relay_wait_s, c.transport) == (4, 0, "relay")
