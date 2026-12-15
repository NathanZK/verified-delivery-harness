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
from harness.world import WorldPair

ACTIVE = "active_run"


def git_head(repo_dir: str) -> str:
    return subprocess.run(["git", "-C", repo_dir, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()


class Core:
    def __init__(self, cfg: Config, store: Store, product, world_factory=None, commit_fn=None, evidence: Evidence | None = None):
        self.cfg, self.s, self.product = cfg, store, product
        self.world_factory = world_factory or (lambda w: WorldPair(w["mcp_url"], w["factory_token"], w["app_token"]))
        self.commit_fn = commit_fn or (lambda: git_head(cfg.repo_dir))
        self.ev = evidence or Evidence(cfg.evidence_dir)
        self.started = time.time()
        self._desks: dict[str, object] = {}
        self._dl = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=16)
        self._events: "queue.Queue[str]" = queue.Queue()
        self._worker = threading.Thread(target=self._event_loop, daemon=True)
        self._worker.start()
        for e in self.s.unprocessed_events():          # replay anything accepted but not processed before a crash
            self._events.put(e["msg_id"])
        self._attempts: dict[str, int] = {}
        threading.Thread(target=self._retry_loop, daemon=True).start()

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
                    self.s, self.world(run_id), run_id, lambda rec, r=run_id: self.ev.delivery(r, rec))
            return self._desks[run_id]

    def webhook_secrets(self):
        out = []
        for r in self.s.db.execute("SELECT DISTINCT run_id FROM orders"):
            for w in self._world_blocks(r["run_id"]):
                if w.get("webhook_secret"):
                    out.append((r["run_id"], w["webhook_secret"]))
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
                self.s.kv_set(ACTIVE, run_id)
                self.s.kv_set(f"product:{product_id}", run_id)
                self.s.kv_set(f"order_product:{order_id}", product_id)
                self.pool.submit(self._pipeline, order_id, run_id, product_id)
            else:
                self._start_change(order_id, run_id, product_id, a)
        else:
            product_id = self.s.kv_get(f"order_product:{order_id}", product_id)
        return {"accepted": True, "product_id": product_id, "message": "order accepted"}

    def order_status(self, order_id: str) -> dict:
        o = self.s.get_order(order_id)
        if not o:
            return {"state": "failed", "stage": "unknown", "note": "unknown order", "release": ""}
        return {"state": o["state"], "stage": o["stage"], "note": o["note"], "release": o["release"]}

    # ---- order pipeline (new_product) --------------------------------------------------------
    def _set(self, order_id, state, stage="", note="", release=None):
        self.s.set_order_state(order_id, state, stage=stage, note=note, release=release)

    def _pipeline(self, order_id, run_id, product_id):
        try:
            w = self.world(run_id)
            self._set(order_id, "discovering", "discovery")
            answers = self._discover(order_id, w)
            self._set(order_id, "building", "build")
            self.ev.mold(self.product.name.split()[0].lower(), self.product.mold(answers))
            self._set(order_id, "testing", "practice-check")
            self._practice_check(order_id, w)
            self._set(order_id, "deploying", "release")
            commit = self.commit_fn()
            version = self.product.version_label("1")
            self.s.kv_set(f"serving:{run_id}", True)     # serve before the shift can start
            release = {"version": version, "product_id": product_id, "repo_url": self.cfg.repo_url, "commit_sha": commit,
                       "webhook_url": f"{self.cfg.public_base_url}/webhooks/world",
                       "notes": "Hand-written deterministic Halden handler; policy v1."}
            w.call("mark_build_complete", {"order_id": order_id, "release": release})
            self.ev.release(version, commit, run_id, "first release")
            self._set(order_id, "live", "live", "serving", release=version)
        except Exception as e:  # honest failure, no false success
            self.s.diag("pipeline.failed", {"order": order_id, "err": f"{type(e).__name__}: {e}"[:300]})
            self._set(order_id, "failed", "error", f"{type(e).__name__}: {e}"[:200])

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

    def _practice_check(self, order_id, w):
        try:
            self.s.diag("world.tools", w.list_tools("practice"))
        except Exception as e:
            self.s.diag("world.tools.error", {"err": str(e)[:200]})
        # The idempotency-key probe is deliberately not run on Wednesday: key behaviour stays "unknown",
        # which selects the conservative recovery rule (hand to a person) for credits and exchanges.
        try:
            w.call("practice_reset", {})
        except Exception as e:
            self.s.diag("practice_reset.error", {"err": str(e)[:200]})

    # ---- change order -------------------------------------------------------------------------
    def _start_change(self, order_id, run_id, product_id, a):
        change = self.product.change_from_text(a.get("request_text", ""), a.get("virtual_now", ""))
        self.s.diag("change.order", {"order": order_id, "text": a.get("request_text"), "virtual_now": a.get("virtual_now")})
        if change is None:
            self._set(order_id, "failed", "change", "unrecognised change text; previous policy stays active")
            return
        self.s.add_policy_change(a["virtual_now"], change["version"], change["params"], order_id=order_id)   # before the ack
        self._set(order_id, "deploying", "change", "policy schedule committed")
        self.pool.submit(self._finish_change, order_id, run_id, product_id, change["version"], a["virtual_now"])

    def _finish_change(self, order_id, run_id, product_id, version, effective):
        try:
            if self.s.version_for(effective) != version:     # self-check: the lookup really returns the new version
                raise RuntimeError("policy schedule self-check failed")
            w = self.world(run_id)
            label = self.product.version_label(version)
            commit = self.commit_fn()
            w.call("report_change_live", {"order_id": order_id, "version": label, "commit_sha": commit})
            self.ev.release(label, commit, run_id, "change order: same commit, v2 activated by policy schedule, no rebuild")
            self._set(order_id, "live", "live", f"policy v{version} active from {effective}", release=label)
        except Exception as e:
            self.s.diag("change.failed", {"order": order_id, "err": f"{type(e).__name__}: {e}"[:300]})
            self._set(order_id, "failed", "change", f"{type(e).__name__}: {e}"[:200])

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
            return self._answer(request_id, "deferred", "Still processing the first copy of this request.", "")
        fut = self.pool.submit(self._handle, a, run_id, request_id)
        try:
            out = fut.result(timeout=self.cfg.deliver_budget_s)
        except FutTimeout:
            out = self._answer(request_id, "deferred", "Accepted; finishing in the background.", "")
        self.s.finish_request(rk, json.dumps(out))
        return out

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
        try:
            desk = self.desk(run_id)
            if kind == "ticket.created":
                r = desk.handle_ticket(request_id, payload, vnow)
                out = self._answer(request_id, r.status, r.summary, self.product.version_label(r.version))
            elif kind == "approval.decided":      # tolerate either delivery route for approvals
                res = desk.handle_approval(payload.get("data", payload))
                out = self._answer(request_id, "handled", f"approval {res}", self.product.version_label(self.s.version_for(vnow)))
            else:
                self.s.diag("deliver.unknown_kind", {"kind": kind, "payload": payload})
                out = self._answer(request_id, "handled", f"No action for kind {kind}.", self.product.version_label(self.s.version_for(vnow)))
        except Exception as e:
            self.s.diag("deliver.error", {"request": request_id, "err": f"{type(e).__name__}: {e}"[:300]})
            out = self._answer(request_id, "deferred", "Temporary problem; the request is queued for review.", "")
        self.ev.delivery(run_id, {"request_id": request_id, "kind": kind, "virtual_now": vnow, "status": out["status"],
                                  "served_by_version": out["served_by_version"], "summary": out["summary"]})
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
