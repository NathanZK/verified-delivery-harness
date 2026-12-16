"""One reply request per message in flight from this worker; the relay's own tool documentation captured at connect.

The retry loop (`_retry_loop` -> `retry_pending`) ticks every second and re-sends any message still in state 'done'. The state becomes
'replied' only after the reply request returns, so a slow reply used to be sent a second time while the first was still in flight
(seen live: a second endpoint_reply started 1.2 s into a 3.7 s one). ACK ordering, retry intervals and delivery semantics are unchanged."""
import contextlib
import json
import threading
import time
from types import SimpleNamespace as NS

import pytest

from harness.relay import McpRelayClient, RelayError, RelayRunner, tool_docs
from tests.test_relay import KEY, FakeRelay, Rig


class SlowRelay(FakeRelay):
    """Records every endpoint_reply request when it STARTS; a reply waits on its gate (bounded) so the test controls how long it is in flight."""

    def __init__(self, store=None):
        super().__init__(store)
        self.started, self.inflight, self.max_inflight = [], 0, 0
        self.gates: dict = {}                       # message_id -> Event; absent -> no delay
        self.lock = threading.Lock()
        self.raise_base = None

    def call(self, tool, args):
        if tool != "endpoint_reply":
            return super().call(tool, args)
        mid = args["message_id"]
        with self.lock:
            self.started.append(mid)
            self.inflight += 1
            self.max_inflight = max(self.max_inflight, self.inflight)
        try:
            g = self.gates.get(mid)
            if g is not None:
                g.wait(3)                           # bounded: a missing guard shows up as a second request, not as a hung test
            if self.raise_base is not None:
                exc, self.raise_base = self.raise_base, None
                raise exc
            return super().call(tool, args)
        finally:
            with self.lock:
                self.inflight -= 1


class Boom(BaseException):
    """Not an Exception: what a cancellation or interpreter exit looks like to the code."""


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    r.relay = SlowRelay(r.store)
    r.runner = RelayRunner(r.core, r.store, r.cfg, client_factory=lambda: r.relay)
    return r


def health(mid):
    return {"message_id": mid, "kind": "health"}


def start(target, *a):
    t = threading.Thread(target=target, args=a, daemon=True)
    t.start()
    return t


def wait_for(fn, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.01)
    return fn()


def state(rig, mid):
    return rig.row(mid)["state"]


# ---- 1. a slow reply is not sent a second time while it is in flight ---------------------------------------------------------
def test_a_reply_slower_than_the_retry_interval_never_gets_a_second_concurrent_request(rig):
    gate = rig.relay.gates["m1"] = threading.Event()
    t = start(rig.runner.process_item, health("m1"))
    assert wait_for(lambda: rig.relay.started == ["m1"])                         # the first reply request is in flight
    assert state(rig, "m1") == "done"                                           # ... and the state is still 'done': exactly what the retry loop selects
    for _ in range(5):                                                          # the retry loop ticking while the reply is slow
        rig.runner.retry_pending(force=True)
    time.sleep(0.05)
    assert rig.relay.started == ["m1"] and rig.relay.max_inflight == 1          # still ONE request
    gate.set(); t.join(3)
    assert rig.relay.started == ["m1"] and len(rig.relay.replies) == 1 and state(rig, "m1") == "replied"


def test_the_real_retry_loop_cadence_is_covered_too(rig):
    """Not just force=True: a loop that selects by the normal 1 s rule while the reply is slow."""
    gate = rig.relay.gates["m1"] = threading.Event()
    t = start(rig.runner.process_item, health("m1"))
    assert wait_for(lambda: rig.relay.started == ["m1"])
    rig.store.db.execute("UPDATE relay_messages SET updated=? WHERE message_id='m1'", (time.time() - 10,))      # older than the 1 s retry interval
    rig.runner.retry_pending()
    rig.runner.retry_pending()
    assert rig.relay.started == ["m1"]
    gate.set(); t.join(3)


# ---- 2. the guard is released on every path ---------------------------------------------------------------------------------
def test_the_guard_is_released_after_a_reply_error_and_the_message_stays_retryable(rig):
    rig.relay.fail_replies = 1
    rig.runner.process_item(health("m1"))                                       # the reply fails (RelayError), caught inside
    assert rig.runner._replying == set() and state(rig, "m1") == "done" and rig.row("m1")["attempts"] == 1
    assert rig.relay.replies == []
    rig.runner.retry_pending(force=True)                                        # the existing retry mechanism sends it
    assert state(rig, "m1") == "replied" and len(rig.relay.replies) == 1 and rig.runner._replying == set()


def test_the_guard_is_released_when_the_reply_is_interrupted_by_a_non_exception(rig):
    rig.relay.raise_base = Boom()
    with pytest.raises(Boom):
        rig.runner.process_item(health("m1"))
    assert rig.runner._replying == set()                                        # nothing leaked by a cancellation-like exit
    assert state(rig, "m1") == "done"
    rig.runner.retry_pending(force=True)
    assert state(rig, "m1") == "replied" and len(rig.relay.replies) == 1


def test_the_guard_is_released_when_the_message_row_is_unreadable(rig):
    rig.runner._send_stored("never-seen")                                       # no such row: returns without a request
    rig.runner._send_stored("never-seen", require_done=True)
    assert rig.runner._replying == set() and rig.relay.started == []


# ---- 3. a replied message is not sent again by the retry paths ---------------------------------------------------------------
def test_a_replied_message_is_not_sent_again_by_the_retry_paths(rig):
    rig.runner.process_item(health("m1"))
    assert state(rig, "m1") == "replied" and rig.relay.started == ["m1"]
    rig.runner.retry_pending(force=True)
    rig.runner.retry_pending()
    rig.runner._send_stored("m1", require_done=True)                            # a stale selection that raced with the first reply's completion
    assert rig.relay.started == ["m1"]


def test_a_stale_retry_selection_that_loses_the_race_sends_nothing(rig):
    """Selection saw state 'done'; before the guard was taken the first reply completed. The state is re-read under the guard."""
    gate = rig.relay.gates["m1"] = threading.Event()
    t = start(rig.runner.process_item, health("m1"))
    assert wait_for(lambda: rig.relay.started == ["m1"])
    gate.set(); t.join(3)
    assert state(rig, "m1") == "replied"
    rig.runner._send_stored("m1", require_done=True)
    assert rig.relay.started == ["m1"]


def test_retry_pending_itself_skips_a_message_that_was_replied_between_selection_and_send(rig):
    """The race the guard alone cannot close: the retry loop selected 'done' rows, then the first reply completed before the retry sent."""
    rig.relay.fail_replies = 1
    rig.runner.process_item(health("m1"))                                      # done, waiting for a retry
    real = rig.runner._send_stored

    def lose_the_race(mid, require_done=False):
        rig.store.db.execute("UPDATE relay_messages SET state='replied' WHERE message_id=?", (mid,))      # the other reply finished meanwhile
        return real(mid, require_done)
    rig.runner._send_stored = lose_the_race
    rig.runner.retry_pending(force=True)
    assert rig.relay.started == ["m1"] and rig.relay.replies == []             # only the failed first request: nothing was sent a second time


# ---- 4. different messages are not serialised ---------------------------------------------------------------------------------
def test_two_different_messages_can_have_replies_in_flight_at_the_same_time(rig):
    g1, g2 = rig.relay.gates["m1"], rig.relay.gates["m2"] = threading.Event(), threading.Event()
    t1, t2 = start(rig.runner.process_item, health("m1")), start(rig.runner.process_item, health("m2"))
    assert wait_for(lambda: sorted(rig.relay.started) == ["m1", "m2"])
    assert wait_for(lambda: rig.relay.max_inflight == 2) and rig.runner._replying == {"m1", "m2"}
    g1.set(); g2.set(); t1.join(3); t2.join(3)
    assert len(rig.relay.replies) == 2 and rig.runner._replying == set()


def test_the_retry_loop_still_sends_other_messages_while_one_reply_is_in_flight(rig):
    rig.relay.fail_replies = 1
    rig.runner.process_item(health("m2"))                                       # m2: reply failed, waiting for a retry
    g1 = rig.relay.gates["m1"] = threading.Event()
    t = start(rig.runner.process_item, health("m1"))                            # m1: reply in flight
    assert wait_for(lambda: "m1" in rig.relay.started)
    rig.runner.retry_pending(force=True)                                        # m1 is skipped, m2 is sent
    assert state(rig, "m2") == "replied" and [r["message_id"] for r in rig.relay.replies] == ["m2"]
    g1.set(); t.join(3)
    assert state(rig, "m1") == "replied"


# ---- 5. restart recovery -------------------------------------------------------------------------------------------------------
def test_restart_recovery_retries_a_reply_that_was_not_completed_and_does_not_redispatch(rig):
    rig.relay.fail_replies = 1
    rig.runner.process_item(health("m1"))
    assert state(rig, "m1") == "done" and rig.relay.replies == []
    relay2 = SlowRelay(rig.store)
    runner2 = RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: relay2)       # a restarted worker: empty in-memory guard
    dispatched = []
    runner2.dispatch = lambda item: dispatched.append(item.message_id)
    runner2.recover()
    assert wait_for(lambda: state(rig, "m1") == "replied")
    assert [r["message_id"] for r in relay2.replies] == ["m1"] and dispatched == []             # replied once, handler not run again
    assert runner2._replying == set()


def test_restart_recovery_handles_a_received_but_unhandled_message_once(rig):
    rig.store.db.execute("INSERT INTO relay_messages(message_id,kind,raw,state,at,updated) VALUES('m9','health',?,'received',?,?)",
                         (json.dumps(health("m9")), time.time(), time.time()))
    relay2 = SlowRelay(rig.store)
    runner2 = RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: relay2)
    runner2.recover()
    assert wait_for(lambda: state(rig, "m9") == "replied")
    assert relay2.started == ["m9"] and len(relay2.replies) == 1


# ---- 6. duplicate delivery -----------------------------------------------------------------------------------------------------
def test_a_duplicate_delivery_of_an_existing_message_id_does_not_redispatch_the_handler(rig):
    calls = []
    rig.core.deliver = lambda a: calls.append(a) or {"request_id": a["request_id"], "status": "handled"}
    item = rig.call("d1", "deliver", request_id="q1", product_id="p", kind="ticket.created", payload={"ticket_id": "T"})
    rig.runner.process_item(item)
    rig.runner.process_item(item)
    assert len(calls) == 1 and rig.relay.acks == ["d1", "d1"]                  # acked each time (unchanged), dispatched once
    assert len(rig.relay.replies) == 2 and rig.relay.replies[0]["output"] == rig.relay.replies[1]["output"]     # the stored reply is sent again


def test_a_duplicate_delivery_while_the_first_reply_is_in_flight_adds_no_second_request(rig):
    rig.core.deliver = lambda a: {"request_id": a["request_id"], "status": "handled"}
    gate = rig.relay.gates["d1"] = threading.Event()
    item = rig.call("d1", "deliver", request_id="q1", product_id="p", kind="ticket.created", payload={"ticket_id": "T"})
    t = start(rig.runner.process_item, item)
    assert wait_for(lambda: rig.relay.started == ["d1"])
    rig.runner.process_item(item)                                               # the relay offers it again: acked, no handler, no second reply
    assert rig.relay.started == ["d1"] and rig.relay.acks == ["d1", "d1"]
    gate.set(); t.join(3)
    assert len(rig.relay.replies) == 1


# ---- the guard is what these tests prove ----------------------------------------------------------------------------------------
def test_without_the_guard_the_first_test_would_fail(rig, monkeypatch):
    """Mutation witness: replace the guarded method with the previous unguarded behaviour and the slow-reply test's property is violated."""
    orig = RelayRunner._send_stored_locked
    monkeypatch.setattr(RelayRunner, "_send_stored", lambda self, mid, require_done=False: orig(self, mid, require_done))
    gate = rig.relay.gates["m1"] = threading.Event()
    t = start(rig.runner.process_item, health("m1"))
    assert wait_for(lambda: rig.relay.started == ["m1"])
    t2 = start(rig.runner.retry_pending, True)                                  # the loop tick; bounded by the 3 s gate wait
    assert wait_for(lambda: len(rig.relay.started) == 2)                        # a second concurrent request: what the guard prevents
    gate.set(); t.join(5); t2.join(5)
    assert rig.relay.max_inflight == 2


# =====================================================================================================================================
# Task A: the relay's own tool documentation, captured from the list_tools made at connect
# =====================================================================================================================================
def make_tool(name, description="", annotations=None, output_schema=None, title=None):
    ann = NS(model_dump=lambda exclude_none=True: dict(annotations or {})) if annotations is not None else None
    return NS(name=name, title=title, description=description, annotations=ann, inputSchema={"type": "object"}, outputSchema=output_schema)


def run_client(monkeypatch, tools):
    """A McpRelayClient against a fake MCP: counts the requests it makes."""
    import mcp
    import mcp.client.streamable_http as sh
    seen = {"initialize": 0, "list_tools": 0, "call_tool": 0, "headers": None}

    class FakeSession:
        def __init__(self, r, w): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def initialize(self): seen["initialize"] += 1
        async def list_tools(self):
            seen["list_tools"] += 1
            return NS(tools=tools)
        async def call_tool(self, *a, **k):
            seen["call_tool"] += 1
            return NS(content=[], structuredContent={}, isError=False)

    @contextlib.asynccontextmanager
    async def fake_http(url, headers=None, **k):
        seen["headers"] = headers
        yield (None, None, None)
    monkeypatch.setattr(mcp, "ClientSession", FakeSession)
    monkeypatch.setattr(sh, "streamablehttp_client", fake_http)
    diags, schemas = [], []
    client = McpRelayClient("https://relay.example/mcp", KEY, on_tools=schemas.append, diag=lambda k, p: diags.append((k, p)))
    assert client._ready.wait(5)
    return client, seen, diags, schemas


def test_tool_descriptions_and_annotations_are_captured_at_initialisation_without_an_extra_request(monkeypatch):
    tools = [make_tool("endpoint_inbox_ack", "Claim an inbox item so it is not offered again.", {"readOnlyHint": False, "idempotentHint": True, "title": "Ack"}),
             make_tool("endpoint_reply", "Answer an item.", {"destructiveHint": False}, output_schema={"type": "object", "properties": {"status": {"type": "string"}}}),
             make_tool("endpoint_inbox_next", "Wait for the next item.")]
    client, seen, diags, schemas = run_client(monkeypatch, tools)
    try:
        assert seen["initialize"] == 1 and seen["list_tools"] == 1 and seen["call_tool"] == 0           # the one list_tools of the connect; nothing added
        docs = [p for k, p in diags if k == "relay.tool_docs"]
        assert len(docs) == 1
        by = {t["name"]: t for t in docs[0]["tools"]}
        assert set(by) == {"endpoint_inbox_ack", "endpoint_reply", "endpoint_inbox_next"}
        assert by["endpoint_inbox_ack"]["description"] == "Claim an inbox item so it is not offered again."
        assert by["endpoint_inbox_ack"]["annotations"] == {"readOnlyHint": False, "idempotentHint": True, "title": "Ack"}
        assert by["endpoint_reply"]["has_output_schema"] is True and json.loads(by["endpoint_reply"]["output_schema"])["properties"]["status"]
        assert by["endpoint_inbox_next"]["has_output_schema"] is False and by["endpoint_inbox_next"]["output_schema"] is None
        assert schemas == [{t.name: t.inputSchema for t in tools}]                                       # the existing input-schema callback is unchanged
    finally:
        client.close()


def test_the_capture_is_once_per_session_and_a_reconnect_records_the_new_session(monkeypatch):
    client, seen, diags, _ = run_client(monkeypatch, [make_tool("endpoint_reply", "x")])
    try:
        assert [k for k, _ in diags].count("relay.tool_docs") == 1
        client._loop.call_soon_threadsafe(client._broken.set)                                              # the session breaks -> a new one is built
        assert wait_for(lambda: seen["list_tools"] == 2, 8)                                                  # backoff 1 s
        assert [k for k, _ in diags].count("relay.tool_docs") == 2
    finally:
        client.close()


def test_a_diag_that_raises_never_breaks_the_connection(monkeypatch):
    import mcp
    import mcp.client.streamable_http as sh
    seen = {"list_tools": 0}

    class FakeSession:
        def __init__(self, r, w): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def initialize(self): pass
        async def list_tools(self):
            seen["list_tools"] += 1
            return NS(tools=[make_tool("endpoint_reply", "x")])

    @contextlib.asynccontextmanager
    async def fake_http(url, headers=None, **k):
        yield (None, None, None)
    monkeypatch.setattr(mcp, "ClientSession", FakeSession)
    monkeypatch.setattr(sh, "streamablehttp_client", fake_http)
    errors = []

    def diag(kind, payload):
        if kind == "relay.tool_docs":
            raise RuntimeError("database is locked")
        errors.append(kind)
    client = McpRelayClient("https://relay.example/mcp", KEY, diag=diag)
    try:
        assert client._ready.wait(5) and seen["list_tools"] == 1 and "relay.connect_error" not in errors      # no reconnect loop
    finally:
        client.close()


def test_a_tool_named_like_a_secret_is_scrubbed_too():
    out = tool_docs([make_tool(KEY), make_tool("swrelay.v1.OtherKey0123456789abcdefABCDEF")], KEY)
    assert KEY not in json.dumps(out) and "OtherKey" not in json.dumps(out)


@pytest.mark.parametrize("secret", ["eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc_DEF-ghi", "ghp_abcdefghijklmnopqrstuvwxyz0123", "sk-abcdefghijklmnop1234",
                                    "api_key=abcdefghijklmnopqrstuvwxyz0123", "token: hunter2hunter2"])
def test_common_token_shapes_are_redacted_from_the_documentation(secret):
    assert secret not in json.dumps(tool_docs([make_tool("endpoint_reply", f"Example: {secret} end.")], KEY))


def test_a_failing_capture_never_breaks_the_connection(monkeypatch):
    bad = NS(name="endpoint_reply", description=None, annotations=object(), inputSchema={}, outputSchema=object())
    client, seen, diags, schemas = run_client(monkeypatch, [bad])
    try:
        assert client._ready.is_set() and schemas
    finally:
        client.close()


SECRETS = ["swrelay.v1.AbCdEf0123456789SECRETKEY", "Bearer abcdef0123456789abcdef0123", "0f8fad5b-d9cb-469f-a165-70867728950e",
           "9b74c9897bac770ffc029102a200c5de0c0a8f3b1d2e4f5a6b7c8d9e0f1a2b3c", "QWxhZGRpbjpvcGVuIHNlc2FtZVRoaXNJc0FMb25nT3BhcXVlVG9rZW5ValueXYZ"]


def test_the_capture_never_carries_secrets_session_ids_or_payloads():
    desc = "Use key " + SECRETS[0] + ", header " + SECRETS[1] + ", session " + SECRETS[2] + ", digest " + SECRETS[3] + ", blob " + SECRETS[4] + ". " + "P" * 5000
    ann = {"title": SECRETS[0], "readOnlyHint": True, "nested": {"key": SECRETS[0]}, "items": [SECRETS[1]], "n": 5}
    out = tool_docs([make_tool("endpoint_reply", desc, ann, output_schema={"example": SECRETS[2], "pad": "Q" * 5000}, title=SECRETS[4])], KEY)
    text = json.dumps(out)
    for s in SECRETS + [KEY]:
        assert s not in text, s
    t = out[0]
    assert len(t["description"]) <= 1500 and len(t["output_schema"]) <= 1500 and len(t["title"]) <= 120
    assert set(t["annotations"]) <= {"title", "readOnlyHint", "n"} and "nested" not in t["annotations"] and "items" not in t["annotations"]
    assert t["description"].count("[redacted]") >= 4


def test_a_key_that_looks_like_nothing_special_is_still_removed_and_prose_is_bounded():
    key = "plain-key-value-123"
    out = tool_docs([make_tool("endpoint_reply", f"Authenticate with {key} please. " + "word " * 2000, {"title": f"t {key}"}, title=f"x {key}")], key)
    text = json.dumps(out)
    assert key not in text and len(out[0]["description"]) == 1500


def test_the_capture_is_bounded_in_tools_and_robust_to_odd_entries():
    out = tool_docs([make_tool(f"t{i}", "d") for i in range(100)], KEY)
    assert len(out) == 30
    odd = tool_docs([None, NS(), NS(name=5, description=3), object()], KEY)
    assert len(odd) == 4 and all("name" in o for o in odd)
    assert tool_docs(None, KEY) == [] and tool_docs([], KEY) == []
    assert re_name("bad name!\n") == "bad?name??"


def re_name(n):
    return tool_docs([make_tool(n)], KEY)[0]["name"]
