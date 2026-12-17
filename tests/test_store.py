import threading

import pytest

from harness.store import Store


@pytest.fixture
def db(tmp_path):
    return Store(str(tmp_path / "h.db"))


# ---- webhook-id dedupe (AUTH-3) ---------------------------------------------------------
def test_webhook_id_first_claim_wins_and_response_is_replayed(db):
    assert db.claim_webhook("w1") == ("new", None)
    assert db.claim_webhook("w1") == ("in_progress", None)
    db.finish_webhook("w1", 200, '{"ok":1}')
    assert db.claim_webhook("w1") == ("done", (200, '{"ok":1}'))


def test_webhook_claim_is_atomic_across_threads(db):
    results = []
    def go():
        results.append(db.claim_webhook("w2")[0])
    ts = [threading.Thread(target=go) for _ in range(20)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert results.count("new") == 1


# ---- request cache (IDEM-1, FD-5) -------------------------------------------------------
def test_request_cache_states(db):
    assert db.begin_request("r1") == ("new", None)
    assert db.begin_request("r1") == ("in_flight", None)
    db.finish_request("r1", '{"status":"handled"}')
    assert db.begin_request("r1") == ("done", '{"status":"handled"}')


def test_request_cache_survives_restart(tmp_path):
    p = str(tmp_path / "h.db")
    s1 = Store(p); s1.begin_request("r1"); s1.finish_request("r1", "X")
    assert Store(p).begin_request("r1") == ("done", "X")


def test_unfinished_request_after_restart_is_reclaimable(tmp_path):
    p = str(tmp_path / "h.db")
    s1 = Store(p); s1.begin_request("r9")          # crash before finish
    s2 = Store(p)
    assert s2.begin_request("r9", reclaim_stale=True) == ("new", None)


# ---- orders -----------------------------------------------------------------------------
def test_order_is_created_once(db):
    assert db.create_order("o1", "run1", "new_product", {"x": 1}) is True
    assert db.create_order("o1", "run1", "new_product", {"x": 2}) is False
    assert db.get_order("o1")["payload"] == {"x": 1}
    db.set_order_state("o1", "building", stage="build", note="n", release="1.0.0")
    o = db.get_order("o1")
    assert (o["state"], o["stage"], o["release"]) == ("building", "build", "1.0.0")


def test_question_counter_survives_restart_and_caps_at_60(tmp_path):
    p = str(tmp_path / "h.db")
    s = Store(p); s.create_order("o1", "r", "new_product", {})
    for _ in range(60):
        assert s.take_question("o1")
    assert not s.take_question("o1")
    assert not Store(p).take_question("o1")


# ---- steps ------------------------------------------------------------
def test_step_unique_by_key_and_state_machine(db):
    row, created = db.begin_step("k1", request="T1", target="L1", action="refund", value="172.00", version="1")
    assert created and row["state"] == "INTENT"
    row2, created2 = db.begin_step("k1", request="T1", target="L1", action="refund", value="172.00", version="1")
    assert not created2 and row2["state"] == "INTENT"
    db.mark_step("k1", "SENT"); db.mark_step("k1", "DONE", response="ok")
    assert db.get_step("k1")["state"] == "DONE"
    assert db.stuck_steps() == []


def test_stuck_steps_listed_and_done_is_final(db):
    db.begin_step("a", request="T", target="L", action="refund", value="1", version="1")
    db.begin_step("b", request="T", target="L", action="credit", value="1", version="1")
    db.mark_step("b", "SENT")
    db.begin_step("c", request="T", target="L", action="exchange", value="1", version="1"); db.mark_step("c", "DONE")
    assert {s["key"] for s in db.stuck_steps()} == {"a", "b"}
    db.mark_step("c", "SENT")   # must not regress a finished step
    assert db.get_step("c")["state"] == "DONE"


def test_concurrent_begin_step_creates_exactly_one(db):
    created = []
    def go():
        created.append(db.begin_step("kk", request="T", target="L", action="refund", value="1", version="1")[1])
    ts = [threading.Thread(target=go) for _ in range(20)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert created.count(True) == 1


# ---- version schedule (CHG-1/2) ----------------------------------------------------------
def test_version_by_virtual_time(db):
    assert db.version_for("2025-12-14T12:00:00Z") == "1"
    db.add_version_change("2025-12-14T10:00:00Z", "2", {"year": 2025})
    assert db.version_for("2025-12-14T09:59:59Z") == "1"
    assert db.version_for("2025-12-14T10:00:00Z") == "2"
    assert db.version_for("2025-12-15T00:00:00Z") == "2"
    assert db.version_params("2")["year"] == 2025


def test_version_change_is_idempotent_for_same_order(db):
    assert db.add_version_change("2025-12-14T10:00:00Z", "2", {"year": 2025}, order_id="c1") is True
    assert db.add_version_change("2025-12-14T10:00:00Z", "2", {"year": 2025}, order_id="c1") is False


# ---- request pin (DEL-1, APPR-6) ---------------------------------------------------------
def test_request_version_pin_first_write_wins(db):
    assert db.pin_request("T1", "1", "2025-12-14T09:00:00Z") == "1"
    assert db.pin_request("T1", "2", "2025-12-14T11:00:00Z") == "1"


# ---- approvals and orphans (APPR-2/3) ---------------------------------------------------
def test_approval_record_and_single_execution_claim(db):
    db.record_approval("A1", request="T1", target="L1", action="refund", value="412.00", version="1")
    assert db.get_approval("A1")["value"] == "412.00"
    assert db.claim_approval_decision("A1", "approved") == "execute"
    assert db.claim_approval_decision("A1", "approved") == "duplicate"
    assert db.claim_approval_decision("A1", "rejected") == "conflict"


def test_event_dedupe_on_event_ids(db):
    assert db.claim_event("approval.decided", "A1") is True
    assert db.claim_event("approval.decided", "A1") is False


def test_orphan_decision_kept_until_approval_recorded(db):
    assert db.claim_approval_decision("A9", "approved") == "orphan"
    db.record_approval("A9", request="T9", target="L", action="refund", value="1", version="1")
    assert db.pop_orphan_decision("A9") == ("approved", None)
    assert db.pop_orphan_decision("A9") is None


def test_diagnostics_are_stored(db):
    db.diag("payload.unknown", {"a": 1})
    assert db.diags("payload.unknown") == [{"a": 1}]


# ---- durable webhook events (AUTH-3 / APPR-1) --------------------------------------------
def test_webhook_event_stored_atomically_with_id_and_replayable(tmp_path):
    p = str(tmp_path / "h.db")
    s = Store(p)
    assert s.accept_webhook_event("w1", '{"type":"approval.decided"}') == "new"
    assert s.accept_webhook_event("w1", '{"type":"approval.decided"}') == "seen"
    # crash before processing: a new process still sees it as unprocessed
    pending = Store(p).unprocessed_events()
    assert [e["msg_id"] for e in pending] == ["w1"]
    s2 = Store(p); s2.mark_event_processed("w1")
    assert Store(p).unprocessed_events() == []


def test_run_scope_helper_separates_runs():
    from harness.store import scope
    assert scope("run1", "T1") != scope("run2", "T1")
    assert scope("run1", "T1") == scope("run1", "T1")


def test_a_database_made_before_the_baseline_column_rename_is_migrated(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE steps(key TEXT PRIMARY KEY, ticket TEXT, line TEXT, action TEXT, amount TEXT, version TEXT, state TEXT, "
                "response TEXT, refunded_before TEXT, at REAL, updated REAL)")
    con.execute("INSERT INTO steps(key,ticket,line,action,amount,version,state,refunded_before) VALUES('k0','T','L','a','1','1','DONE','5')")
    con.commit(); con.close()
    db = Store(path)
    assert db.get_step("k0")["baseline"] == "5"                       # existing rows keep their value
    row, created = db.begin_step("k1", request="T", target="L", action="a", value="1", version="1", baseline="7")
    assert created and row["baseline"] == "7"
    Store(path)                                                       # opening an already-migrated database is harmless


def test_claim_op_is_exclusive_but_idempotent_for_the_holder(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    assert st.claim_op("k", "run1", "O", "L", "effect", "T1") == ("T1", "active")
    assert st.claim_op("k", "run1", "O", "L", "effect", "T1") == ("T1", "active")
    assert st.claim_op("k", "run1", "O", "L", "effect", "T2")[0] == "T1"
    st.finish_op("k")
    assert st.claim_op("k", "run1", "O", "L", "effect", "T2") == ("T1", "done")


def test_query_is_safe_when_two_threads_read_the_shared_connection_at_once(db):
    """Unlocked, two threads on the one connection got None for a row that exists, or 'API misuse' (a webhook skipped in CI)."""
    db.accept_webhook_event("m1", "{}")
    bad = []
    def go():
        for _ in range(5000):
            try:
                if not db.query("SELECT body FROM webhook_events WHERE msg_id=?", ("m1",)):
                    bad.append("none")
            except Exception as e:
                bad.append(repr(e))
    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert bad == []
