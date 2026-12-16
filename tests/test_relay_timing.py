"""Relay timing instrumentation.

Sections: (1) migration, (2) stage timing / retries / redelivery with a FAKE relay and a fake clock,
(3) poll lifecycle, (4) the REAL McpRelayClient against a LOCAL stub MCP server.
Only section 4 says anything about the real client/SDK, and it says nothing about the real Relay service:
the fake relay in sections 2-3 implements whatever behaviour a test needs (for example "queue calls behind a poll").
"""
import sqlite3
import threading
from datetime import datetime, timezone

import pytest
import uvicorn
from mcp.server.fastmcp import FastMCP

import harness.relay as relay
from harness.relay import McpRelayClient, RelayRunner
from tests.test_relay import KEY, FakeRelay, Rig

OLD_SCHEMA = ("CREATE TABLE relay_messages(message_id TEXT PRIMARY KEY, kind TEXT, raw TEXT, state TEXT, "
              "output TEXT, error TEXT, attempts INT DEFAULT 0, at REAL, updated REAL)")     # as shipped before the instrumentation


def until(pred, timeout=10):
    ev = threading.Event()
    for _ in range(int(timeout / 0.005)):
        if pred():
            return
        ev.wait(0.005)
    raise AssertionError("condition not reached")


class Clock:
    """Deterministic clock for relay._mono/_wall; fake relay calls advance it instead of sleeping."""
    def __init__(self, t=1_000_000.0):
        self.t, self.lock = t, threading.Lock()

    def __call__(self):
        return self.t

    def advance(self, dt):
        with self.lock:
            self.t += dt


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(relay, "_mono", c)
    monkeypatch.setattr(relay, "_wall", c)
    return c


class DbProxy:
    """Forwards to the real connection; statements matching `fail` raise."""
    def __init__(self, db, fail):
        self._db, self.fail = db, fail

    def execute(self, sql, *a):
        if self.fail(sql):
            raise sqlite3.OperationalError("injected failure")
        return self._db.execute(sql, *a)

    def __getattr__(self, k):
        return getattr(self._db, k)


class TimedRelay(FakeRelay):
    """Fake relay: ack/reply take fake time; a tool can be held once (entered/gate); hooks run inside a call."""
    def __init__(self, clock, store=None, ack_s=0.0, reply_s=0.0):
        super().__init__(store)
        self.clock, self.ack_s, self.reply_s = clock, ack_s, reply_s
        self.mu, self.running, self.hold, self.hooks = threading.Lock(), {}, {}, {}
        self.fail_snapshot = self.fail_last_call = False

    def snapshot(self):
        if self.fail_snapshot:
            raise RuntimeError("snapshot broken")
        with self.mu:
            return {"running": {k: v for k, v in self.running.items() if v}, "queued": 0}

    def last_call(self):
        if self.fail_last_call:
            raise RuntimeError("last_call broken")
        return {"loop_wait_s": 0.0, "call_total_s": 0.0}

    def call(self, tool, args):
        with self.mu:
            self.running[tool] = self.running.get(tool, 0) + 1
        try:
            if tool in self.hold:
                entered, gate, *fail = self.hold.pop(tool)
                entered.set()
                assert gate.wait(10)
                if fail:
                    raise relay.RelayError("held call failed")
            if tool in self.hooks:
                self.hooks.pop(tool)()
            self.clock.advance({"endpoint_inbox_ack": self.ack_s, "endpoint_reply": self.reply_s}.get(tool, 0))
            return super().call(tool, args)
        finally:
            with self.mu:
                self.running[tool] -= 1


def make(tmp_path, clock, **kw):
    rig = Rig(tmp_path)
    rig.relay = TimedRelay(clock, rig.store, **kw)
    rig.runner = RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: rig.relay)
    return rig


def item(mid, deadline_ms=None, tool="describe", delivery=1, **extra):
    d = {"message_id": mid, "kind": "health", "tool": tool, "args": {}, "delivery": delivery, **extra}
    if deadline_ms is not None:
        d["deadline_ms"] = deadline_ms
    return d


def timings(rig):
    return rig.store.diags("relay.timing")


# ============================ 1. migration (C1) ============================================================
def old_db(rig):
    rig.store.db.execute("DROP TABLE relay_messages")
    rig.store.db.execute(OLD_SCHEMA)


def cols(rig):
    return {r[1] for r in rig.store.db.execute("PRAGMA table_info(relay_messages)")}


def test_pre_instrumentation_schema_is_migrated_and_old_rows_still_work(tmp_path, clock):
    rig = Rig(tmp_path)
    old_db(rig)
    rig.store.db.execute("INSERT INTO relay_messages(message_id,kind,raw,state,output,at,updated) VALUES('old','health','{}','done',?,1,1)",
                         ('{"contract_version": "1"}',))
    relay_obj = TimedRelay(clock, rig.store)
    runner = RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: relay_obj)
    assert {"timeline", "done_at", "replied_at"} <= cols(rig)
    runner._send_stored("old")                                 # a row written before the migration is replied normally
    assert rig.row("old")["state"] == "replied" and relay_obj.replies[0]["message_id"] == "old"
    RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: relay_obj)       # idempotent on an already-migrated table


def test_interrupted_migration_is_completed_on_next_start(tmp_path, clock):
    rig = Rig(tmp_path)
    old_db(rig)
    rig.store.db.execute("ALTER TABLE relay_messages ADD COLUMN timeline TEXT")        # crashed after the first ALTER
    RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: TimedRelay(clock))
    assert {"timeline", "done_at", "replied_at"} <= cols(rig)


def test_failed_migration_fails_startup_loudly_and_never_reaches_messages(tmp_path, clock):
    rig = Rig(tmp_path)
    old_db(rig)
    rig.store.db = DbProxy(rig.store.db, lambda sql: "ALTER TABLE" in sql and "done_at" in sql)
    with pytest.raises(sqlite3.OperationalError):
        RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: TimedRelay(clock))


def test_migration_that_leaves_a_column_missing_is_an_error(tmp_path):
    rig = Rig(tmp_path)
    old_db(rig)
    rig.store.db = DbProxy(rig.store.db, lambda sql: False)
    real_execute = rig.store.db.execute
    rig.store.db.execute = lambda sql, *a: None if "ADD COLUMN replied_at" in sql else real_execute(sql, *a)    # ALTER "succeeds" but does nothing
    with pytest.raises(RuntimeError, match="replied_at"):
        relay.migrate(rig.store.db)


# ============================ 2. stage timing (fake relay, fake clock) =====================================
def test_stages_recorded_with_per_attempt_durations(tmp_path, clock):
    rig = make(tmp_path, clock, ack_s=0.5, reply_s=0.25)
    rig.runner.process_item(item("m1"))
    (t,) = timings(rig)
    assert [a["s"] for a in t["acks"]] == [0.5] and [r["s"] for r in t["replies"]] == [0.25]
    assert t["total_s"] == 0.75 and len(t["dispatch_s"]) == 1 and t["gave_up"] is False
    assert [d["delivery"] for d in t["deliveries"]] == [1] and t["deliveries"][0]["to_ack_s"] == 0.0
    events = [e["stage"] for e in rig.runner._load_events("m1")]
    assert events == ["received", "ack_start", "ack_end", "dispatch_start", "dispatch_end", "reply_start", "reply_end"]


def test_ack_delay_and_reply_delay_are_distinguishable(tmp_path, clock):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a, b = make(tmp_path / "a", clock, ack_s=12.0), make(tmp_path / "b", clock, reply_s=12.0)
    a.runner.process_item(item("m1"))
    b.runner.process_item(item("m2"))
    ta, tb = timings(a)[0], timings(b)[0]
    assert (ta["acks"][0]["s"], ta["replies"][0]["s"]) == (12.0, 0.0)
    assert (tb["acks"][0]["s"], tb["replies"][0]["s"]) == (0.0, 12.0)


def test_past_deadline_uses_ms_or_iso_deadline(tmp_path, clock):
    rig = make(tmp_path, clock, ack_s=12.0)
    rig.runner.process_item(item("late_ms", deadline_ms=int((clock() + 5) * 1000)))
    rig.runner.process_item(item("late_iso", deadline=datetime.fromtimestamp(clock() + 5, tz=timezone.utc).isoformat()))
    rig.relay.ack_s = 0.0
    rig.runner.process_item(item("ontime", deadline_ms=int((clock() + 5) * 1000)))
    by = {t["message_id"]: t for t in timings(rig)}
    assert by["late_ms"]["late"] is True and by["late_ms"]["past_deadline_s"] == 7.0
    assert by["late_iso"]["late"] is True and by["late_iso"]["past_deadline_s"] == 7.0
    assert by["ontime"]["late"] is False and by["ontime"]["past_deadline_s"] < 0


def test_done_at_and_replied_at_survive_retry_and_recovery(tmp_path, clock):
    rig = make(tmp_path, clock)
    rig.relay.fail_replies = 1
    rig.runner.process_item(item("m1"))
    done = rig.row("m1")["done_at"]
    assert done is not None and rig.row("m1")["replied_at"] is None and rig.row("m1")["state"] == "done"
    clock.advance(30)
    rig.runner.retry_pending(force=True)
    r = rig.row("m1")
    assert r["state"] == "replied" and r["done_at"] == done and r["replied_at"] == done + 30
    replied = r["replied_at"]
    clock.advance(5)
    RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: rig.relay).recover()     # restart: nothing is rewritten
    assert rig.row("m1")["done_at"] == done and rig.row("m1")["replied_at"] == replied


def test_history_kept_and_one_diagnostic_per_message(tmp_path, clock):
    rig = make(tmp_path, clock)
    rig.store.diag("keep.me", {"x": 1})
    rig.relay.fail_replies = 1
    rig.runner.process_item(item("m1"))
    assert timings(rig) == []                                   # failed attempt: no summary yet, but the row has the stages so far
    assert [e["stage"] for e in rig.runner._load_events("m1")][-2:] == ["reply_start", "reply_end"]
    rig.runner.retry_pending(force=True)
    (t,) = timings(rig)
    assert [r["ok"] for r in t["replies"]] == [False, True] and [r["n"] for r in t["replies"]] == [1, 2]
    assert rig.store.diags("keep.me") == [{"x": 1}]


def test_reply_gave_up_emits_a_final_diagnostic_and_frees_memory(tmp_path, clock):
    rig = make(tmp_path, clock)
    rig.relay.fail_replies = 99
    rig.runner.process_item(item("m1"))
    for _ in range(12):
        rig.runner.retry_pending(force=True)
    (t,) = timings(rig)
    assert t["gave_up"] is True and rig.runner._tlines["m1"]["open"] == 0      # nothing open: evictable


def test_stages_reached_are_persisted_before_the_call_returns(tmp_path, clock):
    """A hang or crash inside the ack leaves ack_start (and no ack_end) in the row."""
    rig = make(tmp_path, clock)
    seen = {}
    rig.relay.hooks["endpoint_inbox_ack"] = lambda: seen.setdefault("stages", [e["stage"] for e in rig.runner._load_events("m1")])
    rig.runner.process_item(item("m1"))
    assert seen["stages"] == ["received", "ack_start"]


# ---- H1: reply attempts timed independently ------------------------------------------------------------
def test_inflight_reply_keeps_its_own_timing_and_the_retry_loop_does_not_send_a_second_one(tmp_path, clock):
    rig = make(tmp_path, clock)
    entered, gate = threading.Event(), threading.Event()
    rig.relay.hold["endpoint_reply"] = (entered, gate)
    th = threading.Thread(target=rig.runner.process_item, args=(item("m1"),))
    th.start()
    assert entered.wait(10)                                     # first reply is in flight
    clock.advance(3)
    rig.runner.retry_pending(force=True)                        # the in-flight guard: no second reply goes out
    assert timings(rig) == []                                   # not flushed while the attempt is still open
    gate.set()
    th.join(10)
    (t,) = timings(rig)
    (r1,) = t["replies"]
    assert (r1["n"], r1["s"]) == (1, 3.0)                       # the 3 s stall is not hidden
    assert len(rig.relay.replies) == 1


# ---- H2: redelivery ------------------------------------------------------------------------------------
def test_delayed_ack_followed_by_redelivery_keeps_both_deliveries(tmp_path, clock):
    rig = make(tmp_path, clock)
    entered, gate = threading.Event(), threading.Event()
    rig.relay.hold["endpoint_inbox_ack"] = (entered, gate)
    th = threading.Thread(target=rig.runner.process_item, args=(item("m1", delivery=1),))
    th.start()
    assert entered.wait(10)                                     # delivery 1 is stuck in its ack
    first_wall = rig.row("m1")["at"]
    clock.advance(4)
    rig.runner.process_item(item("m1", delivery=2))             # relay redelivers
    gate.set()
    th.join(10)
    t = timings(rig)[-1]
    acks = sorted(t["acks"], key=lambda a: a["n"])
    assert [(a["delivery_n"], a["s"]) for a in acks] == [(1, 4.0), (2, 0.0)]      # the stalled ack is not erased
    assert [d["delivery"] for d in t["deliveries"]] == [1, 2]
    assert t["first_received_wall"] == first_wall == rig.row("m1")["at"]
    assert [d["wall"] for d in t["deliveries"]] == sorted(d["wall"] for d in t["deliveries"])
    assert all(a["s"] >= 0 for a in t["acks"] + t["replies"]) and t["total_s"] >= 0
    assert all(d["to_ack_s"] is None or d["to_ack_s"] >= 0 for d in t["deliveries"])


def test_reoffer_after_reply_never_produces_negative_durations(tmp_path, clock):
    rig = make(tmp_path, clock, reply_s=1.0)
    rig.runner.process_item(item("m1", delivery=1))
    clock.advance(10)
    rig.runner.process_item(item("m1", delivery=2))
    assert len(timings(rig)) == 2
    for t in timings(rig):
        assert all(a["s"] >= 0 for a in t["acks"] + t["replies"]) and (t["total_s"] is None or t["total_s"] >= 0)
    assert [d["delivery"] for d in timings(rig)[-1]["deliveries"]] == [1, 2]


def test_no_secrets_or_arguments_in_timing_data(tmp_path, clock):
    rig = make(tmp_path, clock)
    rig.runner.process_item({"message_id": "m1", "kind": "call", "tool": "order_status", "arguments": {"order_id": "SECRET-ORDER"}})
    blob = str(timings(rig)) + str(rig.store.db.execute("SELECT timeline FROM relay_messages").fetchall())
    assert KEY not in blob and "SECRET-ORDER" not in blob and "authorization" not in blob.lower()


def test_instrumentation_failures_never_break_processing(tmp_path, clock, monkeypatch):
    rig = make(tmp_path, clock)
    rig.relay.fail_snapshot = rig.relay.fail_last_call = True
    monkeypatch.setattr(rig.store, "diag", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("diag down")))
    rig.store.db = DbProxy(rig.store.db, lambda sql: "SET timeline" in sql)                # the timeline writes fail
    rig.runner.process_item(item("m1"))
    assert rig.relay.replies and rig.row("m1")["state"] == "replied"


# ============================ 3. poll lifecycle (H3) =======================================================
def test_poll_lifecycle_overlapping_completed_and_aged(tmp_path, clock):
    r = make(tmp_path, clock).runner
    p1 = r._poll_begin()
    clock.advance(0.4)
    assert r._ctx()["long_poll_in_progress"] is False and r._ctx()["oldest_poll_age_s"] == 0.4      # held for under LONG_POLL_S
    clock.advance(1.6)
    p2 = r._poll_begin()
    clock.advance(10)
    ctx = r._ctx()
    assert ctx["polls_in_flight"] == 2 and ctx["oldest_poll_age_s"] == 12.0 and ctx["long_poll_in_progress"] is True
    assert [p["id"] for p in ctx["polls"]] == [p1, p2]
    r._poll_end(p1, 0, True)
    ctx = r._ctx()
    assert ctx["polls_in_flight"] == 1 and ctx["oldest_poll_age_s"] == 10.0
    r._poll_end(p2, 1, True)
    ctx = r._ctx()
    assert ctx["polls_in_flight"] == 0 and ctx["oldest_poll_age_s"] is None and ctx["long_poll_in_progress"] is False
    assert [(p["id"], p["items"]) for p in r._poll_hist] == [(p1, 0), (p2, 1)] and r._polls == {}


def test_failed_poll_is_ended_before_the_backoff_wait(tmp_path, clock):
    rig = make(tmp_path, clock)
    real, seen = rig.runner.stop_ev, []

    class Ev:                                                   # observes the runner state during the backoff wait, then stops the loop
        def wait(self, t):
            seen.append((len(rig.runner._polls), t > 0))
            real.set()
            return True

        def is_set(self):
            return real.is_set()

        def set(self):
            real.set()

    rig.runner.stop_ev = Ev()
    rig.relay.call = lambda tool, args: (_ for _ in ()).throw(relay.RelayError("boom"))
    rig.runner._poll_loop()
    assert seen == [(0, True)]                                  # not counted as in flight while backing off
    assert [p["ok"] for p in rig.runner._poll_hist] == [False] and rig.store.diags("relay.poll_error")


def test_polls_that_end_during_a_call_are_attributed_to_it(tmp_path, clock):
    rig = make(tmp_path, clock, ack_s=0.1)
    pid = rig.runner._poll_begin()
    clock.advance(12)                                           # a held poll, 12 s old when the ack starts
    rig.relay.hooks["endpoint_inbox_ack"] = lambda: rig.runner._poll_end(pid, 0, True)
    rig.runner.process_item(item("m1"))
    (t,) = timings(rig)
    ack = t["acks"][0]
    assert ack["ctx"]["long_poll_in_progress"] is True and ack["ctx"]["oldest_poll_age_s"] == 12.0 and ack["ctx"]["polls"][0]["id"] == pid
    assert [(p["id"], p["ended_before_call_end_s"]) for p in ack["polls_ended"]] == [(pid, 0.1)]
    assert t["replies"][0]["polls_ended"] == [] and t["replies"][0]["ctx"]["long_poll_in_progress"] is False


class GatedPollRelay(TimedRelay):
    """Poll #1 waits for `deliver`; later polls block on `release`. With serialize=True, other calls queue behind a blocked poll
    (a hypothesis about the relay, implemented by this fake), costing 20 s of fake time."""
    def __init__(self, clock, store, serialize):
        super().__init__(clock, store)
        self.serialize, self.n, self.nmu = serialize, 0, threading.Lock()
        self.deliver, self.release, self.second_poll_blocked = threading.Event(), threading.Event(), threading.Event()
        self.queued_behind_poll = []

    def call(self, tool, args):
        if tool == "endpoint_inbox_next":
            with self.nmu:
                self.n += 1
                n = self.n
            if n == 1:
                assert self.deliver.wait(10)
                return {"item": item("m1")}
            if n == 2:
                self.second_poll_blocked.set()
            assert self.release.wait(10)
            return {"item": None}
        if self.serialize and self.n >= 2 and not self.release.is_set():
            self.queued_behind_poll.append(tool)
            assert self.release.wait(10)
            self.clock.advance(20)
        return super().call(tool, args)


@pytest.mark.parametrize("serialize", [False, True])
def test_long_poll_overlapping_ack_is_visible_and_serialisation_shows_in_durations(tmp_path, clock, serialize):
    rig = Rig(tmp_path)
    rig.cfg.relay_wait_s = 20
    rig.relay = GatedPollRelay(clock, rig.store, serialize)
    rig.runner = RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: rig.relay)
    rig.runner.start()
    try:
        assert rig.relay.second_poll_blocked.wait(10)           # poller B is inside a long poll
        clock.advance(15)
        rig.relay.deliver.set()                                 # poller A receives m1 and acks/replies meanwhile
        if serialize:
            until(lambda: rig.relay.queued_behind_poll)
            assert not rig.relay.replies
            rig.relay.release.set()
        else:
            until(lambda: rig.relay.replies)                    # completes while B is still polling
            assert not rig.relay.release.is_set()
        until(lambda: timings(rig))
    finally:
        rig.relay.release.set()
        rig.runner.stop()
    (t,) = timings(rig)
    ack = t["acks"][0]
    assert ack["ctx"]["long_poll_in_progress"] is True and ack["ctx"]["oldest_poll_age_s"] >= 15       # true in BOTH variants:
    assert ack["ctx"]["polls_in_flight"] >= 1                                                           # the flag alone cannot tell them apart
    assert ack["s"] == (20.0 if serialize else 0.0) and bool(rig.relay.queued_behind_poll) is serialize  # the duration does
    until(lambda: rig.runner._polls == {})                      # every poll that returned was counted out again


# ============================ 4. the REAL client against a LOCAL stub MCP server ===========================
@pytest.fixture
def local_mcp():
    started, release, acked = threading.Event(), threading.Event(), threading.Event()
    mcp = FastMCP("relay-stub")

    @mcp.tool()
    async def endpoint_inbox_next(wait_s: float = 20) -> dict:
        import asyncio
        started.set()
        while not release.is_set():
            await asyncio.sleep(0.005)
        return {"item": None}

    @mcp.tool()
    async def endpoint_inbox_ack(message_id: str) -> dict:
        acked.set()
        return {"ok": True}

    server = uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), host="127.0.0.1", port=0, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    try:
        until(lambda: server.started and server.servers, 15)      # fails the test instead of hanging
    except AssertionError:
        server.should_exit = True
        raise
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}/mcp", started, release, acked
    release.set()
    server.should_exit = True
    th.join(5)


def test_real_client_does_not_serialise_calls_behind_a_long_poll(local_mcp):
    """Evidence about OUR client + the installed SDK + httpx on localhost only; the real Relay service is untested."""
    url, started, release, acked = local_mcp
    client = McpRelayClient(url, "k")
    try:
        assert client._ready.wait(15)
        poll = threading.Thread(target=lambda: client.call("endpoint_inbox_next", {"wait_s": 20}), daemon=True)
        poll.start()
        assert started.wait(10)                                  # the long poll is executing on the server
        assert client.snapshot() == {"running": {"endpoint_inbox_next": 1}, "queued": 0}
        assert client.call("endpoint_inbox_ack", {"message_id": "m1"}) == {"ok": True}    # completes while the poll is blocked
        assert acked.is_set() and poll.is_alive() and not release.is_set()
        info = client.last_call()
        assert set(info) >= {"ready_wait_s", "loop_wait_s", "call_total_s", "client_total_s"}
        release.set()
        poll.join(10)
        assert client.snapshot() == {"running": {}, "queued": 0}
    finally:
        client.close()


def test_real_client_loop_wait_measures_event_loop_queueing(local_mcp, clock):
    url, started, release, acked = local_mcp
    client = McpRelayClient(url, "k")
    try:
        assert client._ready.wait(15)
        gate, info = threading.Event(), []
        client._loop.call_soon_threadsafe(gate.wait)             # block the client's event loop thread
        th = threading.Thread(target=lambda: (client.call("endpoint_inbox_ack", {"message_id": "m1"}), info.append(client.last_call())))
        th.start()
        until(lambda: client.snapshot()["queued"] == 1)          # submitted, but the loop cannot start it
        clock.advance(5)
        gate.set()
        th.join(10)
        assert info[0]["loop_wait_s"] == 5.0
        assert client.snapshot() == {"running": {}, "queued": 0}
    finally:
        client.close()


# ============================ 5. second-review corrections =================================================
def test_stalled_first_reply_that_fails_is_retried_afterwards_and_the_summary_has_both_attempts(tmp_path, clock):
    rig = make(tmp_path, clock)
    entered, gate = threading.Event(), threading.Event()
    rig.relay.hold["endpoint_reply"] = (entered, gate, "fail")      # reply #1 stalls, then fails
    th = threading.Thread(target=rig.runner.process_item, args=(item("m1"),))
    th.start()
    assert entered.wait(10)
    clock.advance(3)
    rig.runner.retry_pending(force=True)                           # skipped: #1 is still in flight
    assert timings(rig) == [] and len(rig.relay.replies) == 0
    gate.set()
    th.join(10)
    assert timings(rig) == []                                      # #1 failed; the message waits for its retry
    rig.runner.retry_pending(force=True)                           # #2 succeeds
    (t,) = timings(rig)
    assert [(r["n"], r["ok"]) for r in sorted(t["replies"], key=lambda r: r["n"])] == [(1, False), (2, True)]
    assert rig.runner._tlines["m1"]["open"] == 0 and len(rig.relay.replies) == 1


def test_event_appended_in_the_flush_window_is_kept_and_delivery_numbers_stay_unique(tmp_path, clock):
    rig = make(tmp_path, clock)
    real_flush = rig.runner._flush

    def racing_flush(mid, **kw):                                   # a redelivery lands between the reply's persist and the summary
        rig.runner._mark(mid, "received", n=rig.runner._seq(mid, "received"), delivery=2)
        return real_flush(mid, **kw)

    rig.runner._flush = racing_flush
    rig.runner.process_item(item("m1"))
    assert [e["n"] for e in rig.runner._tl("m1")["events"] if e["stage"] == "received"] == [1, 2]
    assert rig.runner._seq("m1", "received") == 3


def test_attempt_numbers_continue_after_the_highest_used_and_open_entries_are_not_evicted(tmp_path, clock):
    r = make(tmp_path, clock).runner
    tl = r._tl("m1")
    tl["events"].append({"stage": "reply_start", "n": 7, "proc": r.proc, "mono": 0, "wall": 0})
    tl.pop("seq", None)
    assert r._seq("m1", "reply") == 8                              # not len(events)+1
    r._tlines["busy"] = {"events": [], "open": 1, "flushed": 0}
    for i in range(1100):
        r._tl(f"x{i}")
    assert "busy" in r._tlines and len(r._tlines) <= 1002
    r._open("zz", -1)
    assert r._tl("zz")["open"] == 0                                # never negative


def test_durations_ignore_events_from_a_previous_process(tmp_path, clock):
    rig = make(tmp_path, clock)
    rig.runner.process_item(item("m1", delivery=1))                # process A, monotonic clock around 1,000,000
    clock.t = 50.0                                                 # restart: the monotonic clock begins again
    b = RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: rig.relay)
    b.process_item(item("m1", delivery=2))
    t = timings(rig)[-1]
    assert b.proc != rig.runner.proc and {d["proc"] for d in t["deliveries"]} == {rig.runner.proc, b.proc}
    assert all(a["s"] >= 0 for a in t["acks"] + t["replies"]) and t["total_s"] == 0.0
    assert [a["n"] for a in t["acks"]] == [2] and [d["to_ack_s"] for d in t["deliveries"]] == [None, 0.0]    # only this process's events


def test_concurrency_context_is_taken_after_the_rate_limiter(tmp_path, clock):
    rig = make(tmp_path, clock)

    class SlowLimiter:
        def acquire(self, stop=None):
            clock.advance(7)

    rig.runner.poll_limit = SlowLimiter()
    rig.runner._poll_begin()
    rig.runner.process_item(item("m1"))
    ack = timings(rig)[0]["acks"][0]
    assert ack["ctx"]["limiter_wait_s"] == 7.0 and ack["ctx"]["oldest_poll_age_s"] == 7.0 and ack["ctx"]["long_poll_in_progress"] is True


def test_zoneless_iso_deadline_is_read_as_utc():
    assert relay._deadline_wall({"deadline": "1970-01-12T13:46:45"}) == 1_000_005.0
    assert relay._deadline_wall({"deadline": "1970-01-12T13:46:45Z"}) == 1_000_005.0
    assert relay._deadline_wall({"deadline": "garbage"}) is None


def test_every_successful_resend_is_reported_even_after_the_event_list_is_trimmed(tmp_path, clock):
    rig = make(tmp_path, clock)
    for i in range(1, 61):                                         # 60 re-offers: far more than 200 events, so the list is trimmed
        rig.runner.process_item(item("m1", delivery=i))
    assert len(rig.relay.replies) == 60 and len(timings(rig)) == 60
    assert rig.runner._tlines["m1"]["ok_total"] == 60


def test_failed_resend_does_not_rereport_an_earlier_success_after_restart_or_eviction(tmp_path, clock):
    rig = make(tmp_path, clock)
    rig.runner.process_item(item("m1"))
    assert len(timings(rig)) == 1
    rig.relay.fail_replies = 1
    b = RelayRunner(rig.core, rig.store, rig.cfg, client_factory=lambda: rig.relay)        # restart: history comes from the row
    b.process_item(item("m1", delivery=2))
    assert len(timings(rig)) == 1 and b._tlines["m1"]["flushed"] == 1
    del b._tlines["m1"]                                            # eviction in the same process
    rig.relay.fail_replies = 1
    b.process_item(item("m1", delivery=3))
    assert len(timings(rig)) == 1
    b.process_item(item("m1", delivery=4))                         # a genuinely new success is still reported
    assert len(timings(rig)) == 2


def test_dispatch_start_is_on_the_row_while_dispatch_runs(tmp_path, clock, monkeypatch):
    rig = make(tmp_path, clock)
    seen = []
    real = rig.core.describe
    monkeypatch.setattr(rig.core, "describe", lambda: (seen.append([e["stage"] for e in rig.runner._load_events("m1")]), real())[1])
    rig.runner.process_item(item("m1"))
    assert seen[0][-1] == "dispatch_start"


def test_unreadable_row_on_the_failure_path_does_not_escape(tmp_path, clock, monkeypatch):
    rig = make(tmp_path, clock)
    rig.relay.fail_replies = 1
    flag = {}
    real_row = rig.runner._row
    rig.relay.hooks["endpoint_reply"] = lambda: flag.setdefault("on", True)
    monkeypatch.setattr(rig.runner, "_row", lambda mid: (_ for _ in ()).throw(sqlite3.OperationalError("locked")) if flag else real_row(mid))
    rig.runner.process_item(item("m1"))                             # must not raise
    flag.clear()
    assert rig.row("m1")["state"] == "done" and rig.row("m1")["attempts"] == 1
