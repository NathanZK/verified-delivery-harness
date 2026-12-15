"""Generic harness core: order pipeline, request cache, delivery routing, webhook processing.

Reusable: it talks to a "product" object (see harness.halden.product) and never imports Halden rules.
"""
from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout

from harness.config import Config
from harness.evidence import Evidence
from harness.store import Store, scope
from harness.world import FACTORY_ONLY, WorldPair

ACTIVE = "active_run"
IN_PROGRESS = ("queued", "discovering", "building", "testing", "deploying")


def git_head(repo_dir: str) -> str:
    return subprocess.run(["git", "-C", repo_dir, "rev-parse", "--verify", "HEAD^{commit}"], capture_output=True,
                          text=True, check=True).stdout.strip()


class RunWorld:
    """Builds the world client per call from the newest tokens received for the run (a change order may carry new ones)."""

    def __init__(self, core: "Core", run_id: str):
        self.core, self.run = core, run_id

    def call(self, tool, args=None, **k):
        schema = (self.core.s.kv_get(f"schemas:{self.run}") or {}).get(tool)
        if args and schema and schema.get("properties") and tool not in FACTORY_ONLY:
            keep = set(schema["properties"])
            args = {n: v for n, v in args.items() if n in keep}      # send only what the world's own schema lists
        return self.core.world(self.run).call(tool, args, **k)


class Core:
    def __init__(self, cfg: Config, store: Store, product, world_factory=None, commit_fn=None, evidence: Evidence | None = None):
        self.cfg, self.s, self.product = cfg, store, product
        self.world_factory = world_factory or (lambda w: WorldPair(w["mcp_url"], w["factory_token"], w["app_token"]))
        self.commit_fn = commit_fn or (lambda: git_head(cfg.repo_dir))
        self.ev = evidence or Evidence(cfg.evidence_dir)
        self.started = time.time()
        self._desks: dict[str, object] = {}
        self._dl = threading.Lock()
        # Separate executors so a burst of slow deliveries can never starve describe, order_status or submit_order.
        self.pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="orders")
        self.work_pool = ThreadPoolExecutor(max_workers=96, thread_name_prefix="work")
        self.deliver_pool = ThreadPoolExecutor(max_workers=256, thread_name_prefix="deliver")
        self._events: "queue.Queue[str]" = queue.Queue()
        self._attempts: dict[str, int] = {}
        self._stash: dict = {}
        threading.Thread(target=self._event_loop, daemon=True).start()
        for e in self.s.unprocessed_events():          # replay anything accepted but not processed before a crash
            self._events.put(e["msg_id"])
        threading.Thread(target=self._retry_loop, daemon=True).start()
        self.resume_orders()

    # ---- runs, worlds, desks ----------------------------------------------------------------
    def _world_blocks(self, run_id):
        return self.s.kv_get(f"worlds:{run_id}", [])

    def world(self, run_id) -> WorldPair:
        blocks = self._world_blocks(run_id)
        if not blocks:
            raise KeyError(f"no world for run {run_id}")
        return self.world_factory(blocks[-1])           # newest tokens win [Assumed]

    def desk(self, run_id):
        with self._dl:
            if run_id not in self._desks:
                self._desks[run_id] = self.product.make_desk(
                    self.s, RunWorld(self, run_id), run_id, lambda rec, r=run_id: self._desk_record(r, rec))
            return self._desks[run_id]

    def _desk_record(self, run_id, rec):
        """A desk's per-ticket evidence is merged into the delivery record; background work writes its own."""
        if rec.get("request_id") in (None, "retry"):
            self.ev.delivery(run_id, rec)
        else:
            self._stash[(run_id, rec["request_id"])] = rec.get("world_calls", [])

    def webhook_secrets(self):
        out = []
        active = self.s.kv_get(ACTIVE)
        runs = sorted((r["run_id"] for r in self.s.db.execute("SELECT DISTINCT run_id FROM orders")), key=lambda x: x != active)
        for run in runs:
            for w in self._world_blocks(run):
                if w.get("webhook_secret"):
                    out.append((run, w["webhook_secret"]))
        return out

    # ---- contract tools ----------------------------------------------------------------------
    def describe(self) -> dict:
        return {"contract_version": "1", "name": self.cfg.name, "version": self.cfg.version, "repo_url": self.cfg.repo_url,
                "harnesses": [], "models": []}

    def submit_order(self, a: dict) -> dict:
        order_id, run_id = str(a["order_id"]), str(a["run_id"])
        kind = a.get("kind", "new_product")
        world = dict(a.get("world") or {})
        created = self.s.create_order(order_id, run_id, kind, {k: v for k, v in a.items() if k != "world"})
        product_id = a.get("product_id") or order_id
        if created:
            blocks = self.s.kv_get(f"worlds:{run_id}", [])
            blocks.append(world)
            self.s.kv_set(f"worlds:{run_id}", blocks)
            if kind == "new_product":
                old = self.s.kv_get(ACTIVE)
                if old and old != run_id:
                    self.s.kv_set(f"serving:{old}", False)       # the previous run is over; stop serving and retrying for it
                self.s.kv_set(ACTIVE, run_id)
                self.s.kv_set(f"product:{product_id}", run_id)
                self.s.kv_set(f"order_product:{order_id}", product_id)
                self.pool.submit(self._pipeline, order_id, run_id, product_id)
            else:
                self._start_change(order_id, run_id, product_id, a)
        else:
            product_id = self.s.kv_get(f"order_product:{order_id}", product_id)
            prior = self.s.get_order(order_id)
            if kind == "change" and prior and prior["state"] == "queued":      # an earlier attempt died before it started
                self._start_change(order_id, run_id, product_id, a)
        return {"accepted": True, "product_id": product_id, "message": "order accepted"}

    def order_status(self, order_id: str) -> dict:
        o = self.s.get_order(order_id)
        if not o:
            return {"state": "failed", "stage": "unknown", "note": "unknown order", "release": ""}
        return {"state": o["state"], "stage": o["stage"], "note": o["note"], "release": o["release"]}

    # ---- order pipeline (new_product) --------------------------------------------------------
    def _set(self, order_id, state, stage="", note="", release=None):
        self.s.set_order_state(order_id, state, stage=stage, note=note, release=release)

    def resume_orders(self):
        """After a restart, finish orders that were still in progress (every stage is idempotent)."""
        active = self.s.kv_get(ACTIVE)
        for r in self.s.db.execute("SELECT order_id, run_id, kind, state, payload FROM orders").fetchall():
            if r["state"] not in IN_PROGRESS or r["run_id"] != active:      # an old run's tokens have expired: leave it
                continue
            payload = json.loads(r["payload"])
            if r["kind"] == "new_product":
                pid = self.s.kv_get(f"order_product:{r['order_id']}", r["order_id"])
                self.pool.submit(self._pipeline, r["order_id"], r["run_id"], pid)
            elif r["state"] == "queued":
                self._start_change(r["order_id"], r["run_id"], payload.get("product_id") or "", payload)
            elif r["state"] == "deploying":
                change = self.product.change_from_text(payload.get("request_text", ""), payload.get("virtual_now", ""))
                if change:
                    self.pool.submit(self._finish_change, r["order_id"], r["run_id"], payload.get("product_id") or "",
                                     change["version"], payload["virtual_now"])

    def _retrying(self, fn, attempts=5):
        delay = self.cfg.retry_base_s
        for i in range(attempts):
            try:
                return fn()
            except Exception:
                if i == attempts - 1:
                    raise
                time.sleep(delay); delay = min(delay * 2, 30)

    def _pipeline(self, order_id, run_id, product_id):
        try:
            w = self.world(run_id)
            self._set(order_id, "discovering", "discovery")
            answers = self._once(order_id, "discovery", lambda: self._discover(order_id, w))
            self._set(order_id, "building", "build")
            self.ev.mold(self.product.name.split()[0].lower(), self.product.mold(answers or []))
            self._set(order_id, "testing", "practice-check")
            self._once(order_id, "practice", lambda: self._practice_check(order_id, run_id, w))
            self._set(order_id, "deploying", "release")
            if not self.cfg.public_base_url.startswith("https://"):   # a relative webhook_url would silently never be called
                raise RuntimeError("PUBLIC_BASE_URL must be the public https address of this service")
            commit = self.commit_fn()
            version = self.product.version_label("1")
            self.s.kv_set(f"serving:{run_id}", True)     # serve before the shift can start
            release = {"version": version, "product_id": product_id, "repo_url": self.cfg.repo_url, "commit_sha": commit,
                       "webhook_url": f"{self.cfg.public_base_url}/webhooks/world",
                       "notes": "Purpose-built rule-based Halden handler; policy v1."}
            self._retrying(lambda: w.call("mark_build_complete", {"order_id": order_id, "release": release}))
            self.ev.release(version, commit, run_id, "first release")
            self._set(order_id, "live", "live", "serving", release=version)
        except Exception as e:  # honest failure, no false success
            self.s.diag("pipeline.failed", {"order": order_id, "err": f"{type(e).__name__}: {e}"[:300]})
            self._set(order_id, "failed", "error", f"{type(e).__name__}: {e}"[:200])

    def _once(self, order_id, stage, fn):
        done = self.s.kv_get(f"done:{order_id}:{stage}")
        if done is not None:
            return done.get("result")
        result = fn()
        self.s.kv_set(f"done:{order_id}:{stage}", {"result": result})
        return result

    def _discover(self, order_id, w):
        view = w.call("view", {})
        self.s.diag("world.view", view)
        people = {str(p.get("id") or p.get("persona_id")) for p in (view.get("people") or []) if isinstance(p, dict)}
        answers = []
        for persona, question in self.product.questions():
            if people and persona not in people:
                continue
            if not self.s.take_question(order_id):
                break
            try:
                r = w.call("ask_person", {"persona_id": persona, "question": question[:500]})
                answers.append((persona, question, str(r.get("reply") or r.get("answer") or r)))
            except Exception as e:  # one odd answer or error never fails the order
                answers.append((persona, question, f"(no answer: {type(e).__name__})"))
        self.ev.conversation(order_id, [f"## {p}\nQ: {q}\nA: {a}\n" for p, q, a in answers])
        return answers

    def _practice_check(self, order_id, run_id, w):
        """Factory token, practice copy only. Compares our tool arguments with the world's own schemas so a wrong
        field-name guess fails here, before the shift, with a precise list."""
        tools = None
        try:
            tools = w.list_tools("practice").get("tools")
            self.s.diag("world.tools", {"tools": tools})
            self.s.kv_set(f"schemas:{run_id}", tools or {})
        except Exception as e:
            self.s.diag("world.tools.error", {"err": str(e)[:200]})
        check = getattr(self.product, "schema_mismatches", None)
        if tools and check:
            bad = check(tools)
            if bad:
                self.s.diag("world.schema_mismatch", {"mismatches": bad})
                if not self.cfg.allow_schema_mismatch:
                    raise RuntimeError("SCHEMA MISMATCH: " + "; ".join(bad)[:400])
        # The idempotency-key probe is deliberately not run on Wednesday: key behaviour stays "unknown",
        # which selects the conservative recovery rule (hand to a person) for credits and exchanges.
        try:
            w.call("practice_reset", {})
        except Exception as e:
            self.s.diag("practice_reset.error", {"err": str(e)[:200]})
        return None

    # ---- change order -------------------------------------------------------------------------
    def _start_change(self, order_id, run_id, product_id, a):
        self.s.diag("change.order", {"order": order_id, "text": a.get("request_text"), "virtual_now": a.get("virtual_now")})
        try:
            change = self.product.change_from_text(a.get("request_text", ""), a.get("virtual_now", ""))
        except Exception as e:                       # e.g. an unreadable virtual_now: fail honestly, never leave it queued
            self._set(order_id, "failed", "change", f"unreadable change order: {type(e).__name__}"[:200])
            return
        if change is None:
            self._set(order_id, "failed", "change", "unrecognised change text; previous policy stays active")
            return
        self.s.add_policy_change(a["virtual_now"], change["version"], change["params"], order_id=order_id, run_id=run_id)   # before the ack
        self._set(order_id, "deploying", "change", "policy schedule committed")
        self.pool.submit(self._finish_change, order_id, run_id, product_id, change["version"], a["virtual_now"])

    def _original_live(self, run_id) -> bool:
        r = self.s.db.execute("SELECT state FROM orders WHERE run_id=? AND kind='new_product'", (run_id,)).fetchone()
        return bool(r and r["state"] == "live")

    def _finish_change(self, order_id, run_id, product_id, version, effective):
        deadline, delay, last = time.time() + self.cfg.change_deadline_s, self.cfg.retry_base_s, ""
        while True:
            try:
                if self.s.version_for(effective, run_id) != version:    # self-check: the lookup really returns the new version
                    raise RuntimeError("policy schedule self-check failed")
                if not self._original_live(run_id):
                    raise RuntimeError("build not complete yet")
                w = self.world(run_id)
                label = self.product.version_label(version)
                self._once(order_id, "change_question", lambda: self._ask_owner_question(order_id, w))
                commit = self.commit_fn()
                w.call("report_change_live", {"order_id": order_id, "version": label, "commit_sha": commit})
                self.ev.release(label, commit, run_id, "change order: same commit, v2 activated by policy schedule, no rebuild")
                self._set(order_id, "live", "live", f"policy v{version} active from {effective}", release=label)
                return
            except Exception as e:
                last = f"{type(e).__name__}: {e}"[:200]
                if time.time() >= deadline:
                    self.s.diag("change.failed", {"order": order_id, "err": last})
                    self._set(order_id, "failed", "change", last)
                    return
                time.sleep(delay); delay = min(delay * 2, 10)

    def _ask_owner_question(self, order_id, w):
        """Best effort: confirm the open $150 boundary with finance; logged, never changes the constant."""
        q = getattr(self.product, "change_question", None)
        if not q or not self.s.take_question(order_id):
            return
        try:
            persona, text = q()
            r = w.call("ask_person", {"persona_id": persona, "question": text[:500]})
            self.s.diag("change.question", {"persona": persona, "question": text, "answer": r})
        except Exception as e:
            self.s.diag("change.question.error", {"err": str(e)[:200]})

    # ---- deliver --------------------------------------------------------------------------------
    def deliver(self, a: dict) -> dict:
        request_id = str(a["request_id"])
        run_id = self._run_for(a)
        rk = scope(run_id or "-", request_id)
        state, res = self.s.begin_request(rk)
        if state == "in_flight":
            row = self.s.db.execute("SELECT at FROM requests WHERE request_id=?", (rk,)).fetchone()
            if row and row["at"] < self.started:
                state, res = self.s.begin_request(rk, reclaim_stale=True)
        if state == "done":
            return json.loads(res)
        if state == "in_flight":
            end = time.time() + self.cfg.deliver_budget_s
            while time.time() < end:
                _, res = self.s.begin_request(rk)
                if res is not None:
                    return json.loads(res)
                time.sleep(0.05)
            return self._answer(request_id, "deferred", "Still processing the first copy of this request.", self._label(a, run_id))
        fut = self.work_pool.submit(self._handle, a, run_id, request_id)
        try:
            out = fut.result(timeout=self.cfg.deliver_budget_s)
        except FutTimeout:
            out = self._answer(request_id, "deferred", "Accepted; finishing in the background.", self._label(a, run_id))
        self.s.finish_request(rk, json.dumps(out))
        return out

    def _label(self, a, run_id) -> str:
        try:
            return self.product.version_label(self.s.version_for(a.get("virtual_now"), run_id or ""))
        except Exception:
            return self.product.version_label("1")

    def _run_for(self, a):
        run = self.s.kv_get(f"product:{a.get('product_id')}")
        if run:
            return run
        active = self.s.kv_get(ACTIVE)
        if active:
            self.s.diag("deliver.product_id_mismatch", {"got": a.get("product_id"), "served_run": active})
        return active

    def _answer(self, request_id, status, summary, version):
        return {"request_id": request_id, "status": status, "served_by_version": version, "summary": summary[:2000]}

    def _handle(self, a, run_id, request_id):
        kind, vnow, payload = a.get("kind", ""), a.get("virtual_now", ""), a.get("payload") or {}
        if not run_id or not self.s.kv_get(f"serving:{run_id}"):
            return self._answer(request_id, "rejected", "No product is registered to serve this request.", "")
        clauses = ()
        try:
            desk = self.desk(run_id)
            if kind == "ticket.created":
                r = desk.handle_ticket(request_id, payload, vnow)
                clauses = r.clauses
                out = self._answer(request_id, r.status, r.summary, self.product.version_label(r.version))
            elif kind == "approval.decided":      # tolerate either delivery route for approvals
                res = desk.handle_approval(payload.get("data", payload))
                out = self._answer(request_id, "handled", f"approval {res}", self._label(a, run_id))
            else:
                self.s.diag("deliver.unknown_kind", {"kind": kind, "payload": payload})
                out = self._answer(request_id, "handled", f"No action for kind {kind}.", self._label(a, run_id))
        except Exception as e:
            self.s.diag("deliver.error", {"request": request_id, "err": f"{type(e).__name__}: {e}"[:300]})
            out = self._answer(request_id, "deferred", "Temporary problem; the request is queued for review.", self._label(a, run_id))
        self.ev.delivery(run_id, {"request_id": request_id, "kind": kind, "virtual_now": vnow, "status": out["status"],
                                  "served_by_version": out["served_by_version"], "clauses": list(clauses), "summary": out["summary"],
                                  "world_calls": self._stash.pop((run_id, request_id), [])})
        return out

    # ---- world webhooks (durable, then asynchronous) -------------------------------------------
    def accept_webhook(self, msg_id: str, run_id: str, body: str) -> str:
        r = self.s.accept_webhook_event(msg_id, json.dumps({"run": run_id, "raw": body}))
        if r == "new":
            self._events.put(msg_id)
        return r

    def _event_loop(self):
        while True:
            msg_id = self._events.get()
            try:
                self.process_event(msg_id)
            except Exception as e:
                n = self._attempts[msg_id] = self._attempts.get(msg_id, 0) + 1
                self.s.diag("webhook.error", {"id": msg_id, "attempt": n, "err": f"{type(e).__name__}: {e}"[:300]})
                if n < 8:                                  # unprocessed events are retried, then left for a restart replay
                    threading.Timer(min(2 * n, 10), self._events.put, args=(msg_id,)).start()

    def _retry_loop(self):
        while True:
            time.sleep(3)
            for run_id in {r["run_id"] for r in self.s.db.execute("SELECT DISTINCT run_id FROM orders")}:
                if self.s.kv_get(f"serving:{run_id}"):
                    try:
                        self.desk(run_id).retry_pending()
                    except Exception as e:
                        self.s.diag("retry_loop.error", {"run": run_id, "err": f"{type(e).__name__}: {e}"[:200]})

    def process_event(self, msg_id: str):
        row = self.s.db.execute("SELECT body, processed FROM webhook_events WHERE msg_id=?", (msg_id,)).fetchone()
        if not row or row["processed"]:
            return
        wrapper = json.loads(row["body"])
        event = json.loads(wrapper["raw"])
        data, etype = event.get("data", {}), event.get("type", "")
        desk = self.desk(wrapper["run"])
        if etype == "approval.decided":
            desk.handle_approval(data)
        elif etype == "refund.settled":
            desk.handle_refund_settled(data)
        else:
            self.s.diag("webhook.unknown_type", event)
        self.s.mark_event_processed(msg_id)
