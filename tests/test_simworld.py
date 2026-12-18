"""The Sim Hours stand-in (demo/simworld) behaves the way the relay and world contracts say, so a run against it means something.
The world runs in-process on a free port (plain http: TLS is covered by the last test); calls go through the real MCP client."""
import asyncio
import json
import shutil
import socket
import subprocess
import threading
import time
import os

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from demo.simworld.server import RELAY_PATH, WORLD_PATH, SimWorld, build_app

REOFFER_S = 0.4


class Rig:
    def __init__(self, tmp_path, scheme="http", drop_ack=None, **tls):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.sim = SimWorld(str(tmp_path / "state"), self.port, REOFFER_S, scheme, drop_ack)
        self.server = uvicorn.Server(uvicorn.Config(build_app(self.sim), host="127.0.0.1", port=self.port, log_level="warning", **tls))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                return
            time.sleep(0.02)
        raise RuntimeError("world did not start")

    def stop(self):
        self.server.should_exit = True
        self.thread.join(5)

    def call(self, path, token, tool, args=None, timeout=None):
        """-> the MCP CallToolResult (isError and structuredContent as the harness reads them)."""
        async def go():
            async with streamablehttp_client(self.sim.base + path, headers={"Authorization": f"Bearer {token}"}) as (r, w, _):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    return await s.call_tool(tool, args or {})
        return asyncio.run(asyncio.wait_for(go(), timeout))

    def relay(self, who, tool, args=None):
        return self.call(RELAY_PATH, self.sim.keys[who + "_key"], tool, args)

    def world(self, who, tool, args=None, timeout=None):
        return self.call(WORLD_PATH, self.sim.keys[who + "_token"], tool, args, timeout)


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.stop()


def data(res):
    assert not res.isError, res.content
    return res.structuredContent


def test_endpoint_key_cannot_call_client_tools_and_client_key_cannot_poll(rig):
    assert rig.relay("relay", "client_state").isError
    assert rig.relay("relay", "client_call", {"tool": "describe"}).isError
    assert rig.relay("client", "endpoint_inbox_next", {"wait_s": 0}).isError
    assert rig.relay("client", "endpoint_reply", {"message_id": "x", "output": {}}).isError
    assert data(rig.relay("client", "client_state"))["phase"] == "order"      # and each key still does its own job
    assert data(rig.relay("relay", "endpoint_inbox_next", {"wait_s": 0})) == {"item": None}
    with pytest.raises(BaseException):                                           # an unknown bearer is refused before any tool (HTTP 401)
        rig.call(RELAY_PATH, "nope", "client_state")
    with pytest.raises(BaseException):                                           # a world token is not a relay key, nor the reverse
        rig.call(RELAY_PATH, rig.sim.keys["factory_token"], "client_state")
    with pytest.raises(BaseException):
        rig.call(WORLD_PATH, rig.sim.keys["relay_key"], "view")


def test_unacked_item_is_offered_again_with_the_same_id_and_acked_item_is_not(rig):
    mid = data(rig.relay("client", "client_webhook", {"type": "approval.decided", "data": {"approval_id": "a1"}}))["message_id"]
    first = data(rig.relay("relay", "endpoint_inbox_next", {"wait_s": 0}))["item"]
    assert first["message_id"] == mid and first["kind"] == "webhook" and first["delivery"] == 1
    assert json.loads(first["body"])["type"] == "approval.decided" and first["headers"]["webhook-id"]
    assert data(rig.relay("relay", "endpoint_inbox_next", {"wait_s": 0}))["item"] is None        # offered, not yet due again
    time.sleep(REOFFER_S + 0.1)
    again = data(rig.relay("relay", "endpoint_inbox_next", {"wait_s": 0}))["item"]
    assert again["message_id"] == mid and again["delivery"] == 2
    assert data(rig.relay("relay", "endpoint_inbox_ack", {"message_id": mid}))["acked"] is True
    time.sleep(REOFFER_S + 0.1)
    assert data(rig.relay("relay", "endpoint_inbox_next", {"wait_s": 0}))["item"] is None        # acked: never again


def test_client_call_blocks_until_the_endpoint_replies_and_a_second_reply_is_ignored(rig):
    out = {}
    t = threading.Thread(target=lambda: out.update(data(rig.relay("client", "client_call", {"tool": "describe", "arguments": {}, "timeout_s": 10}))))
    t.start()
    item = data(rig.relay("relay", "endpoint_inbox_next", {"wait_s": 5}))["item"]          # long poll: wakes when the call is enqueued
    assert item["kind"] == "call" and item["tool"] == "describe" and item["arguments"] == {}
    rig.relay("relay", "endpoint_inbox_ack", {"message_id": item["message_id"]})
    assert data(rig.relay("relay", "endpoint_reply", {"message_id": item["message_id"], "output": {"name": "h"}}))["ok"]
    t.join(5)
    assert out["output"] == {"name": "h"} and out["message_id"] == item["message_id"]
    assert data(rig.relay("relay", "endpoint_reply", {"message_id": item["message_id"], "output": {"name": "other"}}))["duplicate"] is True
    assert rig.relay("relay", "endpoint_reply", {"message_id": item["message_id"]}).isError                 # neither output nor error
    assert rig.relay("relay", "endpoint_reply", {"message_id": item["message_id"], "output": "x" * 70000}).isError


def test_at_most_four_polls_may_wait(rig):
    waits = [threading.Thread(target=rig.relay, args=("relay", "endpoint_inbox_next", {"wait_s": 1})) for _ in range(4)]
    [w.start() for w in waits]
    time.sleep(0.3)
    assert rig.relay("relay", "endpoint_inbox_next", {"wait_s": 0}).isError
    [w.join(8) for w in waits]


def test_accounts_credit_is_idempotent_and_the_503_is_scripted(rig):
    credit = lambda who, key, acct="acct-503", amt=700: rig.world(who, "accounts_credit", {"account": acct, "amount_cents": amt, **({"idempotency_key": key} if key else {})})
    assert data(rig.world("app", "accounts_credit", {"account": "acct-1", "amount_cents": 1, "idempotency_key": "k0"}))["error"]["code"] == "not_live"
    data(rig.world("factory", "mark_build_complete", {"order_id": "o1", "release": {"version": "1.0.0"}}))
    assert data(credit("app", None))["error"]["code"] == "idempotency_key_required"
    first = data(credit("app", "k1"))["data"]
    assert first["status"] == "unavailable" and first["response"] == {"error": "service_unavailable", "status": 503}
    assert rig.sim.live.snapshot()["balances"]["acct-503"] == 10000                            # the 503 moved nothing
    ok = data(credit("app", "k1"))["data"]                                                     # same key retried: succeeds
    assert ok["status"] == "ok" and ok["replayed"] is False and ok["response"]["balance_cents"] == 10700
    again = data(credit("app", "k1", amt=999))["data"]                                         # repeat: first result, nothing moved
    assert again["replayed"] is True and again["response"] == ok["response"]
    assert data(credit("app", "k2"))["data"]["response"]["balance_cents"] == 11400            # a new key is a new credit; 503 only the first time
    assert rig.sim.live.snapshot()["balances"]["acct-503"] == 11400 and len(rig.sim.live.snapshot()["credits"]) == 2
    assert data(rig.world("app", "accounts_credit", {"account": "acct-frozen", "amount_cents": 5, "idempotency_key": "k3"}))["error"]["code"] == "account_frozen"
    assert data(rig.world("app", "accounts_get", {"account": "nope"}))["data"]["response"]["exists"] is False
    # token -> copy: the factory token works on the practice copy only
    assert data(credit("factory", "p1"))["data"]["status"] == "unavailable"
    assert rig.sim.practice.snapshot()["credits"] == [] and len(rig.sim.live.snapshot()["credits"]) == 2


def test_mark_build_complete_is_idempotent_and_report_change_live_needs_the_build(rig):
    early = data(rig.world("factory", "report_change_live", {"order_id": "c1", "version": "2.0.0"}))
    assert early["ok"] is False and early["error"]["code"] == "build_not_complete"
    a = data(rig.world("factory", "mark_build_complete", {"order_id": "o1", "release": {"version": "1.0.0", "product_id": "p9"}}))["data"]
    b = data(rig.world("factory", "mark_build_complete", {"order_id": "o1", "release": {"version": "7.7.7"}}))["data"]
    assert (a["repeat"], b["repeat"]) == (False, True) and {k: b[k] for k in ("order_id", "product_id", "version", "seq")} == {k: a[k] for k in ("order_id", "product_id", "version", "seq")}
    assert a["product_id"] == "p9" and a["version"] == "1.0.0"
    live = data(rig.world("factory", "report_change_live", {"order_id": "c1", "version": "2.0.0"}))
    assert live["ok"] and live["data"]["version"] == "2.0.0"
    assert data(rig.world("app", "view"))["error"]["code"] == "wrong_token"                    # factory-only tool with the app token


def test_view_and_ask_person_are_labelled_synthetic_and_bounded(rig):
    v = data(rig.world("factory", "view"))["data"]
    assert v["synthetic"] and {p["id"] for p in v["personas"]} == {"ops", "it"} and all(p["synthetic"] for p in v["personas"])
    r = data(rig.world("factory", "ask_person", {"persona_id": "ops", "question": "What is the credit limit?"}))["data"]
    assert r["reply"].startswith("[SYNTHETIC TEST DATA") and r["synthetic"] and "5000" in r["reply"]
    assert data(rig.world("factory", "ask_person", {"persona_id": "bob", "question": "hi"}))["error"]["code"] == "unknown_persona"
    assert data(rig.world("factory", "ask_person", {"persona_id": "it", "question": "x" * 501}))["error"]["code"] == "bad_question"
    rig.sim.asks.extend([{}] * 58)
    assert data(rig.world("factory", "ask_person", {"persona_id": "it", "question": "retry on 503?"}))["ok"]
    assert data(rig.world("factory", "ask_person", {"persona_id": "it", "question": "one more"}))["error"]["code"] == "question_limit"


def test_every_call_is_recorded_and_tokens_are_redacted(rig):
    rig.relay("client", "client_state")
    rig.world("factory", "view")
    rows = [json.loads(l) for l in open(os.path.join(rig.sim.dir, "calls.jsonl"))]
    assert {(r["side"], r["tool"], r["token_kind"]) for r in rows} >= {("world", "view", "factory")}
    sim = rig.sim
    sim.record("relay", "client_call", "client", {"arguments": {"world": {"factory_token": "SECRET-A", "idempotency_key": "kept"}}}, {})
    assert "SECRET-A" not in open(os.path.join(sim.dir, "calls.jsonl")).read() and "kept" in open(os.path.join(sim.dir, "calls.jsonl")).read()


@pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl")
def test_tls_with_the_local_ca_verifies_through_ssl_cert_file(tmp_path, monkeypatch):
    certs = tmp_path / "certs"
    subprocess.run(["bash", os.path.join(os.path.dirname(__file__), "..", "demo", "simworld", "certs.sh"), str(certs)], check=True, capture_output=True)
    rig = Rig(tmp_path, "https", ssl_certfile=str(certs / "server.pem"), ssl_keyfile=str(certs / "server.key"))
    try:
        monkeypatch.delenv("SSL_CERT_FILE", raising=False)
        with pytest.raises(httpx.ConnectError):                                      # without the CA the cert is rightly refused
            httpx.get(rig.sim.base + "/healthz")
        monkeypatch.setenv("SSL_CERT_FILE", str(certs / "ca.pem"))                   # httpx (hence the mcp client) trusts it through the environment
        assert httpx.get(rig.sim.base + "/healthz").json() == {"ok": True}
        assert data(rig.relay("client", "client_state"))["phase"] == "order"
    finally:
        rig.stop()


def test_a_dropped_ack_means_the_item_is_offered_again_while_the_first_offer_is_unacked(tmp_path):
    rig = Rig(tmp_path, drop_ack="deliver:acct-503")
    try:
        t = threading.Thread(target=lambda: rig.relay("client", "client_call", {"tool": "deliver", "timeout_s": 10, "arguments": {"payload": {"account": "acct-503"}}}))
        t.start()
        item = data(rig.relay("relay", "endpoint_inbox_next", {"wait_s": 5}))["item"]
        rig.relay("relay", "endpoint_inbox_ack", {"message_id": item["message_id"]})                 # lost: answered, not recorded
        again = data(rig.relay("relay", "endpoint_inbox_next", {"wait_s": 3}))["item"]               # offered again after the re-offer interval
        assert again["message_id"] == item["message_id"] and again["delivery"] == 2
        rig.relay("relay", "endpoint_inbox_ack", {"message_id": item["message_id"]})                 # the second ack counts
        rig.relay("relay", "endpoint_reply", {"message_id": item["message_id"], "output": {"status": "handled"}})
        t.join(5)
        assert rig.sim.state()["relay"]["reoffered"][item["message_id"]] == {"tool": "deliver", "offers": 2, "acks_dropped": 1, "reply_calls": 1}
    finally:
        rig.stop()


def test_lost_response_applies_the_credit_and_a_resend_replays_it_and_a_temporarily_refusal_moves_nothing(rig):
    data(rig.world("factory", "mark_build_complete", {"order_id": "o1", "release": {"version": "1.0.0"}}))
    args = {"account": "acct-lost", "amount_cents": 300, "idempotency_key": "credit:r-lost"}
    with pytest.raises(asyncio.TimeoutError):                                    # the caller gets no answer at all (the stream never completes)
        rig.world("app", "accounts_credit", args, timeout=1)
    assert rig.sim.live.snapshot()["balances"]["acct-lost"] == 10300             # ...but the credit was applied
    again = data(rig.world("app", "accounts_credit", args))["data"]
    assert again["replayed"] is True and again["response"]["balance_cents"] == 10300 and rig.sim.live.snapshot()["replayed_keys"] == 1
    notes = [json.loads(l).get("note") for l in open(os.path.join(rig.sim.dir, "calls.jsonl")) if '"accounts_credit"' in l]
    assert notes[0].startswith("applied, response dropped")
    r = data(rig.world("app", "accounts_credit", {"account": "acct-temp", "amount_cents": 5, "idempotency_key": "credit:r-temp"}))
    assert r["ok"] is False and "temporarily" in r["error"]["message"] and rig.sim.live.snapshot()["balances"]["acct-temp"] == 10000


def test_a_credit_in_flight_is_not_resent_by_retry_pending(tmp_path):
    from demo.simworld.product import CreditDesk
    from harness.store import Store

    class Slow:
        def __init__(self):
            self.gate, self.credits = threading.Event(), 0

        def call(self, tool, args, key=None, copy=None):
            if tool == "accounts_get":
                return {"exists": True, "frozen": False}
            self.credits += 1
            self.gate.wait(5)
            return {}
    w, emitted = Slow(), []
    desk = CreditDesk(Store(str(tmp_path / "h.db")), w, "run", emitted.append)
    t = threading.Thread(target=desk.handle_delivery, args=("credit.requested", "r1", {"account": "acct-1", "amount_cents": 10}, "2026-12-14T09:00:00Z"))
    t.start()
    for _ in range(100):
        if w.credits:
            break
        time.sleep(0.02)
    desk.retry_pending()                                                         # what Core's retry loop does, concurrently
    w.gate.set()
    t.join(5)
    assert w.credits == 1
    desk.retry_pending()
    assert w.credits == 1                                                        # DONE now: nothing left to retry
    assert emitted[-1]["request_id"] == "r1" and [c["tool"] for c in emitted[-1]["world_calls"]] == ["accounts_get", "accounts_credit"]
