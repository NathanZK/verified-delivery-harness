"""Relay transport: the harness connects OUT to the Sim Hours relay MCP server and works its inbox.

Loop per item: persist the raw item -> ack -> handle (worker pool) -> persist the result -> reply.
The durable table makes every step restart-safe; handlers are idempotent in Core, so a re-offered
or re-handled message never repeats an effect. Item shapes are not documented to us: parse_item is
defensive and every new shape is recorded with diag("relay.shape") for the first live contact.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Callable, Protocol

from harness.core import ACTIVE, Core
from harness.store import Store
from harness.world import describe_error

MAX_OUTPUT = 64 * 1024
MAX_ATTEMPTS = 10
CALL_TOOLS = ("describe", "submit_order", "order_status", "deliver")
TABLE = ("CREATE TABLE IF NOT EXISTS relay_messages(message_id TEXT PRIMARY KEY, kind TEXT, raw TEXT, state TEXT, "
         "output TEXT, error TEXT, attempts INT DEFAULT 0, at REAL, updated REAL)")


class RelayError(Exception):
    pass


class RelayClient(Protocol):
    def call(self, tool: str, args: dict) -> dict: ...


# ---- redaction ------------------------------------------------------------------------------------
_SECRET_KEY = re.compile(r"token|secret|authorization|password|^relay_key$|^api_key$", re.I)


def redact(obj: Any, key: str = "") -> Any:
    """Copy for diagnostics: secret-looking values and the configured relay key are replaced."""
    if isinstance(obj, dict):
        return {k: ("[redacted]" if _SECRET_KEY.search(str(k)) and not isinstance(v, (dict, list)) else redact(v, str(k)))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


def scrub(text: Any, *secrets: str) -> str:
    text = str(text)
    for s in secrets:
        if s:
            text = text.replace(s, "[redacted]")
    return text


# ---- item parsing ---------------------------------------------------------------------------------
@dataclass
class Item:
    message_id: str = ""
    kind: str = ""
    tool: str = ""
    arguments: dict = field(default_factory=dict)
    body: str | None = None
    headers: dict = field(default_factory=dict)


def _path(d: Any, dotted: str) -> Any:
    for p in dotted.split("."):
        if not isinstance(d, dict) or p not in d:
            return None
        d = d[p]
    return d


def _first(d: dict, paths: tuple[str, ...]) -> Any:
    for p in paths:
        v = _path(d, p)
        if v not in (None, ""):
            return v
    return None


def parse_item(raw: Any) -> Item:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return Item()
    if not isinstance(raw, dict):
        return Item()
    if not _first(raw, ("message_id", "id")):
        for k in ("item", "message", "data"):
            if isinstance(raw.get(k), dict):
                raw = raw[k]
                break
    it = Item()
    mid = _first(raw, ("message_id", "id"))
    it.message_id = str(mid) if mid is not None else ""
    it.kind = str(_first(raw, ("kind", "type")) or "").lower()
    it.tool = str(_first(raw, ("tool", "name", "method", "call.tool", "call.name", "params.name", "payload.tool",
                               "payload.name", "request.tool")) or "")
    args = _first(raw, ("arguments", "args", "input", "params.arguments", "call.arguments", "payload.arguments",
                        "request.arguments"))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = None
    it.arguments = args if isinstance(args, dict) else {}
    body = _first(raw, ("body", "payload", "event", "data"))
    it.body = body if isinstance(body, str) else (json.dumps(body) if isinstance(body, (dict, list)) else None)
    h = raw.get("headers")
    it.headers = h if isinstance(h, dict) else {}
    return it


def extract_items(res: Any) -> list:
    """Normalise an inbox_next answer to a list of raw items (empty poll -> [])."""
    if not res:
        return []
    if isinstance(res, list):
        return [x for x in res if x]
    if isinstance(res, dict):
        for k in ("items", "messages", "result"):
            if isinstance(res.get(k), list):
                return [x for x in res[k] if x]
        if "item" in res:
            return [res["item"]] if res["item"] else []
        return [res]
    return [res]


# ---- output sanitation ----------------------------------------------------------------------------
def _strip_nul(o: Any) -> Any:
    if isinstance(o, str):
        return o.replace("\x00", "")
    if isinstance(o, dict):
        return {_strip_nul(k): _strip_nul(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_strip_nul(v) for v in o]
    return o


def _cap_summary(o: Any) -> Any:
    if isinstance(o, dict):
        return {k: (v[:2000] if k == "summary" and isinstance(v, str) else _cap_summary(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [_cap_summary(v) for v in o]
    return o


def sanitize_output(o: Any) -> str:
    """JSON text, NUL-free, within 64 KiB (summary truncated first). Raises RelayError when still too big."""
    s = json.dumps(_strip_nul(o), default=str)
    if len(s.encode()) > MAX_OUTPUT:
        s = json.dumps(_cap_summary(json.loads(s)))
    if len(s.encode()) > MAX_OUTPUT:
        raise RelayError("output too large")
    return s


# ---- rate limiting --------------------------------------------------------------------------------
class Limiter:
    def __init__(self, rate: float = 9.0):
        self.rate, self.tokens, self.t = rate, rate, time.monotonic()
        self.lock = threading.Lock()

    def acquire(self, stop: threading.Event | None = None):
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.rate, self.tokens + (now - self.t) * self.rate)
                self.t = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                wait = (1 - self.tokens) / self.rate
            if stop is not None:
                if stop.wait(wait):
                    return
            else:
                time.sleep(wait)


# ---- production client ----------------------------------------------------------------------------
def _parse_result(res: Any, key: str) -> dict:
    text = "".join(getattr(c, "text", "") or "" for c in (getattr(res, "content", None) or []))
    if getattr(res, "isError", False):
        raise RelayError(scrub(text or "relay tool error", key)[:500])
    data = getattr(res, "structuredContent", None)
    if data is None:
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {"text": text}
    return data if isinstance(data, dict) else {"result": data}


class McpRelayClient:
    """One MCP session in a dedicated thread/event loop, reconnecting with jittered exponential backoff."""

    def __init__(self, url: str, key: str, on_tools: Callable[[dict], None] | None = None,
                 diag: Callable[[str, Any], None] | None = None):
        self.url, self.key, self.on_tools, self.diag = url, key, on_tools, diag or (lambda k, p: None)
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._stopping = False
        self._session = None
        self._broken: asyncio.Event | None = None
        self._thread = threading.Thread(target=self._loop.run_until_complete, args=(self._run(),), daemon=True, name="relay-mcp")
        self._thread.start()

    async def _run(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        self._broken = asyncio.Event()
        delay = 1.0
        while not self._stopping:
            try:
                async with streamablehttp_client(self.url, headers={"Authorization": f"Bearer {self.key}"}) as (r, w, _):
                    async with ClientSession(r, w) as s:
                        await s.initialize()
                        listed = await s.list_tools()
                        if self.on_tools:
                            self.on_tools({t.name: t.inputSchema for t in listed.tools})
                        self._session, delay = s, 1.0
                        self._ready.set()
                        await self._broken.wait()
            except Exception as e:
                self.diag("relay.connect_error", {"err": scrub(describe_error(e), self.key)[:300]})
            self._session = None
            self._ready.clear()
            self._broken.clear()
            if not self._stopping:
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 30.0)

    async def _acall(self, tool, args):
        try:
            return await self._session.call_tool(tool, args, read_timeout_seconds=timedelta(seconds=60))
        except Exception as e:
            self._broken.set()
            raise RelayError(scrub(describe_error(e), self.key)[:300]) from None

    def call(self, tool: str, args: dict) -> dict:
        if not self._ready.wait(30):
            raise RelayError("relay not connected")
        fut = asyncio.run_coroutine_threadsafe(self._acall(tool, args), self._loop)
        try:
            res = fut.result(75)
        except RelayError:
            raise
        except Exception as e:
            raise RelayError(scrub(describe_error(e), self.key)[:300]) from None
        return _parse_result(res, self.key)

    def close(self):
        self._stopping = True
        if self._broken is not None:
            self._loop.call_soon_threadsafe(self._broken.set)


# ---- the runner -----------------------------------------------------------------------------------
class RelayRunner:
    def __init__(self, core: Core, store: Store, cfg, client_factory: Callable[[], RelayClient] | None = None):
        self.core, self.s, self.cfg = core, store, cfg
        self.key = getattr(cfg, "relay_key", "") or ""
        self.client = (client_factory or self._default_client)()
        if hasattr(self.client, "on_tools"):
            self.client.on_tools = self.record_tools
        self.output_is_string = False
        self.stop_ev = threading.Event()
        self.pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix="relay-work")  # deliveries may wait up to deliver_budget_s each
        self.threads: list[threading.Thread] = []
        self.poll_limit, self.reply_limit = Limiter(), Limiter()
        self._active: set[str] = set()
        self._mu = threading.Lock()
        self._shapes: set = set()
        with self.s._lock:
            self.s.db.execute(TABLE)

    def _default_client(self):
        return McpRelayClient(self.cfg.relay_url, self.key, diag=self.s.diag)

    # -- small helpers ------------------------------------------------------------------------------
    def _diag(self, kind, payload):
        try:
            self.s.diag(kind, redact(json.loads(scrub(json.dumps(payload, default=str), self.key))))
        except Exception:
            pass

    def _row(self, mid):
        with self.s._lock:
            return self.s.db.execute("SELECT * FROM relay_messages WHERE message_id=?", (mid,)).fetchone()

    def _sql(self, sql, args=()):
        with self.s._lock:
            return self.s.db.execute(sql, args)

    # -- schema discovery ---------------------------------------------------------------------------
    def record_tools(self, tools: dict):
        self._diag("relay.tools", tools)
        props = lambda t: ((tools.get(t) or {}).get("properties") or {})
        want = {"endpoint_inbox_next": ("wait_s",), "endpoint_inbox_ack": ("message_id",),
                "endpoint_reply": ("message_id", "output", "error")}
        missing = [f"{t}.{p}" for t, ps in want.items() for p in ps if p not in props(t)]
        if missing:
            self._diag("relay.schema_mismatch", {"missing": missing})
        self.output_is_string = (props("endpoint_reply").get("output") or {}).get("type") == "string"

    # -- lifecycle ----------------------------------------------------------------------------------
    def start(self):
        self.recover()
        n = max(1, min(4, int(getattr(self.cfg, "relay_pollers", 2))))
        specs = [(self._poll_loop, f"relay-poll-{i}") for i in range(n)] + [(self._retry_loop, "relay-retry")]
        for fn, name in specs:
            t = threading.Thread(target=fn, daemon=True, name=name)
            t.start()
            self.threads.append(t)

    def stop(self):
        self.stop_ev.set()
        for t in self.threads:
            t.join(2)
        self.pool.shutdown(wait=False, cancel_futures=True)
        if hasattr(self.client, "close"):
            self.client.close()

    def recover(self):
        with self.s._lock:
            rows = self.s.db.execute("SELECT message_id, raw, state FROM relay_messages WHERE state IN ('received','done')").fetchall()
        for r in rows:
            if r["state"] == "received":
                self.pool.submit(self._guard, self._handle_and_reply, parse_item(r["raw"]))
            else:
                self.pool.submit(self._guard, self._send_stored, r["message_id"])

    def _guard(self, fn, *a):
        try:
            return fn(*a)
        except Exception as e:
            self._diag("relay.worker_error", {"err": f"{type(e).__name__}: {e}"[:300]})

    # -- loops --------------------------------------------------------------------------------------
    def _poll_loop(self):
        delay, wait = 1.0, int(getattr(self.cfg, "relay_wait_s", 20))
        while not self.stop_ev.is_set():
            self.poll_limit.acquire(self.stop_ev)
            try:
                res = self.client.call("endpoint_inbox_next", {"wait_s": wait})
                delay = 1.0
            except Exception as e:
                self._diag("relay.poll_error", {"err": str(e)[:300]})
                self.stop_ev.wait(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 30.0)
                continue
            for raw in extract_items(res):
                self.pool.submit(self._guard, self.process_item, raw)

    def _retry_loop(self):
        while not self.stop_ev.wait(1.0):
            self._guard(self.retry_pending)

    def retry_pending(self, force: bool = False):
        now = time.time()
        with self.s._lock:
            rows = self.s.db.execute("SELECT message_id, attempts, updated FROM relay_messages WHERE state='done' AND attempts<?",
                                     (MAX_ATTEMPTS,)).fetchall()
        for r in rows:
            if force or now - (r["updated"] or 0) >= min(2 ** r["attempts"], 30):
                self._send_stored(r["message_id"])

    # -- item processing ----------------------------------------------------------------------------
    def process_item(self, raw: Any, inline: bool = True):
        """Persist -> ack -> handle -> persist result -> reply. inline=False hands the handling to the worker pool."""
        item = parse_item(raw)
        shape = (item.kind, tuple(sorted(raw)) if isinstance(raw, dict) else type(raw).__name__)
        if shape not in self._shapes:
            self._shapes.add(shape)
            self._diag("relay.shape", {"kind": item.kind, "keys": list(shape[1]) if isinstance(shape[1], tuple) else shape[1], "sample": raw})
        if not item.message_id:
            self._diag("relay.malformed", {"raw": raw})
            return
        mid = item.message_id
        now = time.time()
        with self.s._lock:
            inserted = self.s.db.execute(
                "INSERT OR IGNORE INTO relay_messages(message_id,kind,raw,state,at,updated) VALUES(?,?,?,?,?,?)",
                (mid, item.kind, json.dumps(raw, default=str), "received", now, now)).rowcount == 1
        row = None if inserted else self._row(mid)
        self._ack(mid)
        if row is not None and row["state"] in ("done", "replied"):
            self._send_stored(mid)
            return
        if inline:
            self._handle_and_reply(item)
        else:
            self.pool.submit(self._guard, self._handle_and_reply, item)

    def _ack(self, mid):
        self.poll_limit.acquire(self.stop_ev)
        try:
            self.client.call("endpoint_inbox_ack", {"message_id": mid})
        except Exception as e:
            self._diag("relay.ack_error", {"message_id": mid, "err": str(e)[:200]})

    def _handle_and_reply(self, item: Item):
        mid = item.message_id
        with self._mu:
            if mid in self._active:
                return
            self._active.add(mid)
        try:
            row = self._row(mid)
            if row is not None and row["state"] != "received":
                return self._send_stored(mid)
            try:
                out, err = sanitize_output(self.dispatch(item)), None
            except Exception as e:
                out, err = None, scrub(f"{e}" or type(e).__name__, self.key)[:500]
                if isinstance(e, RelayError) and "too large" in err:
                    self._diag("relay.output_too_large", {"message_id": mid})
            self._sql("UPDATE relay_messages SET state='done', output=?, error=?, updated=? WHERE message_id=?",
                      (out, err, time.time(), mid))
            self._send_stored(mid)
        finally:
            with self._mu:
                self._active.discard(mid)

    def _send_stored(self, mid):
        row = self._row(mid)
        if row is None or row["state"] not in ("done", "replied"):
            return
        if row["error"] is not None:
            args = {"message_id": mid, "error": row["error"]}
        else:
            out = json.loads(row["output"])
            args = {"message_id": mid, "output": row["output"] if self.output_is_string else out}
        self.reply_limit.acquire(self.stop_ev)
        try:
            self.client.call("endpoint_reply", args)
        except Exception as e:
            n = (row["attempts"] or 0) + 1
            self._sql("UPDATE relay_messages SET attempts=?, updated=? WHERE message_id=?", (n, time.time(), mid))
            self._diag("relay.reply_gave_up" if n >= MAX_ATTEMPTS else "relay.reply_error", {"message_id": mid, "attempts": n, "err": str(e)[:200]})
            return
        if row["state"] == "done":
            self._sql("UPDATE relay_messages SET state='replied', updated=? WHERE message_id=?", (time.time(), mid))

    # -- routing ------------------------------------------------------------------------------------
    def dispatch(self, it: Item) -> Any:
        if it.kind == "call":
            return self._call_tool(it, it.tool)
        if it.kind == "health":
            return self.core.describe()
        if it.kind == "webhook":
            return self._webhook(it)
        if it.kind == "probe":
            if it.tool in ("", "describe"):
                return self.core.describe()
            if it.tool == "order_status":
                return self._call_tool(it, "order_status")
            self._diag("relay.probe_unhandled", {"message_id": it.message_id, "tool": it.tool, "arguments": it.arguments})
            raise RuntimeError("probe not supported")
        self._diag("relay.unknown_kind", {"message_id": it.message_id, "kind": it.kind})
        raise RuntimeError(f"unknown kind: {it.kind or 'none'}")

    def _call_tool(self, it: Item, tool: str):
        a = it.arguments

        def need(*names):
            for n in names:
                if a.get(n) in (None, ""):
                    raise RuntimeError(f"missing argument {n}")
        if tool == "describe":
            return self.core.describe()
        if tool == "order_status":
            need("order_id")
            return self.core.order_status(str(a["order_id"]))
        if tool == "submit_order":
            need("order_id", "run_id")
            return self.core.submit_order(dict(
                order_id=a["order_id"], run_id=a["run_id"], kind=a.get("kind", "new_product"), product_id=a.get("product_id"),
                client_name=a.get("client_name", ""), request_text=a.get("request_text", ""), world=a.get("world") or {},
                virtual_now=a.get("virtual_now", "")))
        if tool == "deliver":
            need("request_id")
            return self.core.deliver(dict(
                request_id=a["request_id"], product_id=a.get("product_id", ""), kind=a.get("kind", ""),
                virtual_now=a.get("virtual_now", ""), payload=a.get("payload") or {}))
        self._diag("relay.unknown_tool", {"message_id": it.message_id, "tool": tool, "raw": self._row(it.message_id)["raw"][:2000]})
        raise RuntimeError("unknown tool")

    def _webhook(self, it: Item):
        try:
            ev = json.loads(it.body or "")
        except ValueError:
            ev = None
        if not isinstance(ev, dict) or not ev.get("type"):
            self._diag("relay.webhook_bad_body", {"message_id": it.message_id, "body": (it.body or "")[:500]})
            raise RuntimeError("webhook body is not JSON with a type")
        run = self.s.kv_get(ACTIVE)
        if not run:
            self._diag("relay.webhook_no_run", {"message_id": it.message_id, "type": ev.get("type")})
            raise RuntimeError("no active run")
        wid = next((v for k, v in it.headers.items() if str(k).lower() == "webhook-id" and v), None) or it.message_id
        self.core.accept_webhook(str(wid), run, it.body)
        return {"ok": True}
