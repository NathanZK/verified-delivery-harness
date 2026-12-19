"""Generic harness core: order pipeline, request cache, delivery routing, webhook processing.

Reusable: it talks to a "product" object (see harness/product.py) and never imports client code.
"""
from __future__ import annotations

import contextlib
import json
import os
import pathlib
import queue
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout

from harness.backoff import backoff
from harness.config import Config
from harness.deploy import DeployError, Deployments, SnapshotChanged
from harness.discovery import Discovery, render as render_discovery
from harness.agent_model import AgentModel
from harness.model import model_from_env
from harness.product import ProductError, resolve_inputs
from harness.evidence import Evidence
from harness.release import served_commit
from harness.pipeline import Ledger
from harness.requirements import freeze, release_scope, render_record, retire, superseded, trace
from harness.store import Store, scope
from harness.shape import signature
from harness.world import FACTORY_ONLY, Refused, Tools, Transient, Uncertain, WorldPair, _scrub

ACTIVE = "active_run"
PIPELINE_NOTE = (" Built by the harness pipeline in the product repository named by repo_url at commit_sha; that commit is not deployed by this harness yet, so the "
                 "deliveries of this run are served by the harness's own product desk (deployment is a separate change).")
DEPLOYED_NOTE = (" Built by the harness pipeline in the product repository named by repo_url at commit_sha; that exact commit was started as its own process, "
                 "passed its health check, and serves the deliveries of this run.")
def learning_note(built) -> str:
    """How a release made over a failed check is named wherever it is reported; empty for any other release."""
    m = (built or {}).get("learning")
    if not m:
        return ""
    verdict = (f"the examiner verdict was FAILED ({m['failed']} of {m['cases']} hidden checks failed)" if m["failed"]
               else "the examiner verdict was PASSED" if m["cases"] else "the code was NOT EXAMINED")
    broken = "the builder's own checks FAILED and " if m.get("builder_checks") else ""
    other = f"; defects: {', '.join(d.split(':')[0] for d in m['defects'])}" if m.get("defects") else ""
    return f"LEARNING RELEASE: {broken}{verdict}{other}"


INTERVIEW_NOTE =("\n\n---\n## Interview result\nThe product's sections above predate the interview and are NOT updated by it (including any 'nothing confirmed' line). "
                  "Where they disagree, the interview's Confirmed items (quoted sources) win; its Assumptions and Unresolved items are defaults, not requirements. "
                  "Nothing below changes a rule on its own.\n\n")
SYNTHETIC_NOTE = "synthetic world (Check contract): no background work"
IN_PROGRESS = ("queued", "discovering", "building", "deploying")


def _supplied(cfg) -> tuple:
    """(ledger items for the carried client answers, reference text, deferrable statements). Missing or malformed input raises: a rule must not silently disappear."""
    items = []
    if cfg.carried_answers_file:
        with open(cfg.carried_answers_file, encoding="utf-8") as fh:
            answers = json.load(fh)
        if not isinstance(answers, list) or not answers or not all(
                isinstance(a, dict) and all(isinstance(a.get(k), str) and a[k].strip() for k in ("who", "quote")) for a in answers):
            raise ValueError('carried answers must be a non-empty list of {"who", "quote"}')
        items = [{"id": f"carried-{n}", "kind": "confirmed", "text": a["quote"], "sources": [{"ref": f"d{n}", "quote": a["quote"]}],
                  "who": a["who"], "note": f"answered by {a['who']} in an earlier interview, carried by the operator"} for n, a in enumerate(answers, 1)]
    reference = ""
    if cfg.reference_file:
        with open(cfg.reference_file, encoding="utf-8") as fh:
            reference = fh.read()
    deferrable = []
    if cfg.deferrable_file:
        with open(cfg.deferrable_file, encoding="utf-8") as fh:
            deferrable = json.load(fh)
        if not isinstance(deferrable, list) or not all(isinstance(x, str) and x.strip() for x in deferrable):
            raise ValueError("deferrable statements must be a list of non-empty strings")
    return items, reference, deferrable


class PipelineStopped(Exception):
    """The pipeline did not release; the message is `<state>: <reason code>`."""


class WorldReadFailed(PipelineStopped):
    """A read the build depends on did not answer. `transient`: the order can be resumed."""
    transient = False


READ_WAITS = (2, 4)                                  # Sim Hours asks for 2, 4, 8 s; three attempts have two waits
READ_ATTEMPTS = len(READ_WAITS) + 1
_PASSING = re.compile(r"\b50[234]\b|bad.gateway|gateway.time-?out|timed.out|timeout|unavailable", re.I)


def _passing_failure(e) -> bool:
    """Worth another try: an outage, not an answer. The transport calls every HTTP error Transient, so a 4xx is sorted out here;
    a structured refusal is judged by its code only (free text such as "temporarily frozen" is a real refusal)."""
    if re.search(r"HTTP 4(?!08|29)\d\d", str(e)):
        return False
    if isinstance(e, Transient):
        return True
    return isinstance(e, Refused) and bool(_PASSING.search(e.code if e.code else str(e)))


def start_blocker(mode: str, db_path: str, world_factory=None, sleep=None) -> str | None:
    """Why the harness must not start, or None. "fresh" takes only a new database; "resume" only one whose run the world still has open;
    unset, no check. Read before Core is built, because building Core resumes."""
    if not mode:
        return None
    if mode not in ("fresh", "resume"):
        return f"HARNESS_START must be 'fresh' or 'resume', got {mode!r}"
    if mode == "fresh":
        return f"{db_path} exists; a fresh run needs a new database (HARNESS_START=resume continues it)" if os.path.exists(db_path) else None
    if not os.path.exists(db_path):
        return f"nothing to resume: {db_path} does not exist"
    try:                                              # read only: a refused start must leave the evidence exactly as it was
        with contextlib.closing(sqlite3.connect(f"{pathlib.Path(db_path).resolve().as_uri()}?mode=ro", uri=True)) as db:
            def kv(k):
                r = db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
                return json.loads(r[0]) if r else None
            run = kv(ACTIVE)
            rows = db.execute("SELECT state, stage, kind FROM orders WHERE run_id=?", (run,)).fetchall()
            blocks, ended = kv(f"worlds:{run}"), kv(f"ended:{run}")
    except sqlite3.Error as e:
        return f"{db_path} is not a readable harness database: {e}"
    if not any(state in (*IN_PROGRESS, "live") or (state, stage, kind) == ("failed", "world_unavailable", "new_product") for state, stage, kind in rows):
        return "nothing to resume: no order of the last run is in progress, serving, or stopped by an outage"
    if not blocks or ended:
        return f"run {run} has ended or has no world"
    pair = (world_factory or (lambda w: WorldPair(w["mcp_url"], w["factory_token"], w["app_token"])))(blocks[-1])
    pair.max_retries = 0
    for attempt in range(READ_ATTEMPTS):
        try:
            view = pair.call("view", {}, copy="practice")
        except Exception as e:
            if _passing_failure(e) and attempt + 1 < READ_ATTEMPTS:
                (sleep or time.sleep)(READ_WAITS[attempt])
                continue
            err = _scrub(f"{type(e).__name__}: {e}", blocks[-1].get("factory_token", ""), blocks[-1].get("app_token", ""))
            return f"cannot confirm run {run} is still open: {err[:200]}"
        return f"run {run} has ended" if (view.get("run") or {}).get("ended") else None


class Superseded(Exception):
    """This thread belongs to a run whose order id another run has since reused: it must stop without touching anything."""


def is_real_world(world) -> bool:
    """Contract guide: a world is REAL only if its mcp_url is an https:// string; anything else is the synthetic Check world."""
    url = (world or {}).get("mcp_url")
    return isinstance(url, str) and url.startswith("https://")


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
    def __init__(self, cfg: Config, store: Store, product, world_factory=None, commit_fn=None, evidence: Evidence | None = None, model=None, pipeline=None):
        self.cfg, self.s, self.product = cfg, store, product
        self.carried, self.reference, self.deferrable = _supplied(cfg)      # read once; a named file that cannot be used refuses the start
        self.pipeline = pipeline                           # harness.pipeline.Pipeline, or None: the brief-only build (default)
        self.tools = getattr(product, "tools", Tools())          # which world tools mutate, are consequential, or are shape-recorded
        self.discovery_sleep = time.sleep                 # waits between model retries; tests replace it
        self.read_sleep = time.sleep                      # waits between world read retries; tests replace it
        self.model = model                              # discovery's text model; None -> built from the environment when DISCOVERY=1
        self._shapes_seen: dict[str, set] = {}
        self._schemas_requested = False
        self.world_factory = world_factory or (lambda w: WorldPair(w["mcp_url"], w["factory_token"], w["app_token"], observer=self._observe_world, tools=self.tools))
        self.commit_fn = commit_fn or served_commit(cfg.repo_dir, cfg.allow_dirty, lambda snap: self.s.diag("release.served_code", snap))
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
        self._change_locks: dict[str, threading.Lock] = {}
        self.deploy = Deployments(self.s, self._app_world)
        if self._app_mode:
            self.deploy.restore(self.s.kv_get(ACTIVE))       # before any delivery or event is taken: traffic never goes to a stale version
        threading.Thread(target=self._event_loop, daemon=True).start()
        for e in self.s.unprocessed_events():          # replay anything accepted but not processed before a crash
            self._events.put(e["msg_id"])
        threading.Thread(target=self._retry_loop, daemon=True).start()
        self.resume_orders()

    @property
    def _app_mode(self) -> bool:
        """Released versions are run and serve traffic only when there is a pipeline to release them and the product says what to run."""
        return self.pipeline is not None and bool(getattr(self.product, "app", None))

    @property
    def _learning_mode(self) -> bool:
        return bool(getattr(getattr(self.pipeline, "cfg", None), "learning_release", False))

    def _app_world(self, run_id, tool, args):
        """The only door from a running app to the world: the run's live copy (factory tools are refused), a mutation only with the app's own key."""
        args = dict(args)
        key = args.pop("idempotency_key", None)
        if tool in self.tools.mutating and not (isinstance(key, str) and key):
            raise ValueError(f"{tool} changes state: pass an idempotency_key")
        if not key:
            return RunWorld(self, run_id).call(tool, args, copy="live")
        skey = scope(run_id, key)                           # write-ahead: recorded before the call, settled after; an unknown outcome stays SENT for review
        self.s.begin_step(skey, "app", tool, "app_call", json.dumps(args, default=str)[:500], "")
        self.s.mark_step(skey, "SENT")
        try:
            res = RunWorld(self, run_id).call(tool, args, copy="live", key=skey)
        except Refused:
            self.s.mark_step(skey, "FAILED")
            raise
        self.s.mark_step(skey, "DONE", json.dumps(res, default=str))
        return res

    # ---- structure-only diagnostics of selected world reads (see harness/shape.py); never alters a response ---------------
    SHAPES_PER_TOOL = 5

    def _observe_world(self, tool, rep):
        sig = signature(rep)
        with self._dl:
            seen = self._shapes_seen.setdefault(tool, set())
            if sig in seen or len(seen) >= self.SHAPES_PER_TOOL:
                return
            seen.add(sig)
            first = not self._schemas_requested
            self._schemas_requested = True
        self.s.diag("world.shape", rep)
        if first:                                              # once per process: does the server publish output schemas?
            self.work_pool.submit(self._record_output_schemas)

    def _record_output_schemas(self):
        try:
            run = self.s.kv_get(ACTIVE)
            listed = self.world(run).list_tools("practice") if run else {}
            schemas = listed.get("output_schemas") or {}
            self.s.diag("world.output_schemas", {"tools_listed": len(listed.get("tools") or {}), "provided_for": sorted(schemas),
                                                  "observed": {t: json.dumps(schemas[t], default=str)[:3000] for t in self.tools.observed if t in schemas}})
        except Exception as e:
            self.s.diag("world.output_schemas", {"error": type(e).__name__})

    # ---- runs, worlds, desks ----------------------------------------------------------------
    def _world_blocks(self, run_id):
        return self.s.kv_get(f"worlds:{run_id}", [])

    def world(self, run_id) -> WorldPair:
        if self.s.kv_get(f"synthetic:{run_id}"):
            raise RuntimeError(f"run {run_id} has a synthetic world: no world calls are allowed")
        blocks = self._world_blocks(run_id)
        if not blocks:
            raise KeyError(f"no world for run {run_id}")
        pair = self.world_factory(blocks[-1])           # newest tokens win [Assumed]
        pair.ended = bool(self.s.kv_get(f"ended:{run_id}"))
        pair.on_ended = lambda: self.s.kv_set(f"ended:{run_id}", True)
        return pair

    def desk(self, run_id):
        with self._dl:
            if run_id not in self._desks:
                self._desks[run_id] = self.product.make_desk(
                    self.s, RunWorld(self, run_id), run_id, lambda rec, r=run_id: self._desk_record(r, rec))
            return self._desks[run_id]

    def _desk_record(self, run_id, rec):
        """A desk's per-request evidence is merged into the delivery record; background work writes its own."""
        if rec.get("request_id") in (None, "retry"):
            self.ev.delivery(run_id, rec)
        else:
            self._stash[(run_id, rec["request_id"])] = rec.get("world_calls", [])

    def webhook_secrets(self):
        out = []
        active = self.s.kv_get(ACTIVE)
        runs = sorted((r["run_id"] for r in self.s.query("SELECT DISTINCT run_id FROM orders")), key=lambda x: x != active)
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
        prior = self.s.get_order(order_id)
        if prior and prior["run_id"] != run_id:
            # The contract says the same order_id twice is ONE order; it says nothing about another run reusing an id. Never ignore it:
            # a new run is a new order, and the earlier run's rows are kept under another key.
            old = self.s.supersede_order(order_id)
            self.s.diag("order.id_reused", {"order": order_id, "earlier_run": old, "new_run": run_id, "earlier_state": prior["state"]})
        created = self.s.create_order(order_id, run_id, kind, {k: v for k, v in a.items() if k != "world"})
        product_id = a.get("product_id") or order_id
        # a change order on a synthetic run, or carrying a synthetic world, never reaches the world
        # A change order may carry no world (it belongs to the run's existing world): only a PRESENT non-https world,
        # or a run already marked synthetic, makes it synthetic. A new_product order always carries its world.
        if kind == "new_product":
            synthetic = not is_real_world(world)
        else:
            synthetic = bool(self.s.kv_get(f"synthetic:{run_id}")) or (bool(world.get("mcp_url")) and not is_real_world(world))
        if created and synthetic:
            real_run = bool(self.s.kv_get(f"worlds:{run_id}")) or any(
                not self.s.kv_get(f"synthetic_order:{r['order_id']}")
                for r in self.s.query("SELECT order_id FROM orders WHERE run_id=? AND order_id!=?", (run_id, order_id)))
            if kind == "new_product" and not real_run:     # a synthetic order reusing a real run_id must not disable that run
                self.s.kv_set(f"synthetic:{run_id}", True)
                for k, v in ((f"product:{product_id}", run_id), (f"order_product:{order_id}", product_id)):
                    if self.s.kv_get(k) is None:       # new keys only: never rebind a real run's product
                        self.s.kv_set(k, v)
            self.s.kv_set(f"synthetic_order:{order_id}", True)
            self._set(order_id, "queued", "", SYNTHETIC_NOTE)
        elif created:
            if is_real_world(world):                     # a change order without a world keeps the run's tokens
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
            if kind == "change" and prior and prior["state"] == "queued" and not self.s.kv_get(f"synthetic_order:{order_id}"):
                self._start_change(order_id, run_id, product_id, a)    # an earlier attempt died before it started
        return {"accepted": True, "product_id": product_id, "message": "order accepted"}

    def order_status(self, order_id: str) -> dict:
        o = self.s.get_order(order_id)
        if not o:
            return {"state": "failed", "stage": "unknown", "note": "unknown order", "release": ""}
        return {"state": o["state"], "stage": o["stage"], "note": o["note"], "release": o["release"]}

    # ---- order pipeline (new_product) --------------------------------------------------------
    def _set(self, order_id, state, stage="", note="", release=None, run_id=None) -> bool:
        return self.s.set_order_state(order_id, state, stage=stage, note=note, release=release, run_id=run_id)

    def _own(self, order_id, run_id):
        """The order row for this id still belongs to this run; otherwise another run reused the id and this thread is stale."""
        o = self.s.get_order(order_id)
        if not o or o["run_id"] != run_id:
            raise Superseded(f"order {order_id} now belongs to another run")

    def _scrubbed(self, text, run_id) -> str:
        secrets = [v for b in self._world_blocks(run_id) for k in ("factory_token", "app_token", "webhook_secret", "inbound_secret")
                   if isinstance(v := b.get(k), str) and len(v) >= 8]        # real credentials are long; a short test value would mangle the text
        return _scrub(str(text), *secrets)

    def resume_orders(self):
        """After a restart, finish orders that were still in progress (every stage is idempotent)."""
        active = self.s.kv_get(ACTIVE)
        for r in self.s.query("SELECT order_id, run_id, kind, state, stage, payload FROM orders"):
            stalled = r["state"] == "failed" and r["stage"] == "world_unavailable" and r["kind"] == "new_product"
            if not (r["state"] in IN_PROGRESS or stalled) or r["run_id"] != active or self._synthetic(r["order_id"], r["run_id"]):
                continue                                  # an old run's tokens have expired, or a synthetic order: leave it
            payload = json.loads(r["payload"])
            if r["kind"] == "new_product":
                pid = self.s.kv_get(f"order_product:{r['order_id']}", r["order_id"])
                self.pool.submit(self._pipeline, r["order_id"], r["run_id"], pid)
            elif self._app_mode and (r["state"] in ("discovering", "deploying") or (r["state"] == "building" and r["stage"] == "pipeline")):
                self.pool.submit(self._change_app, r["order_id"], r["run_id"], payload)       # mid-rebuild or mid-switch: the pipeline resume and the commit check repeat safely
            elif r["state"] == "queued":
                self._start_change(r["order_id"], r["run_id"], payload.get("product_id") or "", payload)
            elif r["state"] == "deploying":
                change = self.product.change_from_text(payload.get("request_text", ""), payload.get("virtual_now", ""))
                if change:
                    self.pool.submit(self._finish_change, r["order_id"], r["run_id"], payload.get("product_id") or "",
                                     change["version"], payload["virtual_now"])

    def _synthetic(self, order_id, run_id) -> bool:
        return bool(self.s.kv_get(f"synthetic:{run_id}") or self.s.kv_get(f"synthetic_order:{order_id}"))

    def _retrying(self, fn, attempts=5):
        for i in range(attempts):
            try:
                return fn()
            except Exception:
                if i == attempts - 1:
                    raise
                time.sleep(backoff(i, self.cfg.retry_base_s, 30))

    def _world_read(self, order_id, run_id, tool, fn):
        """A bounded retry of one read-only world call. Nothing else is repeated; what the world said is recorded and kept in the error."""
        for attempt in range(1, READ_ATTEMPTS + 1):
            self._own(order_id, run_id)
            try:
                return fn()
            except Superseded:
                raise
            except Exception as e:
                passing = _passing_failure(e)
                again = passing and attempt < READ_ATTEMPTS
                err = self._scrubbed(f"{type(e).__name__}: {e}", run_id)[:300]
                self.s.diag("world.read_failed", {"order": order_id, "tool": tool, "attempt": attempt, "will_retry": again, "err": err})
                if not again:
                    failed = WorldReadFailed(f"world {tool} failed after {attempt} attempt(s): {err}")
                    failed.transient = passing
                    raise failed from None
                self.read_sleep(READ_WAITS[attempt - 1])

    def _retry_until(self, fn, deadline_s, order_id="", run_id=""):
        """mark_build_complete is idempotent (a second call returns the first result), so it is safe to repeat.
        Transient / unavailable / uncertain failures are retried with backoff until the deadline. Anything else (a refusal, whose meaning
        the contract does not document) is retried only cfg.build_refusal_retries times, then fails with the world's own message."""
        end, refusals, attempt = time.time() + deadline_s, 0, 0
        while True:
            attempt += 1
            try:
                return fn()
            except Superseded:
                raise
            except Exception as e:
                transient = isinstance(e, (Transient, Uncertain))
                if not transient:
                    refusals += 1
                give_up = time.time() >= end if transient else refusals > self.cfg.build_refusal_retries
                delay = min(backoff(attempt - 1, self.cfg.retry_base_s, 30), max(0.0, end - time.time()))   # never sleep past the deadline
                self.s.diag("build.retry", {"order": order_id, "attempt": attempt, "class": type(e).__name__, "retryable_until_deadline": transient,
                                            "will_retry": not give_up, "wait_s": 0 if give_up else round(delay, 2),
                                            "err": self._scrubbed(f"{e}", run_id)[:200]})
                if give_up:
                    raise
                time.sleep(delay)

    def _pipeline(self, order_id, run_id, product_id):
        """Week 2 interim: answer every delivery from the brief with deterministic rules. The only world call the contract requires
        before the shift is mark_build_complete; there is no interview and no practice check on this path.
        Every write and the world call are tied to run_id: if another run reuses this order id, this thread stops (Superseded)."""
        def step(state, stage, note="", release=None):
            if not self._set(order_id, state, stage, note, release, run_id=run_id):
                raise Superseded(f"order {order_id} is no longer this run's")
        try:
            found = None
            if self.cfg.discovery:
                step("discovering", "discover", "asking the client's people")
                found = self._discover(order_id, run_id)
            step("building", "build", "answering from the brief; no interview this week" if found is None else f"discovery {found['status']}: {found['questions_used']} questions")
            self.ev.mold(self.product.name.split()[0].lower(), self.product.mold({}) + (INTERVIEW_NOTE + render_discovery(found) + render_record(found.get("requirements")) if found else ""))
            built = self._build_with_pipeline(order_id, run_id, found, step) if self.pipeline is not None else None
            step("deploying", "release")
            relay = self.cfg.transport == "relay"
            if not relay and not self.cfg.public_base_url.startswith("https://"):   # a relative webhook_url would silently never be called
                raise RuntimeError("PUBLIC_BASE_URL must be the public https address of this service")
            commit = built["commit"] if built else self.commit_fn()      # the pipeline's release commit, or the code this worker started with
            version = self.product.version_label("1")
            self._own(order_id, run_id)
            deployed, undeployed = bool(built) and self._app_mode, ""
            if deployed:                                     # run it and see it healthy BEFORE telling the world it is built
                try:
                    new, old = self.deploy.deploy_release(run_id, commit, built["snapshot"], self.product.app, lambda n: self.product.version_label(str(n)),
                                                          built.get("tree_digest"))
                    self.deploy.retire(old)
                    version = new.label
                except DeployError as e:                     # a learning release is still reported, and never as running
                    if isinstance(e, SnapshotChanged) or not self._learning_mode:
                        raise
                    deployed, undeployed = False, "LEARNING RELEASE: deployment FAILED, the released code is not running"
                    self.s.diag("deploy.failed", {"order": order_id, "run": run_id, "err": str(e)[:200]})
            label = "; ".join(x for x in (learning_note(built), undeployed) if x)
            if self.s.kv_get(ACTIVE) == run_id:
                self.s.kv_set(f"serving:{run_id}", True)     # serve before the shift can start
            release = {"version": version, "product_id": product_id, "commit_sha": commit,
                       "repo_url": (built["repo_url"] if built else self.cfg.repo_url) if re.match(r"^https://\S{1,492}$", (built["repo_url"] if built else self.cfg.repo_url) or "") else None,   # the schema takes https or null, never ""
                       "notes": (label + ". " if label else "") + getattr(self.product, "notes", "") + (DEPLOYED_NOTE if deployed else "" if undeployed else PIPELINE_NOTE if built else "")}
            if not relay:                                # over relay the release carries no webhook_url and no endpoints
                release["webhook_url"] = f"{self.cfg.public_base_url}/webhooks/world"
            w = self.world(run_id)

            def report():
                self._own(order_id, run_id)                # re-checked before every attempt: a stale thread makes no further world call
                return w.call("mark_build_complete", {"order_id": order_id, "release": release})
            self._retry_until(report, self.cfg.build_deadline_s, order_id, run_id)
            self._own(order_id, run_id)
            self.ev.release(version, commit, run_id, label or "first release", product=product_id, ledger=(built or {}).get("ledger", "none (no pipeline, no gate)"))
            step("live", "live", label if undeployed else f"{label}; serving" if label else "serving", release=version)
        except PipelineStopped as e:
            self._set(order_id, "failed", "world_unavailable" if getattr(e, "transient", False) else "build", str(e)[:200], run_id=run_id)
        except Superseded as e:
            self.s.diag("pipeline.superseded", {"order": order_id, "run": run_id, "why": str(e)[:200]})
        except Exception as e:  # honest failure, no false success
            err = self._scrubbed(f"{type(e).__name__}: {e}", run_id)
            self.s.diag("pipeline.failed", {"order": order_id, "run": run_id, "err": err[:300]})
            self._set(order_id, "failed", "error", err[:200], run_id=run_id)

    def _build_with_pipeline(self, order_id, run_id, found, step, brief=None, run_key=None):
        """Build the order through the pipeline. Returns the release ({commit, repo_url}); anything but `released` ends the order as failed with
        the state and reason code only (no detail: it may name models or files), and no mark_build_complete is sent."""
        step("building", "pipeline", "building through the pipeline")
        payload = (self.s.get_order(order_id) or {}).get("payload") or {}
        if brief is None:
            brief = payload.get("request_text") if isinstance(payload.get("request_text"), str) else ""
        if found:
            brief += "\n\nInterview findings:\n" + render_discovery(found)
        if self.reference:
            brief += "\n\nOperator reference from earlier attempts (context only, never a client rule; build to the client rules):\n" + self.reference
        if later := [r["text"] for r in ((found or {}).get("requirements") or {}).get("requirements", []) if str(r.get("why_no_rule")).startswith("deferred")]:
            brief += "\n\nOptional for this release. Each may be left out (answer `deferred`, change nothing) unless a change order asks for it. One that is built must be correct and must never act wrongly or harmfully:\n" + "\n".join(f"- {t}" for t in later)
        brief += self._scenario_text(order_id, run_id)
        brief += self._service_tools(order_id, run_id, required=run_key is None)   # a change order keeps its old behaviour
        try:                                                       # fail closed: no pipeline run is started on absent or malformed product inputs
            inputs = resolve_inputs(self.product, brief, found)
        except ProductError as e:
            self.s.diag("pipeline.not_released", {"order": order_id, "run": run_id, "state": "refused", "reason": e.code})
            raise PipelineStopped(f"refused: {e.code}") from None
        slug = re.sub(r"[^a-z0-9]+", "-", self.product.name.split()[0].lower()).strip("-")[:40] or "product"
        # run_key = Core's run id: a new Sim Hours run that reuses an order id is a new build, never the old outcome. resume=True is safe for a fresh run and lets
        # a restarted worker continue a failed or stopped one (a released or refused run returns its recorded outcome).
        out = self.pipeline.run({"product": slug, "order_id": order_id, "run_key": run_key or run_id, "brief": brief, "rules": inputs.rules, "inputs": inputs,
                                   "planted": getattr(self.product, "planted", None)}, resume=True)
        self._own(order_id, run_id)
        self._trace(order_id, found, out)
        if mark := (out.get("release") or {}).get("learning"):
            self.s.diag("release.learning", {"order": order_id, "run": run_id, **mark})
        if out.get("state") != "released":
            self.s.diag("pipeline.not_released", {"order": order_id, "run": run_id, "state": out.get("state"), "reason": out.get("reason")})
            raise PipelineStopped(f"{out.get('state')}: {out.get('reason')}")
        return {**out["release"], **({"ledger": f"ledger/{out['run_id']}.jsonl"} if out.get("run_id") else {})}

    def _scenario_text(self, order_id, run_id) -> str:
        """The world's own instructions for the run: only they say which message kinds and payloads the app will be sent."""
        try:
            view = self._world_read(order_id, run_id, "scenario", lambda: self.world(run_id).call("view", {}, copy="practice"))
            text = ((view or {}).get("scenario") or {}).get("instruction_md")
        except Superseded:
            raise
        except Exception as e:
            self.s.diag("world.scenario_unread", {"order": order_id, "err": self._scrubbed(f"{type(e).__name__}: {e}", run_id)[:200]})
            return ""
        if not isinstance(text, str) or not text.strip():
            return ""
        return ("\n\nHow this world runs the released app (context, never a client rule). Handle exactly the message kinds and payloads it names, "
                "reading the details they leave out with the service tools:\n" + text[:4000])

    def _service_tools(self, order_id, run_id, required=False) -> str:
        """The world's own service tools and input schemas (practice copy) for the builder, so the app calls them by their real names.
        Factory tools are left out. A new product is not built without them (`required`); otherwise the gap is recorded and the build goes on."""
        try:
            listed = (self._world_read(order_id, run_id, "tool inventory", lambda: self.world(run_id).list_tools("practice")) or {}).get("tools") or {}
            tools = {n: v for n, v in listed.items() if isinstance(n, str) and n not in FACTORY_ONLY}
            if not tools:
                raise ValueError("no service tools listed")
        except Superseded:
            raise
        except Exception as e:
            self.s.diag("world.tools_unlisted", {"order": order_id, "err": self._scrubbed(f"{type(e).__name__}: {e}", run_id)[:200]})
            if required:
                raise e if isinstance(e, PipelineStopped) else PipelineStopped("world tool inventory listed no service tools") from None
            return ""
        text = json.dumps(tools, sort_keys=True, default=str)
        return "\n\nWorld service tools (name -> input schema; the app calls them with world.call(name, args)):\n" + text[:12000]   # shortcut: cut at 12k chars, raise if a world lists more

    def _trace(self, order_id, found, out):
        """Which requirement each rule came from and which failed, written once the pipeline has a verdict. Evidence only: it never changes the outcome."""
        try:
            if found:
                ev = json.load(open(out["evidence_path"])) if out.get("evidence_path") else {}
                t = trace(found.get("requirements"), out, ev)
                if t:
                    self.ev.trace(re.sub(r"[^A-Za-z0-9._-]", "_", order_id)[:100].lstrip(".") or "order", t)
        except Exception:                                  # evidence only: whatever is wrong with it, the order's outcome stands
            pass

    def _earlier(self) -> list:
        return [{"id": c["id"], "who": c["who"], "quote": c["text"]} for c in self.carried]

    def _discover(self, order_id, run_id) -> dict:
        """Adaptive discovery (harness/discovery.py). Raises only Superseded, or WorldReadFailed when `view` cannot be read; any other failure leaves a degraded
        result and the order continues. The model gets no tools; the only world effects are `view` (read) and `ask_person` through this method."""
        key = f"discovery:{run_id}:{order_id}"             # per run: a reused order id never inherits another run's findings
        def emit(res):
            try:
                fname = re.sub(r"[^A-Za-z0-9._-]", "_", order_id)[:100].lstrip(".") or "order"
                self.ev.conversation(fname, render_discovery(res).split("\n"))
                self.ev.requirements(fname, res["requirements"])
            except OSError:
                pass                                      # a file that cannot be written never fails the order

        usage, t_start = {"calls": 0, "reported": 0, "input": 0, "output": 0}, time.monotonic()

        def account(res, resumed):
            """One ledger line for the interview. Tokens only as far as the provider reported them; no provider reports a price here."""
            try:
                ledger_dir = getattr(getattr(self.pipeline, "cfg", None), "ledger_dir", None) or os.path.join(self.ev.root, "ledger")
                slug = re.sub(r"[^a-z0-9]+", "-", self.product.name.split()[0].lower()).strip("-")[:40] or "product"
                Ledger(ledger_dir, "discovery-" + re.sub(r"[^A-Za-z0-9._-]", "_", run_id)[:100]).stage({
                    "stage": "discovery", "attempt": order_id, "sim_run": run_id, "order": order_id, "product": slug, "outcome": res["status"],
                    "seconds": round(time.monotonic() - t_start, 2), "questions": res["questions_used"], "model": sorted((res.get("providers") or {}).get("used") or {}),
                    "model_calls": usage["calls"], "tokens": {"input": usage["input"], "output": usage["output"]} if usage["reported"] else None,
                    "tokens_complete": bool(usage["reported"]) and usage["reported"] == usage["calls"] and not resumed, "resumed": resumed, "cost_usd": None})
            except OSError:
                pass

        def done(res):
            self._own(order_id, run_id)                   # a superseded run's thread writes no evidence over the new run's
            res = {**res, "providers": {**(res.get("providers") or {}), **meta}} if meta else res
            new = res.get("items") or []
            res = {**res, "items": [*self.carried, *new]}
            record = release_scope(freeze(res), self.deferrable)
            ruled = {r["id"] for r in record["requirements"] if r.get("rule_id")}      # an answer is replaced only by one that is itself checked
            gone = superseded(self._earlier(), [i for i in new if i["id"] in ruled], res.get("transcript") or [])
            res = {**res, "items": [i for i in res["items"] if i["id"] not in gone], "superseded_carried": sorted(gone), "requirements": retire(record, gone)}    # frozen here, once, and stored with the result: a resume reads it back and never recomputes it
            account(res, bool((saved or {}).get("turns")))
            self.s.kv_set(key, {"items": res["items"], "turns": [{k: v for k, v in t.items() if k != "n"} for t in res["transcript"]], "done": res})
            emit(res)
            try:
                self.s.diag("discovery.result", {"order": order_id, "status": res["status"], "reason": res["stop_reason"], "questions": res["questions_used"],
                                                      "providers": res.get("providers")})
            except OSError:
                pass                                      # a file that cannot be written never fails the order
            return res
        empty, meta, need = {"items": [], "transcript": [], "questions_used": 0}, {}, "DISCOVERY_AGENT_MODEL"
        saved = None
        try:
            saved = self.s.kv_get(key) or {}
            if saved.get("done"):                         # a resumed order never asks again; its files are re-written in case a crash came before them
                prior = saved["done"] if "requirements" in saved["done"] else {**saved["done"], "requirements": freeze(saved["done"])}
                self._own(order_id, run_id)
                emit(prior)
                return prior
            source = self.s.kv_get(f"{key}:source") or self.cfg.discovery_model_source       # fixed for this order: a config change cannot switch it on a restart
            self.s.kv_set(f"{key}:source", source)
            meta["source"] = source
            need = "DISCOVERY_AGENT_MODEL" if source == "agent" else "GEMINI_API_KEY"
            model = self.model or (AgentModel(self.cfg.discovery_agent_model) if source == "agent" and self.cfg.discovery_agent_model else model_from_env() if source == "api" else None)
            plan_fn = getattr(self.product, "plan_questions", None)
            if model is None and plan_fn is None:
                return done({**empty, "status": "skipped", "stop_reason": f"no model configured ({need})"})
            w = RunWorld(self, run_id)

            def read_view():
                pair = self.world(run_id)
                pair.max_retries = 0                      # one retry policy, not two stacked
                return pair.call("view", {}, copy="practice")
            view = self._world_read(order_id, run_id, "view", read_view)
            personas = [p for p in (view.get("personas") or view.get("people") or []) if isinstance(p, dict) and isinstance(p.get("id"), str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,99}", p["id"])]
            personas = [{**p, "name": p.get("name") or p.get("display_name")} for p in personas]
            if not personas:
                return done({**empty, "status": "skipped", "stop_reason": "the world listed no people to ask"})
            brief = "\n\n".join(x for x in (((self.s.get_order(order_id) or {}).get("payload") or {}).get("request_text"), view.get("brief")) if isinstance(x, str) and x)
            told = (view.get("scenario") or {}).get("instruction_md")      # how the app will be run; platform text, so never quotable
            context = told[:4000] if isinstance(told, str) else ""

            def ask(persona_id, question):
                pair = self.world(run_id)
                pair.max_retries = 0                      # never resend a question: a timeout is recorded as unknown, not repeated
                out = pair.call("ask_person", {"persona_id": persona_id, "question": question}, copy="practice")
                if not isinstance(out.get("reply"), str) or not out["reply"].strip():
                    raise ValueError("ask_person answered without a reply")
                return out["reply"]
            t0 = time.monotonic()

            def disc(m, state):                           # one deadline for both stages: the fallback gets only what is left
                return Discovery(m, ask, brief, personas, self.cfg.discovery_max_questions,
                                 max(self.cfg.discovery_deadline_s - (time.monotonic() - t0), 0),
                                 state=state, save=lambda st: self.s.kv_set(key, st),
                                 check=lambda: self._own(order_id, run_id), passthrough=(Superseded,), sleep=self.discovery_sleep, omission=True,
                                 model_retries=2 if hasattr(m, "fallback") else 4,          # with a fallback each attempt already tried two providers
                                 usage=usage, reference=self.reference, earlier=self._earlier(), context=context)
            res = disc(model, saved).run() if model is not None else \
                {**empty, "status": "skipped", "stop_reason": f"no model configured ({need})"}
            if plan_fn is not None and (res["status"] != "complete" or not res.get("informative_answers")):   # models failed or learned nothing
                res = disc(model, self.s.kv_get(key) or {}).fallback(plan_fn(personas)[0], res)
            return done(res)
        except (Superseded, WorldReadFailed):             # no `view`, no interview: the order stops rather than building without one
            raise
        except Exception as e:                            # anything else: the build still goes ahead with what was learned
            kept = {"items": (saved or {}).get("items", []), "transcript": [dict(t, n=i + 1) for i, t in enumerate((saved or {}).get("turns", []))]}
            return done({**kept, "questions_used": len(kept["transcript"]), "status": "degraded", "stop_reason": f"discovery_error:{type(e).__name__}"})

    # ---- change order -------------------------------------------------------------------------
    def _start_change(self, order_id, run_id, product_id, a):
        self.s.diag("change.order", {"order": order_id, "text": a.get("request_text"), "virtual_now": a.get("virtual_now")})
        try:
            change = self.product.change_from_text(a.get("request_text", ""), a.get("virtual_now", ""))
        except Exception as e:                       # e.g. an unreadable virtual_now: never failed, never reported live
            self.s.diag("change.unreadable", {"order": order_id, "err": f"{type(e).__name__}: {e}"[:200],
                                              "virtual_now": a.get("virtual_now"), "text": a.get("request_text")})
            self._set(order_id, "building", "change", f"change order not readable ({type(e).__name__}); previous version still serving", run_id=run_id)
            return
        if change is None:
            self.s.diag("change.unrecognised", {"order": order_id, "text": a.get("request_text"), "virtual_now": a.get("virtual_now")})
            self._set(order_id, "building", "change", "change not recognised; not implemented; previous version still serving", run_id=run_id)
            return
        if self._app_mode:                           # the new version is built and run, not scheduled
            self._set(order_id, "deploying", "change", "rebuilding the change", run_id=run_id)
            self.pool.submit(self._change_app, order_id, run_id, a)
            return
        self.s.add_version_change(a["virtual_now"], change["version"], change["params"], order_id=order_id, run_id=run_id)   # before the ack
        self._set(order_id, "deploying", "change", "version schedule committed", run_id=run_id)
        self.pool.submit(self._finish_change, order_id, run_id, product_id, change["version"], a["virtual_now"])

    def _original_live(self, run_id) -> bool:
        r = (self.s.query("SELECT state FROM orders WHERE run_id=? AND kind='new_product'", (run_id,)) or [None])[0]
        return bool(r and r["state"] == "live")

    def _finish_change(self, order_id, run_id, product_id, version, effective):
        deadline, attempt, last = time.time() + self.cfg.change_deadline_s, 0, ""
        while True:
            try:
                if self.s.version_for(effective, run_id) != version:    # self-check: the lookup really returns the new version
                    raise RuntimeError("version schedule self-check failed")
                if not self._original_live(run_id):
                    raise RuntimeError("build not complete yet")
                w = self.world(run_id)
                label = self.product.version_label(version)
                commit = self.commit_fn()
                self._own(order_id, run_id)
                w.call("report_change_live", {"order_id": order_id, "version": label, "commit_sha": commit})
                self.ev.release(label, commit, run_id, "change order: same commit, the new version activated by the version schedule, no rebuild",
                                product=product_id, ledger="none (no build)")
                if not self._set(order_id, "live", "live", f"version {version} active from {effective}", release=label, run_id=run_id):
                    raise Superseded(f"order {order_id} is no longer this run's")
                return
            except Superseded as e:
                self.s.diag("change.superseded", {"order": order_id, "run": run_id, "why": str(e)[:200]})
                return
            except Exception as e:
                last = f"{type(e).__name__}: {e}"[:200]
                if time.time() >= deadline:
                    self.s.diag("change.failed", {"order": order_id, "err": last})
                    self._set(order_id, "failed", "change", self._scrubbed(last, run_id), run_id=run_id)
                    return
                time.sleep(min(backoff(attempt, self.cfg.retry_base_s, 10), max(0.0, deadline - time.time()))); attempt += 1

    def _change_app(self, order_id, run_id, a):
        """A change order on a deployed product: the mold is the source, so the code is regenerated from the original order plus every change that went live
        and this one, gated by the pipeline, started beside the live version and switched to once healthy. A failure before the report leaves the
        old version serving and tells the world nothing. Change-overs of one run are serialised."""
        with self._dl:
            lock = self._change_locks.setdefault(run_id, threading.Lock())
        started = old = new = None
        reported = False
        with lock:
            try:
                before = self.deploy.live(run_id)
                if not before and not self._learning_mode:
                    raise RuntimeError("no_live_version")
                rows = self.s.query("SELECT order_id, kind, state, payload FROM orders WHERE run_id=? ORDER BY at, rowid", (run_id,))
                orig = next((r for r in rows if r["kind"] == "new_product"), None)
                text = lambda r: json.loads(r["payload"]).get("request_text", "")
                brief = (text(orig) if orig else "") + "".join(f"\n\nChange order:\n{text(r)}" for r in rows
                                                              if r["kind"] == "change" and r["state"] == "live" and r["order_id"] != order_id)
                found = ((self.s.kv_get(f"discovery:{run_id}:{orig['order_id']}") or {}).get("done")) if orig else None

                def step(state, stage, note="", release=None):
                    if not self._set(order_id, state, stage, note, release, run_id=run_id):
                        raise Superseded(f"order {order_id} is no longer this run's")
                built = self._build_with_pipeline(order_id, run_id, found, step, brief=f"{brief}\n\nChange order:\n{a.get('request_text', '')}",
                                                  run_key=f"{run_id}:{order_id}")
                step("deploying", "change", "starting the new version beside the live one")
                new, old = self.deploy.deploy_release(run_id, built["commit"], built["snapshot"], self.product.app,
                                                      lambda n: self.product.version_label(str(n)), built.get("tree_digest"))
                started = new is not before                  # a restart after the switch finds it already live: that one is not ours to stop
                w = self.world(run_id)

                def report():
                    self._own(order_id, run_id)
                    return w.call("report_change_live", {"order_id": order_id, "version": new.label, "commit_sha": built["commit"]})
                self._retry_until(report, self.cfg.change_deadline_s, order_id, run_id)
                reported = True
                if started:
                    self.deploy.retire(old)
                try:
                    self.ev.release(new.label, built["commit"], run_id, "change order: rebuilt from the mold, started beside the previous version, traffic switched after its health check",
                                    product=self.s.kv_get(f"order_product:{orig['order_id']}", "") if orig else "", ledger=built.get("ledger", ""))
                    mark = f"{learning_note(built)}; " if learning_note(built) else ""
                    self._set(order_id, "live", "live", f"{mark}version {new.label} serving", release=new.label, run_id=run_id)
                except Exception as e:                       # the world was told: never undo it
                    self.s.diag("change.record_failed", {"order": order_id, "err": f"{type(e).__name__}: {e}"[:200]})
            except Superseded as e:
                if started and not reported:
                    self.deploy.retire(old)
                self.s.diag("change.superseded", {"order": order_id, "run": run_id, "why": str(e)[:200]})
            except Exception as e:
                if started and not reported:                 # switched but never reported: traffic goes back, the new one drains and stops
                    self.deploy.switch(run_id, old)
                    self.deploy.retire(new)
                err = e.args[0] if isinstance(e, PipelineStopped) else self._scrubbed(f"{type(e).__name__}: {e}", run_id)
                self.s.diag("change.failed", {"order": order_id, "err": str(err)[:200]})
                if not reported:
                    self._set(order_id, "failed", "change", str(err)[:200], run_id=run_id)

    # ---- deliver --------------------------------------------------------------------------------
    def deliver(self, a: dict) -> dict:
        request_id, t0 = str(a["request_id"]), time.time()
        run_id = self._run_for(a)
        rk = scope(run_id or "-", request_id)
        state, res = self.s.begin_request(rk)
        if state == "in_flight":
            row = (self.s.query("SELECT at FROM requests WHERE request_id=?", (rk,)) or [None])[0]
            if row and row["at"] < self.started:
                state, res = self.s.begin_request(rk, reclaim_stale=True)
        if state == "done":
            return self._record(run_id, a, json.loads(res), "repeat", t0)
        if state == "in_flight":
            end = time.time() + self.cfg.deliver_budget_s
            while time.time() < end:
                _, res = self.s.begin_request(rk)
                if res is not None:
                    return self._record(run_id, a, json.loads(res), "repeat", t0)
                time.sleep(0.05)
            return self._record(run_id, a, self._answer(request_id, "deferred", "Still processing the first copy of this request.", self._label(a, run_id)), "repeat", t0)
        fut = self.work_pool.submit(self._handle, a, run_id, request_id)
        try:
            out = fut.result(timeout=self.cfg.deliver_budget_s)
        except FutTimeout:
            out = self._record(run_id, a, self._answer(request_id, "deferred", "Accepted; finishing in the background.", self._label(a, run_id)), "timeout", t0)
        self.s.finish_request(rk, json.dumps(out))
        return out

    def _label(self, a, run_id) -> str:
        if self._app_mode and (h := self.deploy.live(run_id)):
            return h.label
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

    def _record(self, run_id, a, out, disposition, t0, **extra) -> dict:
        """One line in deliveries/<run>.jsonl per answer given (served, rejected, repeat, timeout). A record that cannot be written never changes the answer."""
        try:
            self.ev.delivery(run_id or "unassigned", {
                "request_id": out["request_id"], "product_id": a.get("product_id", ""), "kind": a.get("kind", ""), "virtual_now": a.get("virtual_now", ""),
                "status": out["status"], "served_by_version": out["served_by_version"], "disposition": disposition,
                "seconds": round(time.time() - t0, 3), "summary": out["summary"], **extra})
        except OSError as e:
            self.s.diag("deliveries.write_failed", {"run": run_id, "err": type(e).__name__})
        return out

    def _handle(self, a, run_id, request_id):
        kind, vnow, payload = a.get("kind", ""), a.get("virtual_now", ""), a.get("payload") or {}
        t0 = time.time()
        if not run_id or not self.s.kv_get(f"serving:{run_id}"):
            return self._record(run_id, a, self._answer(request_id, "rejected", "No product is registered to serve this request.", ""), "rejected", t0)
        clauses = ()
        if self._app_mode:
            h = self.deploy.acquire(run_id)
            try:
                return self._handle_app(h, a, run_id, request_id)
            finally:
                if h:
                    self.deploy.release(h)
        try:
            desk = self.desk(run_id)
            r = desk.handle_delivery(kind, request_id, payload, vnow)
            if r is None:
                self.s.diag("deliver.unknown_kind", {"kind": kind, "payload": payload})
                out = self._answer(request_id, "handled", f"No action for kind {kind}.", self._label(a, run_id))
            else:
                clauses = r.clauses
                out = self._answer(request_id, r.status, r.summary, self.product.version_label(r.version))
        except Exception as e:
            self.s.diag("deliver.error", {"request": request_id, "err": f"{type(e).__name__}: {e}"[:300]})
            out = self._answer(request_id, "deferred", "The request could not be completed and nothing is queued; it needs a person.", self._label(a, run_id))
        return self._record(run_id, a, out, "rejected" if out["status"] == "rejected" else "served", t0,
                            clauses=list(clauses), world_calls=self._stash.pop((run_id, request_id), []))

    def _app_budget(self) -> float:
        """Shorter than the deliver budget, so the answer recorded in deliveries/ is the one the caller gets, not a late one."""
        return max(self.cfg.deliver_budget_s - 2, 1)

    def _handle_app(self, h, a, run_id, request_id):
        """The delivery goes to the live version that took the reference, and is answered by it (or deferred): never by two versions."""
        kind, vnow, t0 = a.get("kind", ""), a.get("virtual_now", ""), time.time()
        try:
            if h is None:
                raise RuntimeError("no live version")
            r = h.request({"op": "deliver", "kind": kind, "request_id": request_id, "payload": a.get("payload") or {}, "virtual_now": vnow}, self._app_budget())
            if not isinstance(r, dict) or r.get("status") not in ("handled", "deferred", "rejected"):
                raise ValueError("the app answered with an unknown status")
            out = self._answer(request_id, r["status"], str(r.get("summary", "")), h.label)
        except Exception as e:
            self.s.diag("deliver.error", {"request": request_id, "err": f"{type(e).__name__}: {e}"[:300]})
            summary = ("The live application did not finish this request; it may be partly done. Nothing is queued." if h else
                       "No live application answered this request; nothing is queued.")
            out = self._answer(request_id, "deferred", summary, h.label if h else "")
        return self._record(run_id, a, out, "rejected" if out["status"] == "rejected" else "served", t0, commit=h.commit if h else None)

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
            for run_id in {r["run_id"] for r in self.s.query("SELECT DISTINCT run_id FROM orders")}:
                if self.s.kv_get(f"serving:{run_id}") and not self.s.kv_get(f"synthetic:{run_id}") and not self.s.kv_get(f"ended:{run_id}") and not self._app_mode:
                    try:
                        self.desk(run_id).retry_pending()
                    except Exception as e:
                        self.s.diag("retry_loop.error", {"run": run_id, "err": f"{type(e).__name__}: {e}"[:200]})

    def process_event(self, msg_id: str):
        row = (self.s.query("SELECT body, processed FROM webhook_events WHERE msg_id=?", (msg_id,)) or [None])[0]
        if not row or row["processed"]:
            return
        wrapper = json.loads(row["body"])
        event = json.loads(wrapper["raw"])
        if not isinstance(event, dict) or not isinstance(event.get("data", {}), dict) or not isinstance(event.get("type", ""), str):
            self.s.diag("webhook.malformed", {"id": msg_id, "type": type(event).__name__})       # not an event we can read: recorded, never retried
            self.s.mark_event_processed(msg_id)
            return
        data, etype = event.get("data", {}), event.get("type", "")
        if self._app_mode:
            h = self.deploy.acquire(wrapper["run"])
            if h is None:
                raise RuntimeError("no live version to take the event")      # retried, then replayed after a restart
            try:
                handled = bool((h.request({"op": "event", "type": etype, "data": data, "msg_id": msg_id}, self._app_budget()) or {}).get("handled"))
            finally:
                self.deploy.release(h)
        else:
            handled = self.desk(wrapper["run"]).handle_event(etype, data)
        if not handled:
            self.s.diag("webhook.unknown_type", event)
        self.s.mark_event_processed(msg_id)
