"""SQLite persistence. Reusable: stores opaque ids, strings and JSON, and knows nothing about any product's domain. Its vocabulary is the factory's:
a `request` is one delivery or work item, a `target` what it acts on, a `value` an opaque string the product defines, a `step` one
exactly-once side effect, an `approval` a human decision some work waits for, a `pin` the version that serves a request.

Callers scope keys by run with `scope(run_id, key)` so runs 2 and 3 never see run 1's
dedupe state. Every method takes the lock and commits, so a crash never leaves a half
write; unique constraints make double inserts impossible even without the lock.
"""
from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from decimal import Decimal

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
CREATE TABLE IF NOT EXISTS escalation_state(
  id INT PRIMARY KEY CHECK(id = 1),
  blocked INT NOT NULL DEFAULT 0,
  blocked_reason TEXT DEFAULT '',
  blocked_at REAL,
  updated_at REAL
);
CREATE TABLE IF NOT EXISTS escalation_reservations(
  reservation_id TEXT PRIMARY KEY,
  tier TEXT NOT NULL,
  run_id TEXT DEFAULT '',
  model TEXT DEFAULT '',
  reserved_micro INT NOT NULL,
  reported_micro INT,
  charged_micro INT NOT NULL,
  status TEXT NOT NULL,
  note TEXT DEFAULT '',
  created_at REAL NOT NULL,
  settled_at REAL
);
CREATE TABLE IF NOT EXISTS escalation_ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event TEXT NOT NULL,
  reservation_id TEXT,
  tier TEXT,
  run_id TEXT,
  model TEXT,
  reserved_micro INT,
  reported_micro INT,
  charged_micro INT,
  remaining_micro INT,
  reason TEXT DEFAULT '',
  detail TEXT DEFAULT '',
  at REAL NOT NULL
);
"""

MICRO_USD = 1_000_000
LEGACY_SPEND_KEY = "escalate:spent_usd"


def _to_micro_ceil(usd) -> int:
    return int(math.ceil(Decimal(str(usd)) * MICRO_USD))


def _to_micro_floor(usd) -> int:
    return int(math.floor(Decimal(str(usd)) * MICRO_USD))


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
        self.db.execute("PRAGMA busy_timeout=5000")
        for attempt in range(20):
            try:
                mode = self.db.execute("PRAGMA journal_mode").fetchone()
                if not mode or str(mode[0]).lower() != "wal":
                    self.db.execute("PRAGMA journal_mode=WAL")
                self._migrate()
                self.db.executescript(SCHEMA)
                break
            except sqlite3.OperationalError as e:
                if "locked" not in str(e).lower() and "busy" not in str(e).lower() or attempt == 19:
                    raise
                time.sleep(0.02 * (attempt + 1))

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
        if "escalation_ledger" in tables():
            cols = {r["name"] for r in self.db.execute("PRAGMA table_info(escalation_ledger)")}
            if "remaining_micro" not in cols:
                self.db.execute("ALTER TABLE escalation_ledger ADD COLUMN remaining_micro INT")
            if "reason" not in cols:
                self.db.execute("ALTER TABLE escalation_ledger ADD COLUMN reason TEXT DEFAULT ''")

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

    # -- escalation spend ledger (cross-process atomic via BEGIN IMMEDIATE) ----------------
    def _esc_spent_by_tier_locked(self) -> dict[str, int]:
        totals: dict[str, int] = {}
        for r in self.db.execute("SELECT tier, COALESCE(SUM(charged_micro), 0) AS total FROM escalation_reservations GROUP BY tier"):
            totals[r["tier"]] = int(r["total"])
        row = self._one("SELECT v FROM kv WHERE k=?", (LEGACY_SPEND_KEY,))
        if row:
            try:
                legacy = json.loads(row["v"]) or {}
                if isinstance(legacy, dict):
                    for tier, amt in legacy.items():
                        if isinstance(amt, (int, float)) and not isinstance(amt, bool) and math.isfinite(amt) and amt > 0:
                            totals[tier] = max(totals.get(tier, 0), _to_micro_ceil(amt))
            except (TypeError, ValueError):
                pass
        return totals

    def _esc_sync_kv_locked(self, totals: dict[str, int]):
        out = {t: round(m / MICRO_USD, 6) for t, m in totals.items() if m > 0}
        self.db.execute("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (LEGACY_SPEND_KEY, json.dumps(out)))

    def _esc_audit_locked(self, event: str, reservation_id: str | None = None, tier: str | None = None, run_id: str = "",
                          model: str = "", reserved_micro: int | None = None, reported_micro: int | None = None,
                          charged_micro: int | None = None, detail: str = "",
                          remaining_micro: int | None = None, reason: str = ""):
        self.db.execute(
            "INSERT INTO escalation_ledger(event, reservation_id, tier, run_id, model, reserved_micro, reported_micro, charged_micro, remaining_micro, reason, detail, at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (event, reservation_id, tier, run_id, model, reserved_micro, reported_micro, charged_micro,
             remaining_micro, reason[:200], detail[:500], time.time()),
        )

    def _esc_blocked_locked(self) -> tuple[bool, str]:
        r = self._one("SELECT blocked, blocked_reason FROM escalation_state WHERE id=1")
        if r and r["blocked"]:
            return True, r["blocked_reason"] or "budget_discrepancy"
        return False, ""

    def escalation_blocked(self) -> tuple[bool, str]:
        with self._lock:
            return self._esc_blocked_locked()

    def escalation_remaining_micro(self, tier: str, cap_micro: int, ceiling_micro: int) -> int:
        with self._lock:
            totals = self._esc_spent_by_tier_locked()
            tier_spent = totals.get(tier, 0)
            total_spent = sum(totals.values())
            return max(0, min(cap_micro - tier_spent, ceiling_micro - total_spent))

    def escalation_reserve(self, reservation_id: str, tier: str, usd: float, cap_micro: int, ceiling_micro: int,
                           run_id: str = "", model: str = "") -> tuple[str, str, int]:
        if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not math.isfinite(usd) or usd < 0:
            return ("invalid_amount", f"invalid reservation amount: {usd!r}", 0)
        req_micro = _to_micro_ceil(usd)
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                blocked, breason = self._esc_blocked_locked()
                totals = self._esc_spent_by_tier_locked()
                rem = max(0, min(cap_micro - totals.get(tier, 0), ceiling_micro - sum(totals.values())))
                if blocked:
                    self._esc_audit_locked("reserve_blocked", reservation_id, tier, run_id, model, req_micro, None, 0, breason,
                                           remaining_micro=rem, reason="budget_reconciliation_required")
                    self.db.execute("COMMIT")
                    return ("blocked", breason, rem)
                existing = self._one("SELECT status FROM escalation_reservations WHERE reservation_id=?", (reservation_id,))
                if existing:
                    self._esc_audit_locked("reserve_duplicate", reservation_id, tier, run_id, model, req_micro, None, 0, existing["status"],
                                           remaining_micro=rem, reason="budget_duplicate")
                    self.db.execute("COMMIT")
                    return ("duplicate", existing["status"], rem)
                if req_micro > rem:
                    self._esc_audit_locked("reserve_refused", reservation_id, tier, run_id, model, req_micro, None, 0,
                                           f"requested={req_micro} remaining={rem}", remaining_micro=rem, reason="budget_usd")
                    self.db.execute("COMMIT")
                    return ("insufficient", f"requested {req_micro / MICRO_USD:.6f} > remaining {rem / MICRO_USD:.6f}", rem)
                now = time.time()
                self.db.execute(
                    "INSERT INTO escalation_reservations(reservation_id, tier, run_id, model, reserved_micro, reported_micro, charged_micro, status, note, created_at)"
                    " VALUES(?,?,?,?,?,NULL,?,'reserved','',?)",
                    (reservation_id, tier, run_id, model, req_micro, req_micro, now),
                )
                totals[tier] = totals.get(tier, 0) + req_micro
                self._esc_sync_kv_locked(totals)
                new_rem = max(0, min(cap_micro - totals[tier], ceiling_micro - sum(totals.values())))
                self._esc_audit_locked("reserve", reservation_id, tier, run_id, model, req_micro, None, req_micro,
                                       remaining_micro=new_rem, reason="reserved")
                self.db.execute("COMMIT")
                return ("ok", reservation_id, new_rem)
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise

    @staticmethod
    def _esc_remaining_locked(totals: dict[str, int], tier: str, cap_micro: int | None, ceiling_micro: int | None) -> int:
        if cap_micro is None or ceiling_micro is None:
            return 0
        return max(0, min(cap_micro - totals.get(tier, 0), ceiling_micro - sum(totals.values())))

    def escalation_settle(self, reservation_id: str | None, tier: str, reserved_usd: float, reported,
                          run_id: str = "", model: str = "", cap_micro: int | None = None,
                          ceiling_micro: int | None = None) -> tuple[str, int, str]:
        now = time.time()
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                if reservation_id is not None:
                    row = self._one("SELECT * FROM escalation_reservations WHERE reservation_id=?", (reservation_id,))
                else:
                    row = self._one("SELECT * FROM escalation_reservations WHERE tier=? AND status='reserved' ORDER BY created_at DESC LIMIT 1", (tier,))
                if row is not None and row["status"] != "reserved":
                    self.db.execute("COMMIT")
                    return ("already_settled", int(row["charged_micro"]), row["status"])
                res_id = row["reservation_id"] if row is not None else (reservation_id or f"direct-{int(now * 1000)}")
                res_micro = int(row["reserved_micro"]) if row is not None else _to_micro_ceil(reserved_usd)
                totals = self._esc_spent_by_tier_locked()
                if reported is None:
                    if row is not None:
                        self.db.execute(
                            "UPDATE escalation_reservations SET status='unsettled_kept', note='no_reported_cost', settled_at=? WHERE reservation_id=?",
                            (now, res_id),
                        )
                    self._esc_audit_locked("settle_unknown_kept", res_id, tier, run_id, model, res_micro, None, res_micro,
                                           "no reported cost; reservation kept",
                                           remaining_micro=self._esc_remaining_locked(totals, tier, cap_micro, ceiling_micro),
                                           reason="no_reported_cost")
                    self.db.execute("COMMIT")
                    return ("ok", res_micro, "unsettled_kept")
                if isinstance(reported, bool) or not isinstance(reported, (int, float)) or not math.isfinite(reported) or reported < 0:
                    detail = f"invalid_reported_cost:{reported!r}"
                    if row is not None:
                        self.db.execute(
                            "UPDATE escalation_reservations SET status='discrepancy', note=?, settled_at=? WHERE reservation_id=?",
                            (detail, now, res_id),
                        )
                    else:
                        self.db.execute(
                            "INSERT OR REPLACE INTO escalation_reservations(reservation_id, tier, run_id, model, reserved_micro, reported_micro, charged_micro, status, note, created_at, settled_at)"
                            " VALUES(?,?,?,?,?,NULL,?,'discrepancy',?,?,?)",
                            (res_id, tier, run_id, model, res_micro, res_micro, detail, now, now),
                        )
                    self.db.execute(
                        "INSERT OR REPLACE INTO escalation_state(id, blocked, blocked_reason, blocked_at, updated_at) VALUES(1,1,?,?,?)",
                        (detail, now, now),
                    )
                    self._esc_audit_locked("discrepancy", res_id, tier, run_id, model, res_micro, None, res_micro, detail,
                                           remaining_micro=self._esc_remaining_locked(totals, tier, cap_micro, ceiling_micro),
                                           reason="invalid_reported_cost")
                    self.db.execute("COMMIT")
                    return ("discrepancy", res_micro, detail)
                rep_micro = _to_micro_ceil(reported)
                if rep_micro > res_micro:
                    detail = f"cost_overrun: reserved {res_micro / MICRO_USD:.6f}, reported {rep_micro / MICRO_USD:.6f}"
                    if row is not None:
                        self.db.execute(
                            "UPDATE escalation_reservations SET reported_micro=?, charged_micro=?, status='discrepancy', note=?, settled_at=? WHERE reservation_id=?",
                            (rep_micro, rep_micro, detail, now, res_id),
                        )
                    else:
                        self.db.execute(
                            "INSERT OR REPLACE INTO escalation_reservations(reservation_id, tier, run_id, model, reserved_micro, reported_micro, charged_micro, status, note, created_at, settled_at)"
                            " VALUES(?,?,?,?,?,?,?,'discrepancy',?,?,?)",
                            (res_id, tier, run_id, model, res_micro, rep_micro, rep_micro, detail, now, now),
                        )
                    res_sum = self.db.execute(
                        "SELECT COALESCE(SUM(charged_micro), 0) AS total FROM escalation_reservations WHERE tier=?", (tier,)
                    ).fetchone()["total"]
                    totals[tier] = max(int(res_sum), totals.get(tier, 0) + (rep_micro - res_micro))
                    self._esc_sync_kv_locked(totals)
                    self.db.execute(
                        "INSERT OR REPLACE INTO escalation_state(id, blocked, blocked_reason, blocked_at, updated_at) VALUES(1,1,?,?,?)",
                        (detail, now, now),
                    )
                    self._esc_audit_locked("discrepancy", res_id, tier, run_id, model, res_micro, rep_micro, rep_micro, detail,
                                           remaining_micro=self._esc_remaining_locked(totals, tier, cap_micro, ceiling_micro),
                                           reason="cost_overrun")
                    self.db.execute("COMMIT")
                    return ("discrepancy", rep_micro, detail)
                if row is not None:
                    self.db.execute(
                        "UPDATE escalation_reservations SET reported_micro=?, charged_micro=?, status='settled', settled_at=? WHERE reservation_id=?",
                        (rep_micro, rep_micro, now, res_id),
                    )
                    res_sum = self.db.execute(
                        "SELECT COALESCE(SUM(charged_micro), 0) AS total FROM escalation_reservations WHERE tier=?", (tier,)
                    ).fetchone()["total"]
                    totals[tier] = max(int(res_sum), totals.get(tier, 0) + (rep_micro - res_micro))
                    self._esc_sync_kv_locked(totals)
                else:
                    # Direct settle without prior reserve: adjust legacy kv by (rep - res)
                    delta = rep_micro - res_micro
                    totals[tier] = max(0, totals.get(tier, 0) + delta)
                    self._esc_sync_kv_locked(totals)
                self._esc_audit_locked("settle", res_id, tier, run_id, model, res_micro, rep_micro, rep_micro,
                                       remaining_micro=self._esc_remaining_locked(totals, tier, cap_micro, ceiling_micro),
                                       reason="settled")
                self.db.execute("COMMIT")
                return ("ok", rep_micro, "settled")
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise

    def escalation_claim(self, task_key: str, overall_key: str | None, paid_per_run: int, escalate_runs: int,
                         is_paid: bool, tier: str, cap_micro: int, ceiling_micro: int,
                         run_id: str = "", model: str = "", trigger_reason: str = "") -> tuple[str, str | None, int | None]:
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                totals = self._esc_spent_by_tier_locked()
                rem_snap = max(0, min(cap_micro - totals.get(tier, 0), ceiling_micro - sum(totals.values()))) if is_paid else None
                r_task = self._one("SELECT v FROM kv WHERE k=?", (task_key,))
                task_n = int(json.loads(r_task["v"])) if r_task else 0
                if task_n >= escalate_runs:
                    self._esc_audit_locked("claim_refused", None, tier, run_id, model, detail="task_limit",
                                           remaining_micro=rem_snap, reason=trigger_reason or "task_limit")
                    self.db.execute("COMMIT")
                    return ("refused", "task_limit", rem_snap)
                rem = None
                if is_paid:
                    blocked, breason = self._esc_blocked_locked()
                    if blocked:
                        self._esc_audit_locked("claim_refused", None, tier, run_id, model,
                                               detail=f"budget_reconciliation_required:{breason}",
                                               remaining_micro=rem_snap, reason=trigger_reason or "budget_reconciliation_required")
                        self.db.execute("COMMIT")
                        return ("refused", "budget_reconciliation_required", rem_snap)
                    r_over = self._one("SELECT v FROM kv WHERE k=?", (overall_key,)) if overall_key else None
                    over_n = int(json.loads(r_over["v"])) if r_over else 0
                    if over_n >= paid_per_run:
                        self._esc_audit_locked("claim_refused", None, tier, run_id, model, detail="paid_run_limit",
                                               remaining_micro=rem_snap, reason=trigger_reason or "paid_run_limit")
                        self.db.execute("COMMIT")
                        return ("refused", "paid_run_limit", rem_snap)
                    rem = rem_snap
                    if rem <= 0:
                        self._esc_audit_locked("claim_refused", None, tier, run_id, model, detail="budget_usd_exhausted",
                                               remaining_micro=0, reason=trigger_reason or "budget_usd_exhausted")
                        self.db.execute("COMMIT")
                        return ("refused", "budget_usd_exhausted", 0)
                    if overall_key:
                        self.db.execute("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (overall_key, json.dumps(over_n + 1)))
                self.db.execute("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (task_key, json.dumps(task_n + 1)))
                self._esc_audit_locked("claim", None, tier, run_id, model, detail="paid" if is_paid else "free",
                                       remaining_micro=rem, reason=trigger_reason)
                self.db.execute("COMMIT")
                return ("ok", None, rem)
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise

    def escalation_reconcile(self, note: str = ""):
        now = time.time()
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.db.execute(
                    "INSERT OR REPLACE INTO escalation_state(id, blocked, blocked_reason, blocked_at, updated_at) VALUES(1,0,'',NULL,?)",
                    (now,),
                )
                self._esc_audit_locked("reconcile", detail=note)
                self.db.execute("COMMIT")
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise

    def escalation_ledger_entries(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM escalation_ledger ORDER BY id")]

    def escalation_reservations(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM escalation_reservations ORDER BY created_at, reservation_id")]
