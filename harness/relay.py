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
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Protocol

from harness.core import ACTIVE, Core
from harness.store import Store
from harness.world import describe_error

_mono, _wall = time.monotonic, time.time     # patchable clocks for the timing instrumentation (durations use _mono)
LONG_POLL_S = 1.0       # a poll in flight at least this long counts as a held long poll (diagnostics only)
MAX_OUTPUT = 64 * 1024
MAX_ATTEMPTS = 10
CALL_TOOLS = ("describe", "submit_order", "order_status", "deliver")
TABLE = ("CREATE TABLE IF NOT EXISTS relay_messages(message_id TEXT PRIMARY KEY, kind TEXT, raw TEXT, state TEXT, "
         "output TEXT, error TEXT, attempts INT DEFAULT 0, at REAL, updated REAL, timeline TEXT, done_at REAL, replied_at REAL)")
NEW_COLS = (("timeline", "TEXT"), ("done_at", "REAL"), ("replied_at", "REAL"))    # added to databases made before the instrumentation


def migrate(db):
    """Add any missing instrumentation columns. Errors propagate: a half-migrated table must stop startup, not fail messages later."""
    have = {r[1] for r in db.execute("PRAGMA table_info(relay_messages)")}
    for col, typ in NEW_COLS:
        if col not in have:
            db.execute(f"ALTER TABLE relay_messages ADD COLUMN {col} {typ}")
    have = {r[1] for r in db.execute("PRAGMA table_info(relay_messages)")}
    missing = [c for c, _ in NEW_COLS if c not in have]
    if missing:
        raise RuntimeError(f"relay_messages migration incomplete, missing columns: {missing}")


class RelayError(Exception):
    pass


class HandlerError(RuntimeError):
    """A handler failure with the machine-readable `code` the relay's endpoint_reply.error object requires."""
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


ERROR_CODE = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")      # endpoint_reply.error.code pattern, from the relay's own schema (relay.tools)


def error_json(e: Exception, key: str = "") -> str:
    """The stored form of a handler failure: JSON {code, message} (message <= 500 chars, relay key scrubbed)."""
    code = getattr(e, "code", None)
    if not (isinstance(code, str) and ERROR_CODE.match(code)):
        code = "output_too_large" if isinstance(e, RelayError) and "too large" in str(e) else "handler_error"
    return json.dumps({"code": code, "message": scrub(f"{e}" or type(e).__name__, key)[:500]})


def error_object(stored: str, key: str = "") -> dict:
    """The endpoint_reply `error` argument for a stored error. Rows written before this format hold a bare string."""
    try:
        d = json.loads(stored)
    except (TypeError, ValueError):
        d = None
    if isinstance(d, dict) and isinstance(d.get("code"), str) and ERROR_CODE.match(d["code"]):
        return {"code": d["code"], "message": scrub(d.get("message") or "", key)[:500]}
    return {"code": "handler_error", "message": scrub(stored, key)[:500]}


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


# ---- the relay's own tool documentation (diagnostic metadata) -------------------------------------
_OPAQUE = [re.compile(p, re.I) for p in (
    r"swrelay\.v1\.[A-Za-z0-9_.\-]+", r"bearer\s+[A-Za-z0-9_.\-+/=]{8,}",
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",          # session / run / message ids in uuid form
    r"\b[0-9a-f]{32,}\b", r"\b[A-Za-z0-9_\-+/=]{40,}\b",                       # long opaque strings (tokens, keys)
    r"\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+", r"\b(?:sk|ghp|gho|xox[a-z])[-_][A-Za-z0-9_\-]{16,}",           # JWTs, prefixed API tokens
    r"(?:api[_-]?key|token|secret|password)\s*[=:]\s*\S+")]
DOC_MAX_TOOLS, DOC_TEXT, DOC_SCHEMA = 30, 1500, 1500


def _clean(text: Any, key: str, limit: int) -> str:
    t = scrub(text, key)
    for rx in _OPAQUE:
        t = rx.sub("[redacted]", t)
    return t[:limit]


def tool_docs(tools: Any, key: str = "") -> list:
    """What the relay says about its own tools (name, description, annotations, output schema), bounded and scrubbed, for a diagnostic.
    Input schemas are recorded elsewhere (relay.tools). Never raises."""
    out = []
    for t in list(tools or [])[:DOC_MAX_TOOLS]:
        try:
            ann = getattr(t, "annotations", None)
            ann = ann.model_dump(exclude_none=True) if hasattr(ann, "model_dump") else ann if isinstance(ann, dict) else {}
            ann = {_clean(k, key, 40): (v if isinstance(v, (bool, int, float)) else _clean(v, key, 120))
                   for k, v in list(ann.items())[:12] if isinstance(v, (bool, int, float, str))}
            schema = getattr(t, "outputSchema", None)
            out.append({"name": re.sub(r"[^A-Za-z0-9_.\-]", "?", _clean(getattr(t, "name", ""), key, 64)),
                        "title": _clean(getattr(t, "title", "") or "", key, 120),
                        "description": _clean(getattr(t, "description", "") or "", key, DOC_TEXT),
                        "annotations": ann,
                        "has_output_schema": schema is not None,
                        "output_schema": _clean(json.dumps(schema, default=str, sort_keys=True), key, DOC_SCHEMA) if schema is not None else None})
        except Exception:
            out.append({"name": "?", "error": "unreadable tool entry"})
    return out


# ---- item parsing ---------------------------------------------------------------------------------
@dataclass
class Item:
    message_id: str = ""
    kind: str = ""
    tool: str = ""
    arguments: dict = field(default_factory=dict)
    body: str | None = None
    headers: dict = field(default_factory=dict)
    delivery: Any = None
    raw: dict = field(default_factory=dict)          # the (unwrapped) item, for webhook extraction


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
    it.delivery = raw.get("delivery")
    it.raw = raw
    return it


# ---- webhook items ----------------------------------------------------------------------------------
WEBHOOK_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")      # webhook_id pattern from the relay's run_webhook_send schema


def _as_obj(v: Any) -> dict | None:
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return None
    return v if isinstance(v, dict) else None


def _complete_event(e: Any) -> dict | None:
    """{type, timestamp, data} with a non-empty string type and an object `data` (timestamp optional, a string if present)."""
    if not isinstance(e, dict):
        return None
    t, d, ts = e.get("type"), e.get("data"), e.get("timestamp")
    if not (isinstance(t, str) and t and len(t) <= 64 and isinstance(d, dict) and (ts is None or isinstance(ts, str))):
        return None
    return {"type": t, **({"timestamp": ts} if ts is not None else {}), "data": d}


@dataclass
class WebhookEvent:
    body: str                 # JSON text of the event, as core.accept_webhook stores it
    webhook_id: str


def extract_webhook(it: Item) -> WebhookEvent | None:
    """The event carried by a `webhook` item, or None when no supported shape holds a complete one.
    Earlier shapes first (top-level body/payload/event/data with a `type`), then the event inside `args` (whole, or as
    args.body / args.payload / args.event), then a top-level `type` + `data` beside the item's own `kind`.
    Shapes added after the first live contact must carry an object `data`; the earlier ones keep their original leniency."""
    raw, args = it.raw if isinstance(it.raw, dict) else {}, {}
    if isinstance(raw.get("args"), dict):
        args = raw["args"]
    body, newer = None, False
    legacy = _as_obj(it.body)
    if legacy and legacy.get("type"):
        body = it.body
    if body is None:
        newer = True
        cands = [_as_obj(args.get(k)) for k in ("body", "payload", "event")] + [args if args.get("type") else None]
        if raw.get("kind") and raw.get("type") and raw.get("type") != raw.get("kind"):
            cands.append({"type": raw.get("type"), "timestamp": raw.get("timestamp"), "data": raw.get("data")})
        ev = next((c for c in map(_complete_event, cands) if c), None)
        if ev is None:
            return None
        body = json.dumps(ev)
    # Earlier shapes: the top-level webhook-id header, else the message id (unchanged). Newer shapes also look in args.headers,
    # then in an args.webhook_id / top-level webhook_id envelope field, before the message id.
    headers = {**(args.get("headers") if newer and isinstance(args.get("headers"), dict) else {}), **it.headers}
    wid = next((str(v) for k, v in headers.items() if str(k).lower() == "webhook-id" and v), None)
    for src in ((args.get("webhook_id"), raw.get("webhook_id")) if newer else ()):
        if wid is None and isinstance(src, str) and WEBHOOK_ID.match(src):
            wid = src
    return WebhookEvent(body, wid or it.message_id)


def _deadline_wall(raw: Any) -> float | None:
    d = raw if isinstance(raw, dict) else {}
    ms = d.get("deadline_ms")
    if isinstance(ms, (int, float)) and not isinstance(ms, bool):
        return ms / 1000
    iso = d.get("deadline")
    if isinstance(iso, str):
        try:
            dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
            return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()      # a zone-less deadline is read as UTC
        except ValueError:
            return None
    return None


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
        self._mu, self._running, self._queued, self._last = threading.Lock(), {}, 0, threading.local()   # diagnostics only
        self._thread = threading.Thread(target=self._loop.run_until_complete, args=(self._run(),), daemon=True, name="relay-mcp")
        self._thread.start()

    async def _run(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        delay = 1.0
        while not self._stopping:
            broken = self._broken = asyncio.Event()      # one per session: a late failure of an old session cannot end a newer one
            try:
                async with streamablehttp_client(self.url, headers={"Authorization": f"Bearer {self.key}"}) as (r, w, _):
                    async with ClientSession(r, w) as s:
                        await s.initialize()
                        listed = await s.list_tools()
                        if self.on_tools:
                            self.on_tools({t.name: t.inputSchema for t in listed.tools})
                        try:                                           # the same response, once per session: the relay's own description of its tools
                            self.diag("relay.tool_docs", {"tools": tool_docs(listed.tools, self.key)})
                        except Exception:
                            pass
                        self._session, delay = s, 1.0
                        self._ready.set()
                        if not self._stopping:
                            await broken.wait()
            except Exception as e:
                self.diag("relay.connect_error", {"err": scrub(describe_error(e), self.key)[:300]})
            self._session = None
            self._ready.clear()
            if not self._stopping:
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 30.0)

    async def _acall(self, tool, args, t_submit=None, box=None):
        with self._mu:
            self._queued -= 1
            self._running[tool] = self._running.get(tool, 0) + 1
        if box is not None:
            box["loop_wait_s"] = round(_mono() - t_submit, 6)     # submit -> coroutine running: client event-loop queueing
        t = _mono()
        session, broken = self._session, self._broken
        try:
            if session is None:
                raise RelayError("relay not connected")
            return await session.call_tool(tool, args, read_timeout_seconds=timedelta(seconds=60))
        except Exception as e:
            if session is not None:
                broken.set()
            raise RelayError(scrub(describe_error(e), self.key)[:300]) from None
        finally:
            if box is not None:
                box["call_total_s"] = round(_mono() - t, 6)       # whole call_tool: SDK hand-off + transport + network + relay server
            with self._mu:
                self._running[tool] -= 1

    def snapshot(self) -> dict:
        """Diagnostics: calls running on the session loop (by tool) and calls submitted but not yet started."""
        with self._mu:
            return {"running": {k: v for k, v in self._running.items() if v}, "queued": self._queued}

    def last_call(self) -> dict | None:
        """Timing of the calling thread's most recent call (a copy, safe to serialise)."""
        return getattr(self._last, "info", None)

    def call(self, tool: str, args: dict) -> dict:
        box: dict = {}
        t0 = _mono()
        try:
            if not self._ready.wait(30):
                raise RelayError("relay not connected")
            box["ready_wait_s"] = round(_mono() - t0, 6)
            with self._mu:
                self._queued += 1
            try:
                fut = asyncio.run_coroutine_threadsafe(self._acall(tool, args, _mono(), box), self._loop)
            except BaseException:
                with self._mu:
                    self._queued -= 1
                raise
            try:
                res = fut.result(75)
            except RelayError:
                raise
            except Exception as e:
                raise RelayError(scrub(describe_error(e), self.key)[:300]) from None
            return _parse_result(res, self.key)
        finally:
            box["client_total_s"] = round(_mono() - t0, 6)
            self._last.info = dict(box)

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
        self._replying: set[str] = set()                   # message ids with an endpoint_reply request in flight from this worker
        self._mu = threading.Lock()
        self._shapes: set = set()
        self.proc = uuid.uuid4().hex[:8]                    # monotonic stamps are comparable only within one proc
        self._polls: dict[int, dict] = {}                   # polls in flight (diagnostics)
        self._poll_hist: deque = deque(maxlen=64)
        self._poll_seq, self._pl = 0, threading.Lock()
        self._tlines: dict[str, dict] = {}                  # per-message append-only stage events (diagnostics)
        self._tmu = threading.Lock()
        with self.s._lock:
            self.s.db.execute(TABLE)
            migrate(self.s.db)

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

    # -- timing instrumentation: append-only, never raises, never changes behaviour ---------------------
    def _load_events(self, mid) -> list:
        try:
            row = self._row(mid)
            tl = json.loads(row["timeline"]) if row is not None and row["timeline"] else {}
            return list(tl.get("events") or [])
        except Exception:
            return []

    def _tl(self, mid) -> dict:
        with self._tmu:
            tl = self._tlines.get(mid)
        if tl is None:
            events = self._load_events(mid)                 # history of earlier deliveries/restarts is kept
            with self._tmu:
                ok = sum(1 for e in events if e.get("stage") == "reply_end" and e.get("ok"))       # successes already in the history
                tl = self._tlines.setdefault(mid, {"events": events, "open": 0, "flushed": ok, "ok_total": ok})
                if len(self._tlines) > 1000:                # evict the oldest entry with no reply in flight
                    idle = next((k for k, v in self._tlines.items() if k != mid and v["open"] <= 0), None)
                    if idle is not None:
                        del self._tlines[idle]
        return tl

    def _seq(self, mid, stage) -> int:
        """Next attempt number for a stage, allocated atomically so concurrent attempts never share one."""
        try:
            tl = self._tl(mid)
            with self._tmu:
                seq = tl.setdefault("seq", {})
                if stage not in seq:                        # continue after the highest number already used (events may be trimmed)
                    seq[stage] = max((e.get("n") or 0 for e in tl["events"] if e.get("stage") in (stage, f"{stage}_start")), default=0)
                seq[stage] += 1
                return seq[stage]
        except Exception:
            return 0

    def _mark(self, mid, stage, n=None, **extra):
        try:
            tl = self._tl(mid)
            with self._tmu:
                tl["events"].append({"stage": stage, "n": n, "mono": _mono(), "wall": _wall(), "proc": self.proc, **extra})
                if stage == "reply_end" and extra.get("ok"):
                    tl["ok_total"] = tl.get("ok_total", 0) + 1     # monotonic: the event list below may be trimmed
                if len(tl["events"]) > 200:
                    del tl["events"][:50]
        except Exception:
            pass

    def _persist(self, mid):
        """Write the current event list to the row, so a hang or crash leaves the stages reached so far."""
        try:
            with self._tmu:
                tl = self._tlines.get(mid)
                blob = json.dumps({"events": list(tl["events"])}, default=str) if tl else None
            if blob:
                self._sql("UPDATE relay_messages SET timeline=? WHERE message_id=?", (blob, mid))
        except Exception:
            pass

    def _open(self, mid, d):
        try:
            tl = self._tl(mid)
            with self._tmu:
                tl["open"] = max(0, tl["open"] + d)
        except Exception:
            pass

    def _poll_begin(self):
        try:
            with self._pl:
                self._poll_seq += 1
                pid = self._poll_seq
                self._polls[pid] = {"id": pid, "mono": _mono(), "wall": _wall(), "poller": threading.current_thread().name}
            return pid
        except Exception:
            return None

    def _poll_end(self, pid, items, ok):
        try:
            with self._pl:
                p = self._polls.pop(pid, None)
                if p:
                    self._poll_hist.append({**p, "end_mono": _mono(), "end_wall": _wall(), "items": items, "ok": ok})
        except Exception:
            pass

    def _polls_ended_since(self, t0) -> list:
        try:
            now = _mono()
            with self._pl:
                return [{"id": p["id"], "ended_before_call_end_s": round(now - p["end_mono"], 6), "ok": p["ok"], "items": p["items"]}
                        for p in self._poll_hist if p["end_mono"] >= t0][-8:]
        except Exception:
            return []

    def _ctx(self) -> dict:
        try:
            now = _mono()
            with self._pl:
                ages = sorted(((now - p["mono"], p["id"]) for p in self._polls.values()), reverse=True)
            oldest = round(ages[0][0], 6) if ages else None
            snap = self.client.snapshot() if hasattr(self.client, "snapshot") else None
            return {"pollers_alive": sum(t.is_alive() for t in self.threads if t.name.startswith("relay-poll")),
                    "polls_in_flight": len(ages), "oldest_poll_age_s": oldest,
                    "polls": [{"id": i, "age_s": round(a, 6)} for a, i in ages[:4]],
                    "long_poll_in_progress": oldest is not None and oldest >= LONG_POLL_S, "client": snap}
        except Exception:
            return {}

    def _timed(self, mid, stage, tool, args, limiter, dn=None):
        """client.call with <stage>_start/_end events. Each call is its own attempt (n); start is stamped after the rate limiter."""
        n = self._seq(mid, stage)
        t = _mono()
        limiter.acquire(self.stop_ev)
        ctx = self._ctx()
        ctx["limiter_wait_s"] = round(_mono() - t, 6)
        t_call = _mono()
        if stage == "reply":
            self._open(mid, 1)
        self._mark(mid, f"{stage}_start", n=n, dn=dn, ctx=ctx)
        self._persist(mid)
        err = None
        try:
            return self.client.call(tool, args)
        except BaseException as e:
            err = type(e).__name__
            raise
        finally:
            try:
                info = self.client.last_call() if hasattr(self.client, "last_call") else None
            except Exception:
                info = None
            self._mark(mid, f"{stage}_end", n=n, dn=dn, client=info, ok=err is None, err=err, polls_ended=self._polls_ended_since(t_call))
            if stage == "reply":
                self._open(mid, -1)
            self._persist(mid)

    def _flush(self, mid, gave_up=False):
        """After a successful reply (or giving up): one relay.timing diagnostic once no reply attempt is still in flight."""
        try:
            tl = self._tl(mid)
            with self._tmu:
                if tl["open"] > 0:
                    return                                  # a later attempt will flush; nothing is overwritten meanwhile
                events = list(tl["events"])                 # the entry stays (evicted by cap): a concurrent redelivery keeps writing to it
                n_ok = tl.get("ok_total", 0)
                if n_ok <= tl["flushed"] and not gave_up:
                    return                                  # nothing new since the last summary
                tl["flushed"] = n_ok
            cur = [e for e in events if e.get("proc") == self.proc]
            starts = lambda st: {e["n"]: e for e in cur if e["stage"] == f"{st}_start"}
            ends = lambda st: [e for e in cur if e["stage"] == f"{st}_end"]
            attempts = lambda st: [{"n": e["n"], "delivery_n": s.get("dn"), "s": round(e["mono"] - s["mono"], 6), "start_wall": s["wall"],
                                    "ctx": s.get("ctx"), "client": e.get("client"), "ok": e.get("ok"), "err": e.get("err"),
                                    "polls_ended": e.get("polls_ended")}
                                   for e in ends(st) for s in [starts(st).get(e["n"])] if s]
            recv = [e for e in events if e["stage"] == "received"]
            cur_recv = [e for e in cur if e["stage"] == "received"]
            acks, replies = attempts("ack"), attempts("reply")
            ack_start = {e["dn"]: e for e in cur if e["stage"] == "ack_start"}
            dsp = starts("dispatch")
            deliveries = [{"n": e["n"], "delivery": e.get("delivery"), "wall": e["wall"], "proc": e.get("proc"),
                           "to_ack_s": (round(ack_start[e["n"]]["mono"] - e["mono"], 6)
                                        if e.get("proc") == self.proc and e["n"] in ack_start else None)} for e in recv]
            ok_replies = [e for e in ends("reply") if e.get("ok")]
            last = ok_replies[-1] if ok_replies else None
            row = self._row(mid)
            raw = json.loads(row["raw"]) if row is not None and row["raw"] else {}
            dl = _deadline_wall(raw)
            past = round(last["wall"] - dl, 3) if last and dl is not None else None
            first_wall = row["at"] if row is not None else None
            t_first = cur_recv[0]["mono"] if cur_recv else None
            polls = [{"id": p["id"], "start_wall": p["wall"], "end_wall": p["end_wall"], "s": round(p["end_mono"] - p["mono"], 6),
                      "items": p["items"], "ok": p["ok"]} for p in list(self._poll_hist)
                     if t_first is not None and p["end_mono"] >= t_first - 1][-12:]
            with self._pl:
                polls += [{"id": p["id"], "start_wall": p["wall"], "in_flight_age_s": round(_mono() - p["mono"], 6)} for p in self._polls.values()]
            dend = {e["n"]: e for e in ends("dispatch")}
            self._diag("relay.timing", {
                "message_id": mid, "kind": row["kind"] if row is not None else None, "tool": raw.get("tool") if isinstance(raw, dict) else None,
                "proc": self.proc, "gave_up": gave_up, "first_received_wall": first_wall,
                "deliveries": deliveries, "acks": acks, "replies": replies,
                "dispatch_s": [round(dend[n]["mono"] - s["mono"], 6) for n, s in dsp.items() if n in dend],
                "total_s": round(last["mono"] - t_first, 6) if last and t_first is not None else None,
                "wall_total_s": round(last["wall"] - first_wall, 3) if last and first_wall else None,
                "past_deadline_s": past, "late": None if past is None else past > 0, "polls": polls,
                "note": "client.call_total_s covers SDK hand-off, transport, network and relay server together"})
        except Exception:
            pass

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
                self.pool.submit(self._guard, self._send_stored, r["message_id"], True)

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
            pid = self._poll_begin()
            try:
                res = self.client.call("endpoint_inbox_next", {"wait_s": wait})
            except Exception as e:
                self._poll_end(pid, 0, False)               # the poll is over before the backoff wait
                self._diag("relay.poll_error", {"err": str(e)[:300]})
                self.stop_ev.wait(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 30.0)
                continue
            items = extract_items(res)
            self._poll_end(pid, len(items), True)
            delay = 1.0
            for raw in items:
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
                self._send_stored(r["message_id"], require_done=True)       # selected as 'done': never re-send what has been replied since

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
        dn = self._seq(mid, "received")
        self._mark(mid, "received", n=dn, delivery=(item.delivery if isinstance(item.delivery, (int, float)) else str(item.delivery)[:40] if isinstance(item.delivery, str) else None))
        now = time.time()
        with self.s._lock:
            inserted = self.s.db.execute(
                "INSERT OR IGNORE INTO relay_messages(message_id,kind,raw,state,at,updated) VALUES(?,?,?,?,?,?)",
                (mid, item.kind, json.dumps(raw, default=str), "received", now, now)).rowcount == 1
        row = None if inserted else self._row(mid)
        self._ack(mid, dn)
        if row is not None and row["state"] in ("done", "replied"):
            self._send_stored(mid)
            return
        if inline:
            self._handle_and_reply(item)
        else:
            self.pool.submit(self._guard, self._handle_and_reply, item)

    _SAFE_SCALAR = re.compile(r"^[A-Za-z0-9_.:-]{1,40}$")

    def _note_response(self, tool, mid, resp):
        """Record the STRUCTURE of what the relay answers to endpoint_reply / endpoint_inbox_ack (their output is not documented by the relay's
        own tool schema): top-level key names with value types, plus the scalar `status` / `acked` values when they are short identifiers.
        No other value, and nothing nested, is ever stored (a response could echo a payload with client data). Each new signature is
        logged once; handling is unchanged."""
        try:
            if isinstance(resp, dict):
                keys = {str(k)[:40]: type(v).__name__ for k, v in list(resp.items())[:20]}
                scalars = {k: (v if isinstance(v, bool) or (isinstance(v, str) and self._SAFE_SCALAR.match(v)) else f"<{type(v).__name__}>")
                           for k, v in resp.items() if k in ("status", "acked") and not isinstance(v, (dict, list))}
            else:
                keys, scalars = {}, {}
            shape = {"tool": tool, "type": type(resp).__name__, "keys": keys, **scalars}
            sig = json.dumps(shape, sort_keys=True)
            with self._mu:
                if sig in self._shapes:
                    return
                self._shapes.add(sig)
            self._diag("relay.response", {**shape, "message_id": mid})
        except Exception:
            pass

    def _ack(self, mid, dn=None):
        try:
            self._note_response("endpoint_inbox_ack", mid, self._timed(mid, "ack", "endpoint_inbox_ack", {"message_id": mid}, self.poll_limit, dn=dn))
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
            dn = self._seq(mid, "dispatch")
            self._mark(mid, "dispatch_start", n=dn)
            self._persist(mid)                              # dispatch can be long: keep the stage on the row meanwhile
            try:
                out, err = sanitize_output(self.dispatch(item)), None
            except Exception as e:
                out, err = None, error_json(e, self.key)
                if isinstance(e, RelayError) and "too large" in str(e):
                    self._diag("relay.output_too_large", {"message_id": mid})
            self._mark(mid, "dispatch_end", n=dn, ok=err is None)
            self._sql("UPDATE relay_messages SET state='done', output=?, error=?, updated=?, done_at=COALESCE(done_at, ?) WHERE message_id=?",
                      (out, err, time.time(), _wall(), mid))
            self._persist(mid)
            self._send_stored(mid)
        finally:
            with self._mu:
                self._active.discard(mid)

    def _send_stored(self, mid, require_done: bool = False):
        """Send the stored output/error of a message as its endpoint_reply. At most ONE reply request per message is in flight from this worker:
        the guard is taken before the request starts and released on every path (success, error, any exception). `require_done`: the retry
        paths only (selected because the state was 'done'): the state is re-read under the guard and a message replied since is not sent again.
        A redelivery of an already replied message keeps its existing behaviour (the stored reply is sent again).
        The guard covers THIS worker's request as seen by the caller; a request that timed out has been cancelled client-side, but the relay
        may still have processed it, which is why a timed-out reply stays eligible for the (unchanged) retry."""
        with self._mu:
            if mid in self._replying:
                return
            self._replying.add(mid)
        try:
            self._send_stored_locked(mid, require_done)
        finally:
            with self._mu:
                self._replying.discard(mid)

    def _send_stored_locked(self, mid, require_done):
        row = self._row(mid)
        if row is None or row["state"] not in ("done", "replied") or (require_done and row["state"] != "done"):
            return
        if row["error"] is not None:
            args = {"message_id": mid, "error": error_object(row["error"], self.key)}
        else:
            out = json.loads(row["output"])
            args = {"message_id": mid, "output": row["output"] if self.output_is_string else out}
        try:
            self._note_response("endpoint_reply", mid, self._timed(mid, "reply", "endpoint_reply", args, self.reply_limit))
        except Exception as e:
            n = (row["attempts"] or 0) + 1
            self._sql("UPDATE relay_messages SET attempts=?, updated=? WHERE message_id=?", (n, time.time(), mid))
            self._diag("relay.reply_gave_up" if n >= MAX_ATTEMPTS else "relay.reply_error", {"message_id": mid, "attempts": n, "err": str(e)[:200]})
            try:
                late = self._row(mid)
            except Exception:
                late = None
            if n >= MAX_ATTEMPTS or (late is not None and late["state"] == "replied"):
                # the second condition can only be met by ANOTHER process replying (within this worker the guard allows one attempt at a time)
                self._flush(mid, gave_up=n >= MAX_ATTEMPTS)
            return
        if row["state"] == "done":
            self._sql("UPDATE relay_messages SET state='replied', updated=?, replied_at=COALESCE(replied_at, ?) WHERE message_id=?",
                      (time.time(), _wall(), mid))
        self._flush(mid)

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
            raise HandlerError("probe_unsupported", "probe not supported")
        self._diag("relay.unknown_kind", {"message_id": it.message_id, "kind": it.kind})
        raise HandlerError("unknown_kind", f"unknown kind: {it.kind or 'none'}")

    def _call_tool(self, it: Item, tool: str):
        a = it.arguments

        def need(*names):
            for n in names:
                if a.get(n) in (None, ""):
                    raise HandlerError("missing_argument", f"missing argument {n}")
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
        raise HandlerError("unknown_tool", "unknown tool")

    def _webhook(self, it: Item):
        w = extract_webhook(it)
        if w is None:
            self._diag("relay.webhook_bad_body", {"message_id": it.message_id, "body": (it.body or "")[:500], "keys": sorted(it.raw)[:30],
                                                  "args_keys": sorted(it.raw.get("args") or {})[:30] if isinstance(it.raw.get("args"), dict) else None})
            raise HandlerError("bad_webhook_body", "webhook body is not JSON with a type")
        run = self.s.kv_get(ACTIVE)
        if not run:
            self._diag("relay.webhook_no_run", {"message_id": it.message_id, "type": (_as_obj(w.body) or {}).get("type")})
            raise HandlerError("no_active_run", "no active run")
        self.core.accept_webhook(w.webhook_id, run, w.body)
        return {"ok": True}
