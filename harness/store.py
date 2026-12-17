"""SQLite persistence. Reusable: stores opaque ids, strings and JSON, and knows nothing about any product's domain. Its vocabulary is the factory's:
a `request` is one delivery or work item, a `target` what it acts on, a `value` an opaque string the product defines, a `step` one
exactly-once side effect, an `approval` a human decision some work waits for, a `pin` the version that serves a request.

Callers scope keys by run with `scope(run_id, key)` so runs 2 and 3 never see run 1's
dedupe state. Every method takes the lock and commits, so a crash never leaves a half
write; unique constraints make double inserts impossible even without the lock.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

from harness.vtime import parse_virtual

SCHEMA = """
CREATE TABLE IF NOT EXISTS webhook_ids(msg_id TEXT PRIMARY KEY, status INT, body TEXT, done INT DEFAULT 0, at REAL);
CREATE TABLE IF NOT EXISTS requests(request_id TEXT PRIMARY KEY, result TEXT, at REAL);
CREATE TABLE IF NOT EXISTS orders(order_id TEXT PRIMARY KEY, run_id TEXT, kind TEXT, payload TEXT,
  state TEXT DEFAULT 'queued', stage TEXT DEFAULT '', note TEXT DEFAULT '', release TEXT DEFAULT '',
  questions INT DEFAULT 0, at REAL);
CREATE TABLE IF NOT EXISTS steps(key TEXT PRIMARY KEY, request TEXT, target TEXT, action TEXT, value TEXT,
  version TEXT, state TEXT, response TEXT, baseline TEXT, at REAL, updated REAL);
CREATE TABLE IF NOT EXISTS version_schedule(id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT UNIQUE,
  run_id TEXT DEFAULT '', effective_from TEXT, version TEXT, params TEXT);
CREATE TABLE IF NOT EXISTS pins(request TEXT PRIMARY KEY, version TEXT, opened TEXT, state TEXT DEFAULT '', data TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS approvals(approval_id TEXT PRIMARY KEY, request TEXT, target TEXT, action TEXT,
  value TEXT, version TEXT, decision TEXT, extra TEXT DEFAULT '{}', decided_value TEXT);
CREATE TABLE IF NOT EXISTS orphans(approval_id TEXT PRIMARY KEY, decision TEXT, value TEXT);
CREATE TABLE IF NOT EXISTS events(kind TEXT, event_id TEXT, PRIMARY KEY(kind, event_id));
CREATE TABLE IF NOT EXISTS webhook_events(msg_id TEXT PRIMARY KEY, body TEXT, processed INT DEFAULT 0, at REAL);
CREATE TABLE IF NOT EXISTS diagnostics(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, payload TEXT, at REAL);
CREATE TABLE IF NOT EXISTS ops(op_key TEXT PRIMARY KEY, run TEXT, subject TEXT, target TEXT, action TEXT,
  request TEXT, state TEXT, at REAL);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


def scope(run_id: str, key: str) -> str:
    """Injective: the run id's length is part of the key, so no pair of (run, key) can collide whatever characters they hold."""
    return f"{len(run_id)}.{run_id}.{key}"


def prefix_match(col: str, prefix: str):
    """SQL fragment and params for 'col starts with prefix' without LIKE wildcards ('_' and '%' are ordinary characters)."""
    return f"substr({col},1,?)=?", (len(prefix), prefix)


class Store:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self._migrate()
        self.db.executescript(SCHEMA)

    # Databases made before the vocabulary was made product-neutral: (table, old column, new column); tables are renamed first. Runs before SCHEMA.
    RENAMED_TABLES = (("tickets", "pins"), ("policy_schedule", "version_schedule"))   # legacy-names
    RENAMED_COLUMNS = (("steps", "refunded_before", "baseline"), ("steps", "ticket", "request"), ("steps", "line", "target"), ("steps", "amount", "value"),   # legacy-names
                       ("pins", "ticket", "request"), ("approvals", "ticket", "request"), ("approvals", "line", "target"), ("approvals", "amount", "value"),   # legacy-names
                       ("approvals", "decided_amount", "decided_value"), ("orphans", "amount", "value"), ("ops", "order_id", "subject"),   # legacy-names
                       ("ops", "line_id", "target"), ("ops", "ticket", "request"))   # legacy-names

    def _migrate(self):
        tables = lambda: {r["name"] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for old, new in self.RENAMED_TABLES:
            if old in tables() and new not in tables():
                self.db.execute(f"ALTER TABLE {old} RENAME TO {new}")
        for table, old, new in self.RENAMED_COLUMNS:
            if table in tables():
                cols = {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}
                if old in cols and new not in cols:
                    self.db.execute(f"ALTER TABLE {table} RENAME COLUMN {old} TO {new}")

    # -- helpers --------------------------------------------------------------------------
    def _one(self, sql, args=()):
        return self.db.execute(sql, args).fetchone()

    def query(self, sql, args=()) -> list:
        """A read for callers outside the store: the shared connection is not safe for two threads at once, so it takes the lock."""
        with self._lock:
            return self.db.execute(sql, args).fetchall()

    def _insert_ignore(self, sql, args) -> bool:
        return self.db.execute(sql, args).rowcount == 1

    # -- webhook ids (MCP side) -----------------------------------------------------------
    def claim_webhook(self, msg_id, stale_before=None):
        """stale_before: an in-progress claim older than this (a previous process died) is reclaimed."""
        with self._lock:
            if self._insert_ignore("INSERT OR IGNORE INTO webhook_ids(msg_id, at) VALUES(?,?)", (msg_id, time.time())):
                return ("new", None)
            r = self._one("SELECT * FROM webhook_ids WHERE msg_id=?", (msg_id,))
            if r["done"]:
                return ("done", (r["status"], r["body"]))
            if stale_before is not None and r["at"] < stale_before:
                self.db.execute("UPDATE webhook_ids SET at=? WHERE msg_id=?", (time.time(), msg_id))
                return ("new", None)
            return ("in_progress", None)

    def finish_webhook(self, msg_id, status, body):
        with self._lock:
            self.db.execute("UPDATE webhook_ids SET status=?, body=?, done=1 WHERE msg_id=?", (status, body, msg_id))

    # -- webhook events (world side): id + raw event in one statement ---------------------
    def accept_webhook_event(self, msg_id, body):
        with self._lock:
            return "new" if self._insert_ignore(
                "INSERT OR IGNORE INTO webhook_events(msg_id, body, at) VALUES(?,?,?)", (msg_id, body, time.time())) else "seen"

    def unprocessed_events(self):
        with self._lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM webhook_events WHERE processed=0 ORDER BY at")]

    def mark_event_processed(self, msg_id):
        with self._lock:
            self.db.execute("UPDATE webhook_events SET processed=1 WHERE msg_id=?", (msg_id,))

    # -- request cache --------------------------------------------------------------------
    def begin_request(self, request_id, reclaim_stale=False):
        with self._lock:
            if self._insert_ignore("INSERT OR IGNORE INTO requests(request_id, at) VALUES(?,?)", (request_id, time.time())):
                return ("new", None)
            r = self._one("SELECT result FROM requests WHERE request_id=?", (request_id,))
            if r["result"] is not None:
                return ("done", r["result"])
            if reclaim_stale:
                self.db.execute("UPDATE requests SET at=? WHERE request_id=?", (time.time(), request_id))
                return ("new", None)
            return ("in_flight", None)

    def finish_request(self, request_id, result):
        with self._lock:
            self.db.execute("UPDATE requests SET result=? WHERE request_id=?", (result, request_id))

    # -- orders ---------------------------------------------------------------------------
    def create_order(self, order_id, run_id, kind, payload) -> bool:
        with self._lock:
            return self._insert_ignore(
                "INSERT OR IGNORE INTO orders(order_id, run_id, kind, payload, at) VALUES(?,?,?,?,?)",
                (order_id, run_id, kind, json.dumps(payload), time.time()))

    def supersede_order(self, order_id) -> str | None:
        """An order id that a NEW run reuses: move the earlier run's order (and what is keyed by its id) aside under `<id>@<run>`, so the new
        order is created for real instead of being ignored. Returns the earlier run's id, or None when there was nothing to move."""
        with self._lock:
            r = self._one("SELECT run_id FROM orders WHERE order_id=?", (order_id,))
            if not r:
                return None
            old = r["run_id"]
            new = f"{order_id}@{old}"
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.db.execute("UPDATE orders SET order_id=? WHERE order_id=?", (new, order_id))
                self.db.execute("UPDATE version_schedule SET order_id=? WHERE order_id=?", (new, order_id))
                for prefix in ("order_product:", "synthetic_order:"):
                    self.db.execute("UPDATE OR REPLACE kv SET k=? WHERE k=?", (prefix + new, prefix + order_id))
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            return old

    def get_order(self, order_id):
        with self._lock:
            r = self._one("SELECT * FROM orders WHERE order_id=?", (order_id,))
            if not r:
                return None
            d = dict(r); d["payload"] = json.loads(d["payload"]); return d

    def set_order_state(self, order_id, state, stage="", note="", release=None, run_id=None) -> bool:
        """With run_id, only that run's order is updated: a thread of a superseded run can no longer write to the order that replaced it.
        Returns whether a row was updated."""
        with self._lock:
            return self.db.execute(
                "UPDATE orders SET state=?, stage=?, note=?, release=COALESCE(?, release) WHERE order_id=? AND (? IS NULL OR run_id=?)",
                (state, stage, note, release, order_id, run_id, run_id)).rowcount == 1

    def take_question(self, order_id, limit=60) -> bool:
        with self._lock:
            return self.db.execute("UPDATE orders SET questions=questions+1 WHERE order_id=? AND questions<?",
                                   (order_id, limit)).rowcount == 1

    # -- steps: one exactly-once side effect per key ----------------------------------------------------------------------
    def begin_step(self, key, request, target, action, value, version, baseline=None):
        with self._lock:
            now = time.time()
            created = self._insert_ignore(
                "INSERT OR IGNORE INTO steps(key,request,target,action,value,version,state,baseline,at,updated)"
                " VALUES(?,?,?,?,?,?, 'INTENT', ?,?,?)",
                (key, request, target, action, value, version, baseline, now, now))
            return dict(self._one("SELECT * FROM steps WHERE key=?", (key,))), created

    def get_step(self, key):
        with self._lock:
            r = self._one("SELECT * FROM steps WHERE key=?", (key,))
            return dict(r) if r else None

    def mark_step(self, key, state, response=None):
        with self._lock:
            self.db.execute("UPDATE steps SET state=?, response=COALESCE(?, response), updated=? "
                            "WHERE key=? AND state NOT IN ('DONE','FAILED')", (state, response, time.time(), key))

    def flag_step(self, key, state="NEEDS_REVIEW"):
        """Force a state even on a finished step: used when the world later reports that a settled step failed."""
        with self._lock:
            self.db.execute("UPDATE steps SET state=?, updated=? WHERE key=?", (state, time.time(), key))

    def stuck_steps(self):
        with self._lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM steps WHERE state IN ('INTENT','SENT')")]

    # -- operations: one holder per (subject, target, action family), whatever the request ------
    def claim_op(self, op_key, run, subject, target, action, request) -> tuple[str, str]:
        """Claim the operation for `request`. Returns (holder request, state); the holder is `request` itself on a fresh or repeated claim."""
        with self._lock:
            self._insert_ignore("INSERT OR IGNORE INTO ops(op_key,run,subject,target,action,request,state,at) VALUES(?,?,?,?,?,?, 'active', ?)",
                                (op_key, run, subject, target, action, request, time.time()))
            r = self._one("SELECT request, state FROM ops WHERE op_key=?", (op_key,))
            return r["request"], r["state"]

    def finish_op(self, op_key, state="done"):
        with self._lock:
            self.db.execute("UPDATE ops SET state=? WHERE op_key=?", (state, op_key))

    # -- version schedule: which internal version serves a request, by the scenario clock ------------------------------------------------------------------
    def add_version_change(self, effective_from, version, params, order_id=None, run_id="") -> bool:
        with self._lock:
            return self._insert_ignore(
                "INSERT OR IGNORE INTO version_schedule(order_id, run_id, effective_from, version, params) VALUES(?,?,?,?,?)",
                (order_id, run_id, effective_from, version, json.dumps(params)))

    def update_version_params(self, order_id, params) -> bool:
        with self._lock:
            return self.db.execute("UPDATE version_schedule SET params=? WHERE order_id=?", (json.dumps(params), order_id)).rowcount == 1

    def version_for(self, virtual_time, run_id="") -> str:
        t = parse_virtual(virtual_time)
        with self._lock:
            rows = [dict(r) for r in self.db.execute("SELECT * FROM version_schedule WHERE run_id=?", (run_id,))]
        best, best_t = "1", None
        for r in rows:
            et = parse_virtual(r["effective_from"])
            if et <= t and (best_t is None or et >= best_t):
                best, best_t = r["version"], et
        return best

    def version_params(self, version, run_id=""):
        with self._lock:
            r = self._one("SELECT params FROM version_schedule WHERE version=? AND run_id=? ORDER BY id DESC", (version, run_id))
            return json.loads(r["params"]) if r else None

    # -- pin: a request keeps the version that first served it -----------------------------------------------------------------------
    def pin_request(self, request, version, opened) -> str:
        with self._lock:
            self._insert_ignore("INSERT OR IGNORE INTO pins(request, version, opened) VALUES(?,?,?)", (request, version, opened))
            return self._one("SELECT version FROM pins WHERE request=?", (request,))["version"]

    def set_pin_version(self, request, version):
        with self._lock:
            self.db.execute("UPDATE pins SET version=? WHERE request=?", (version, request))

    def get_pin(self, request):
        with self._lock:
            r = self._one("SELECT * FROM pins WHERE request=?", (request,))
            if not r:
                return None
            d = dict(r); d["data"] = json.loads(d["data"]); return d

    def update_pin(self, request, state=None, data=None):
        with self._lock:
            if state is not None:
                self.db.execute("UPDATE pins SET state=? WHERE request=?", (state, request))
            if data is not None:
                self.db.execute("UPDATE pins SET data=? WHERE request=?", (json.dumps(data), request))

    # -- approvals ------------------------------------------------------------------------
    def record_approval(self, approval_id, request, target, action, value, version, extra=None):
        with self._lock:
            self._insert_ignore("INSERT OR IGNORE INTO approvals(approval_id,request,target,action,value,version,extra) VALUES(?,?,?,?,?,?,?)",
                                (approval_id, request, target, action, value, version, json.dumps(extra or {})))

    def get_approval(self, approval_id):
        with self._lock:
            r = self._one("SELECT * FROM approvals WHERE approval_id=?", (approval_id,))
            if not r:
                return None
            d = dict(r); d["extra"] = json.loads(d["extra"] or "{}"); return d

    def approvals_for_request(self, request):
        with self._lock:
            rows = self.db.execute("SELECT approval_id, target, action, decision FROM approvals WHERE request=?", (request,)).fetchall()
            return [dict(r) for r in rows]

    def approvals_undecided(self, prefix):
        frag, params = prefix_match("approval_id", prefix)
        with self._lock:
            rows = self.db.execute(f"SELECT approval_id, request, value, extra FROM approvals WHERE {frag} AND decision IS NULL", params).fetchall()
            return [{**dict(r), "extra": json.loads(r["extra"] or "{}")} for r in rows]

    def approvals_with_decision(self, prefix):
        frag, params = prefix_match("approval_id", prefix)
        with self._lock:
            rows = self.db.execute(f"SELECT approval_id, request, decision, decided_value FROM approvals WHERE {frag} "
                                   "AND decision IS NOT NULL", params).fetchall()
            return [dict(r) for r in rows]

    def claim_approval_decision(self, approval_id, decision, value=None) -> str:
        with self._lock:
            a = self._one("SELECT * FROM approvals WHERE approval_id=?", (approval_id,))
            if a is None:
                first = self._one("SELECT decision, value FROM orphans WHERE approval_id=?", (approval_id,))
                if first and (first["decision"], first["value"]) != (decision, value):    # first decision wins
                    self.diag("approval.orphan_conflict", {"approval": approval_id, "kept": [first["decision"], first["value"]],
                                                           "ignored": [decision, value]})
                self.db.execute("INSERT OR IGNORE INTO orphans(approval_id, decision, value) VALUES(?,?,?)", (approval_id, decision, value))
                return "orphan"
            if a["decision"] is None:
                self.db.execute("UPDATE approvals SET decision=?, decided_value=? WHERE approval_id=?", (decision, value, approval_id))
                return "execute"
            return "duplicate" if a["decision"] == decision else "conflict"

    def pop_orphan_decision(self, approval_id):
        """(decision, value) of a decision that arrived before we recorded the approval, or None."""
        with self._lock:
            r = self._one("SELECT decision, value FROM orphans WHERE approval_id=?", (approval_id,))
            if r:
                self.db.execute("DELETE FROM orphans WHERE approval_id=?", (approval_id,))
            return (r["decision"], r["value"]) if r else None

    def claim_event(self, kind, event_id) -> bool:
        with self._lock:
            return self._insert_ignore("INSERT OR IGNORE INTO events(kind,event_id) VALUES(?,?)", (kind, event_id))

    # -- diagnostics and kv ---------------------------------------------------------------
    def diag(self, kind, payload):
        with self._lock:
            self.db.execute("INSERT INTO diagnostics(kind,payload,at) VALUES(?,?,?)", (kind, json.dumps(payload, default=str), time.time()))

    def diags(self, kind):
        with self._lock:
            return [json.loads(r["payload"]) for r in self.db.execute("SELECT payload FROM diagnostics WHERE kind=? ORDER BY id", (kind,))]

    def kv_get(self, k, default=None):
        with self._lock:
            r = self._one("SELECT v FROM kv WHERE k=?", (k,))
            return json.loads(r["v"]) if r else default

    def kv_set(self, k, v):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (k, json.dumps(v)))
