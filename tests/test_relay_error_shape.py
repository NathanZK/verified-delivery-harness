"""Relay error replies must match the relay's own endpoint_reply schema: error = {code, message}, never a bare string.

SCHEMA is the endpoint_reply input schema exactly as the live relay reported it (diagnostic `relay.tools`, recorded at
first contact). Fake-relay tests validate against it; the last test sends the replies through the REAL McpRelayClient
to a localhost stub that applies the same schema, to show an accepted error reply leaves the shared session untouched.
"""
import json
import threading

import jsonschema
import pytest
import uvicorn
from mcp.server.fastmcp import FastMCP

import harness.relay as relay
from harness.config import Config
from harness.core import Core
from harness.halden.product import HaldenProduct
from harness.relay import RelayError, RelayRunner
from harness.store import Store
from tests.test_relay import KEY, FakeRelay, Rig

SCHEMA = {
    "properties": {
        "message_id": {"type": "string", "pattern": "^[A-Za-z0-9_.:-]{1,160}$"},
        "output": {"type": "object"},
        "error": {"type": "object", "required": ["code"],
                  "properties": {"code": {"type": "string", "pattern": "^[a-z][a-z0-9_.]{0,63}$"},
                                 "message": {"type": "string", "maxLength": 500}}},
    },
    "required": ["message_id"], "type": "object", "additionalProperties": False,
}


class SchemaRelay(FakeRelay):
    """Rejects an endpoint_reply that violates the live schema, the way the real relay does (a tool error)."""
    def call(self, tool, args):
        if tool == "endpoint_reply":
            try:
                jsonschema.validate(args, SCHEMA)
            except jsonschema.ValidationError as e:
                raise RelayError(f"invalid endpoint_reply: {e.message}"[:200]) from None
        return super().call(tool, args)


def make(tmp_path):
    rig = Rig(tmp_path)
    rig.relay = SchemaRelay(rig.store)
    rig.runner = RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: rig.relay)
    return rig


def only_reply(rig, mid):
    (r,) = [r for r in rig.relay.replies if r["message_id"] == mid]
    return r


CASES = [   # (item, expected code)
    ({"message_id": "e1", "kind": "mystery"}, "unknown_kind"),
    ({"message_id": "e2", "kind": "probe", "tool": "submit_order", "arguments": {"order_id": "o"}}, "probe_unsupported"),
    ({"message_id": "e3", "kind": "call", "tool": "deliver", "arguments": {}}, "missing_argument"),
    ({"message_id": "e4", "kind": "call", "tool": "nuke", "arguments": {}}, "unknown_tool"),
    ({"message_id": "e5", "kind": "webhook", "body": "not json"}, "bad_webhook_body"),
    ({"message_id": "e6", "kind": "webhook", "body": json.dumps({"type": "x"})}, "no_active_run"),
]


@pytest.mark.parametrize("item,code", CASES, ids=[c for _, c in CASES])
def test_every_handler_error_is_a_schema_valid_object_and_is_accepted(tmp_path, item, code):
    rig = make(tmp_path)
    rig.store.kv_set("active_run", "r1") if code == "bad_webhook_body" else None
    rig.runner.process_item(item)
    r = only_reply(rig, item["message_id"])
    jsonschema.validate(r, SCHEMA)
    assert r["error"]["code"] == code and r["error"]["message"] and "output" not in r
    assert rig.row(item["message_id"])["state"] == "replied"
    assert not rig.store.diags("relay.reply_error") and not rig.store.diags("relay.reply_gave_up")


def test_unexpected_exception_replies_handler_error(tmp_path):
    rig = make(tmp_path)
    rig.core.describe = lambda: (_ for _ in ()).throw(ValueError("boom " + "x" * 800 + KEY))
    rig.runner.process_item({"message_id": "x1", "kind": "call", "tool": "describe", "arguments": {}})
    r = only_reply(rig, "x1")
    jsonschema.validate(r, SCHEMA)
    assert r["error"]["code"] == "handler_error" and len(r["error"]["message"]) <= 500 and KEY not in json.dumps(r)


def test_oversize_output_replies_output_too_large(tmp_path):
    rig = make(tmp_path)
    rig.core.deliver = lambda a: {"blob": "x" * 70000}
    rig.runner.process_item({"message_id": "d1", "kind": "call", "tool": "deliver", "arguments": {"request_id": "q"}})
    r = only_reply(rig, "d1")
    jsonschema.validate(r, SCHEMA)
    assert r["error"]["code"] == "output_too_large"


def test_legacy_string_error_rows_are_converted_when_resent(tmp_path):
    """A row stored by the old code holds a bare string; resending it must still satisfy the schema."""
    rig = make(tmp_path)
    rig.store.db.execute("INSERT INTO relay_messages(message_id,kind,raw,state,error,at,updated) VALUES('old','call','{}','done','unknown tool',1,1)")
    rig.runner._send_stored("old")
    r = only_reply(rig, "old")
    jsonschema.validate(r, SCHEMA)
    assert r["error"] == {"code": "handler_error", "message": "unknown tool"} and rig.row("old")["state"] == "replied"


def test_the_old_string_shape_would_be_rejected_by_the_schema():
    """Guards the fixture itself: if SchemaRelay accepted a string error these tests would prove nothing."""
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"message_id": "m", "error": "unknown tool"}, SCHEMA)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"message_id": "m", "error": {"code": "Bad Code", "message": "x"}}, SCHEMA)


def test_error_object_normalises_codes_and_truncates():
    assert relay.error_object('{"code": "no_active_run", "message": "no active run"}') == {"code": "no_active_run", "message": "no active run"}
    assert relay.error_object('{"code": "Bad Code!", "message": "m"})')["code"] == "handler_error"          # unparsable: fallback
    assert relay.error_object(json.dumps({"code": "Bad Code!", "message": "m"}))["code"] == "handler_error"
    assert len(relay.error_object("y" * 900)["message"]) == 500
    assert "SECRETKEY" not in relay.error_object("a SECRETKEY b", "SECRETKEY")["message"]


# ---- real client, localhost stub applying the live schema ------------------------------------------------
@pytest.fixture
def stub():
    state = {"replies": [], "sent": False}
    release = threading.Event()
    mcp = FastMCP("relay-stub")

    @mcp.tool()
    async def endpoint_inbox_next(wait_s: float = 20) -> dict:
        import asyncio
        if not state["sent"]:
            state["sent"] = True
            return {"item": {"message_id": "bad1", "kind": "call", "tool": "nuke", "args": {}, "delivery": 1}}
        while not release.is_set():
            await asyncio.sleep(0.005)
        return {"item": None}

    @mcp.tool()
    async def endpoint_inbox_ack(message_id: str) -> dict:
        return {"ok": True}

    @mcp.tool()
    async def endpoint_reply(message_id: str, output: dict | None = None, error: dict | None = None) -> dict:
        args = {"message_id": message_id, **({"output": output} if output is not None else {}), **({"error": error} if error is not None else {})}
        jsonschema.validate(args, SCHEMA)              # a violation is a tool error, as on the real relay
        state["replies"].append(args)
        return {"ok": True}

    server = uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), host="127.0.0.1", port=0, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    ev = threading.Event()
    for _ in range(3000):
        if server.started and server.servers:
            break
        ev.wait(0.005)
    else:
        server.should_exit = True
        pytest.fail("stub server did not start")
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}/mcp", state
    release.set()
    server.should_exit = True
    th.join(5)


def run_against_stub(tmp_path, url):
    cfg = Config(db_path=str(tmp_path / "c.db"), evidence_dir=str(tmp_path / "ev"), repo_url="https://github.com/x/y",
                 relay_key=KEY, relay_url=url, relay_pollers=1, relay_wait_s=1)
    store = Store(cfg.db_path)
    runner = RelayRunner(Core(cfg, store, HaldenProduct(), commit_fn=lambda: "abc"), store, cfg)
    runner.start()
    try:
        ev = threading.Event()
        for _ in range(4000):
            row = runner._row("bad1")
            if row is not None and (row["state"] == "replied" or store.diags("relay.reply_error")):
                break
            ev.wait(0.005)
        reconnects = len(store.diags("relay.tools")) - 1       # every (re)connect lists the tools again; stop() is not counted
        return runner, store, runner._row("bad1"), reconnects
    finally:
        runner.stop()


def test_error_reply_is_accepted_by_the_real_client_and_the_session_survives(tmp_path, stub):
    url, state = stub
    runner, store, row, reconnects = run_against_stub(tmp_path, url)
    assert row["state"] == "replied" and not store.diags("relay.reply_error")
    assert state["replies"] == [{"message_id": "bad1", "error": {"code": "unknown_tool", "message": "unknown tool"}}]
    assert reconnects == 0 and not store.diags("relay.connect_error")        # the shared session was not torn down


def test_old_string_shape_is_rejected_by_the_same_stub(tmp_path, stub, monkeypatch):
    """Negative control: with the previous behaviour the identical run fails, so the test above has teeth.
    Whether the REAL relay signals such a rejection as a tool error (session kept) or a protocol error (our client
    then reconnects) is not known; this stub uses a tool error, so only the lost reply is asserted."""
    url, state = stub
    monkeypatch.setattr(relay, "error_object", lambda stored, key="": json.loads(stored)["message"])
    runner, store, row, reconnects = run_against_stub(tmp_path, url)
    assert store.diags("relay.reply_error") and state["replies"] == []
    assert row["state"] == "done"                                   # never delivered: it would be retried and rejected again
