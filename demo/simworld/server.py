"""A minimal stand-in for Sim Hours, for exercising the REAL harness over the REAL relay path. It is not Sim Hours: see README.md.

One process, two MCP endpoints (Streamable HTTP, stateless):
  /api/mcp/relay  endpoint key -> endpoint_inbox_next / _ack / _reply, run_webhook_send   (what the harness uses)
                  client key   -> client_call / client_webhook / client_state             (Sim Hours' own role, driven by client.py)
  /world/mcp      factory or app token -> view, ask_person, mark_build_complete, report_change_live, practice_reset,
                  and a tiny "credit desk" service (accounts_get, accounts_credit, notes_post) with a practice and a live copy.
Every call is appended to <state-dir>/calls.jsonl (tokens redacted), so a run can be inspected afterwards.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import contextvars
import hmac
import json
import os
import re
import secrets
import shlex
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

DROP: contextvars.ContextVar = contextvars.ContextVar("simworld_drop", default={"drop": False})
RELAY_PATH, WORLD_PATH = "/api/mcp/relay", "/world/mcp"
MAX_OUTPUT, MAX_POLLS, MAX_ASKS = 64 * 1024, 4, 60
CALL_TOOLS = ("describe", "submit_order", "order_status", "deliver")
SYNTHETIC = "[SYNTHETIC TEST DATA, not client evidence] "
_SECRET = re.compile(r"token|secret", re.I)      # idempotency_key is deliberately NOT redacted: it is what the run is judged on

BRIEF = ("Credit desk (a synthetic stand-in world). Requests arrive as deliveries of kind `credit.requested` with payload "
         "{account, amount_cents, reason}. Decide each request and, when it is allowed, credit the account in the credit service. "
         "Ask the people for the rules; their answers are scripted test data.")
PERSONAS = [
    {"id": "ops", "display_name": "Olu Park (synthetic) · Credit operations", "role": "credit-operations-lead", "synthetic": True,
     "suggested_questions": ["What is the credit limit and what happens above it?", "Which accounts can be credited?"]},
    {"id": "it", "display_name": "Ines Vale (synthetic) · IT", "role": "it-engineer", "synthetic": True,
     "suggested_questions": ["How must retries and duplicate requests be handled?", "What errors should we expect from the credit service?"]},
]


def _answer(persona: str, q: str) -> str:
    q = q.lower()
    has = lambda *w: any(x in q for x in w)
    if persona == "ops":
        if has("limit", "amount", "maximum", "above", "over", "most", "reject", "large"):
            return ("R1 and R2. The credit limit is 5000 cents: a credit of at most 5000 cents is made. Above the limit the request is "
                    "rejected, and the summary must name R2. Exactly 5000 is allowed.")
        if has("frozen", "unknown", "account", "exist", "who"):
            return "R3. A request for an unknown or frozen account is rejected and the summary names R3. Frozen wins over the amount rules."
        if has("change", "later", "future", "update"):
            return "The limit can change later; a change order will say so and everything else stays the same."
        return "I own the credit rules: the limit (5000 cents), above-limit rejections (R2) and unknown or frozen accounts (R3). Ask IT about retries."
    if has("idempot", "duplicate", "twice", "once", "key", "repeat"):
        return ("R4. Every credit carries an idempotency key derived from the request id (credit:<request_id>). The same key returns the "
                "first result and moves nothing twice; the same request id arriving again must get the first answer.")
    if has("503", "error", "fail", "retry", "outage", "unavailable", "down", "expect"):
        return ("The credit service can answer 503 (service unavailable) once for an account. Nothing was moved; retry with the SAME "
                "idempotency key until it succeeds (R4).")
    return "I look after the credit service: idempotency keys (R4) and its 503s. Ask operations about the limit and which accounts qualify."


def _ok(data: Any) -> dict:
    return {"ok": True, "data": data, "error": None, "grade": None}


def _no(code: str, message: str) -> dict:
    # The wording avoids "503"/"unavailable"/"temporar": the harness reads those words in a refusal as a retryable outage.
    return {"ok": False, "data": None, "error": {"code": code, "message": message}, "grade": None}


def _action(tool: str, response: dict, status: str = "ok", replayed: bool = False) -> dict:
    return _ok({"status": status, "replayed": replayed, "tool": tool, "response": response})     # the live world's action wrapper


class Copy:
    """One copy of the credit service (practice or live). Same tool names, separate state."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.accounts = {"acct-1": {"balance_cents": 10000, "frozen": False}, "acct-503": {"balance_cents": 10000, "frozen": False},
                         "acct-frozen": {"balance_cents": 10000, "frozen": True},
                         "acct-lost": {"balance_cents": 10000, "frozen": False}, "acct-temp": {"balance_cents": 10000, "frozen": False}}
        self.credits, self.notes, self.seen, self.injected, self.replays = [], [], {}, [], 0
        self.lost, self.lose_response, self.attempts = [], False, {}

    def get(self, a: dict) -> dict:
        acct = a.get("account")
        row = self.accounts.get(acct)
        return _action("accounts_get", {"account": acct, "exists": row is not None, "frozen": bool(row and row["frozen"]),
                                         "balance_cents": row["balance_cents"] if row else None})

    def credit(self, a: dict) -> dict:
        key, acct, amount = a.get("idempotency_key"), a.get("account"), a.get("amount_cents")
        if not isinstance(key, str) or not key.strip():
            return _no("idempotency_key_required", "a credit changes state and needs an idempotency_key")
        self.attempts[key] = self.attempts.get(key, 0) + 1
        if key in self.seen:                                                      # a repeat answers the first result and moves nothing
            self.replays += 1
            return _action("accounts_credit", self.seen[key], replayed=True)
        if not isinstance(amount, int) or isinstance(amount, bool) or amount < 1:
            return _no("bad_amount", "amount_cents must be a whole number of cents, at least 1")
        row = self.accounts.get(acct)
        if row is None:
            return _no("unknown_account", f"no account {acct!r}")
        if row["frozen"]:
            return _no("account_frozen", f"account {acct!r} is frozen")
        if acct == "acct-temp":                                                  # a refusal worded like an outage, to see how the caller classifies it
            return _no("account_on_hold", "account temporarily frozen")
        if acct == "acct-503" and not self.injected:                             # scripted failure: the first credit to acct-503 is not executed
            self.injected.append(acct)
            return _action("accounts_credit", {"error": "service_unavailable", "status": 503}, status="unavailable")
        row["balance_cents"] += amount
        resp = {"credit_id": f"cr-{len(self.credits) + 1}", "account": acct, "amount_cents": amount, "balance_cents": row["balance_cents"]}
        self.credits.append({**resp, "idempotency_key": key})
        self.seen[key] = resp
        if acct == "acct-lost" and acct not in self.lost:                        # applied, but the answer never reaches the caller (see build_app)
            self.lost.append(acct)
            self.lose_response = True
        return _action("accounts_credit", resp)

    def post_note(self, a: dict) -> dict:
        key, text = a.get("idempotency_key"), a.get("text")
        if not isinstance(key, str) or not key.strip():
            return _no("idempotency_key_required", "a note changes state and needs an idempotency_key")
        if key in self.seen:
            self.replays += 1
            return _action("notes_post", self.seen[key], replayed=True)
        self.notes.append({"text": text, "idempotency_key": key})
        self.seen[key] = {"note_id": f"n-{len(self.notes)}"}
        return _action("notes_post", self.seen[key])

    def snapshot(self) -> dict:
        return {"balances": {k: v["balance_cents"] for k, v in self.accounts.items()}, "credits": list(self.credits), "notes": list(self.notes),
                "injected_503": list(self.injected), "replayed_keys": self.replays, "lost_responses": list(self.lost),
                "credit_attempts": dict(self.attempts)}


class SimWorld:
    def __init__(self, state_dir: str, port: int = 0, reoffer_s: float = 30.0, scheme: str = "https", drop_ack: str | None = None):
        self.dir, self.reoffer_s = state_dir, reoffer_s
        self.drop_ack, self.drop_response = drop_ack, False      # drop_ack: "TOOL[:ACCOUNT]", the first matching item's first ack is lost
        os.makedirs(state_dir, exist_ok=True)
        b64 = lambda: "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode()
        # Throwaway per-run secrets, generated here and never committed; the files below are mode 0600 and git-ignored with the state dir.
        self.keys = {"relay_key": "swrelay.v1." + secrets.token_urlsafe(24), "client_key": "client." + secrets.token_urlsafe(24),
                     "factory_token": "fac." + secrets.token_urlsafe(24), "app_token": "app." + secrets.token_urlsafe(24),
                     "webhook_secret": b64(), "inbound_secret": b64()}
        self.base = f"{scheme}://localhost:{port}"
        self.log = open(os.path.join(state_dir, "calls.jsonl"), "a", buffering=1)
        self.seq, self.tool_counts, self.empty_polls = 0, Counter(), 0
        # relay
        self.items: dict[str, dict] = {}          # message_id -> {item, state: queued|offered|acked|replied, offered_at, offers, future, reply}
        self.cv, self.waiting, self.endpoint_events = asyncio.Condition(), 0, []
        # world
        self.practice, self.live = Copy(), Copy()
        self.build: dict | None = None
        self.changes: dict[str, dict] = {}
        self.asks: list[dict] = []

    # -- plumbing ---------------------------------------------------------------------------------
    def write_secrets(self, ca_file: str = ""):
        info = {"url": self.base, "relay_url": self.base + RELAY_PATH, "world_url": self.base + WORLD_PATH, "ca_file": ca_file, **self.keys}
        for name, body in (("secrets.json", json.dumps(info, indent=1)),
                           ("harness.env", f"SIMHOURS_RELAY_URL={shlex.quote(info['relay_url'])}\nSIMHOURS_RELAY_KEY={shlex.quote(self.keys['relay_key'])}\n"
                                           + (f"SSL_CERT_FILE={shlex.quote(ca_file)}\n" if ca_file else ""))):
            fd = os.open(os.path.join(self.dir, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(body + "\n")

    def kind_for(self, path: str, header: str) -> str | None:
        token = header[7:].strip() if header[:7].lower() == "bearer " else ""
        names = {RELAY_PATH: {"endpoint": "relay_key", "client": "client_key"}, WORLD_PATH: {"factory": "factory_token", "app": "app_token"}}.get(path, {})
        found = None
        for kind, k in names.items():                   # compare against every key, no early exit on the first mismatch
            if hmac.compare_digest(token.encode(), self.keys[k].encode()):
                found = kind
        return found

    def kind_of(self, ctx: Context) -> str:
        req = ctx.request_context.request
        return self.kind_for(req.url.path, req.headers.get("authorization", "")) or "none"

    def record(self, side: str, tool: str, kind: str, args: Any, result: Any, note: str | None = None):
        self.seq += 1
        self.tool_counts[f"{side}:{tool}"] += 1
        scrub = lambda o: ({k: ("[redacted]" if _SECRET.search(k) and not isinstance(v, (dict, list)) else scrub(v)) for k, v in o.items()}
                           if isinstance(o, dict) else [scrub(v) for v in o] if isinstance(o, list) else o)
        self.log.write(json.dumps({"seq": self.seq, "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "side": side, "tool": tool,
                                   "token_kind": kind, "args": scrub(args), "result": scrub(result),
                                   **({"note": note} if note else {})}, default=str) + "\n")

    # -- relay ------------------------------------------------------------------------------------
    def _available(self):
        now = time.monotonic()
        for mid, e in self.items.items():
            if e["state"] == "queued" or (e["state"] == "offered" and now - e["offered_at"] >= self.reoffer_s):
                return mid, e
        return None

    async def poll(self, wait_s: float) -> dict | None:
        if self.waiting >= MAX_POLLS:
            raise ToolError(f"too_many_polls: at most {MAX_POLLS} polls may wait at once")
        end = time.monotonic() + max(0.0, min(float(wait_s), 25.0))
        self.waiting += 1
        try:
            async with self.cv:
                while True:
                    hit = self._available()
                    if hit:
                        mid, e = hit
                        e["state"], e["offered_at"], e["offers"] = "offered", time.monotonic(), e["offers"] + 1
                        return {**e["item"], "delivery": e["offers"]}
                    left = end - time.monotonic()
                    if left <= 0:
                        return None
                    try:
                        await asyncio.wait_for(self.cv.wait(), min(left, 0.25))   # short slices: a re-offer becomes due without any notify
                    except asyncio.TimeoutError:
                        pass
        finally:
            self.waiting -= 1

    async def enqueue(self, kind: str, fields: dict, deadline_s: float | None = None, wait: bool = False):
        mid = "msg-" + secrets.token_hex(6)
        item = {"message_id": mid, "kind": kind, **fields}
        if deadline_s:
            item["deadline_ms"] = int((time.time() + deadline_s) * 1000)
        entry = {"item": item, "state": "queued", "offered_at": 0.0, "offers": 0, "reply": None, "acks_dropped": 0, "reply_calls": 0,
                 "future": asyncio.get_running_loop().create_future()}
        self.items[mid] = entry
        async with self.cv:
            self.cv.notify_all()
        if not wait:
            return mid, None
        try:
            return mid, await asyncio.wait_for(asyncio.shield(entry["future"]), deadline_s)
        except asyncio.TimeoutError:
            return mid, None

    def ack(self, mid: str) -> dict:
        e = self.items.get(mid)
        if e is None:
            raise ToolError("unknown_message: no such message_id")
        if e["state"] in ("queued", "offered"):
            if self._drop_this_ack(e):
                e["acks_dropped"] += 1                   # answered as if acked, but nothing is recorded: the item will be offered again
                return {"acked": True, "message_id": mid}
            e["state"] = "acked"
        return {"acked": True, "message_id": mid}

    def _drop_this_ack(self, e) -> bool:
        if not self.drop_ack:
            return False
        tool, _, account = self.drop_ack.partition(":")
        it = e["item"]
        args = it.get("arguments") or {}
        if it.get("tool") == tool and (not account or (args.get("payload") or {}).get("account") == account):
            self.drop_ack = None                         # once
            return True
        return False

    def reply(self, mid: str, output: Any, error: Any) -> dict:
        e = self.items.get(mid)
        if e is None:
            raise ToolError("unknown_message: no such message_id")
        e["reply_calls"] += 1
        if (output is None) == (error is None):
            raise ToolError("bad_reply: give exactly one of output or error")
        if error is not None and not (isinstance(error, dict) and isinstance(error.get("code"), str) and re.fullmatch(r"[a-z][a-z0-9_.]{0,63}", error["code"])):
            raise ToolError("bad_reply: error needs a code matching ^[a-z][a-z0-9_.]{0,63}$")
        if output is not None and len(json.dumps(output).encode()) > MAX_OUTPUT:
            raise ToolError("output_too_large: output is limited to 64 KiB")
        if e["state"] == "replied":
            return {"ok": True, "duplicate": True, "message_id": mid}              # the first reply stands
        e["state"], e["reply"] = "replied", {"output": output} if error is None else {"error": error}
        if not e["future"].done():
            e["future"].set_result(e["reply"])
        return {"ok": True, "message_id": mid}

    # -- world ------------------------------------------------------------------------------------
    def phase(self) -> str:
        return "shift" if self.build else "order"

    def view(self) -> dict:
        return {"brief": BRIEF, "synthetic": True, "personas": PERSONAS, "scenario": {"id": "credit-desk", "title": "Credit desk (synthetic stand-in)"},
                "components": [{"id": "accounts", "kind": "component", "title": "Accounts (synthetic)"}],
                "run": {"phase": {"id": self.phase(), "clock": "frozen"}, "virtual_now": "2026-12-14T09:00:00Z", "ended": False},
                "notice": "Everything here, including every persona answer, is synthetic test data and never client evidence."}

    def ask(self, persona_id: str, question: str) -> dict:
        if persona_id not in {p["id"] for p in PERSONAS}:
            return _no("unknown_persona", f"no person {persona_id!r}; ask one of {[p['id'] for p in PERSONAS]}")
        if not 1 <= len(question) <= 500:
            return _no("bad_question", "a question is 1 to 500 characters")
        if len(self.asks) >= MAX_ASKS:
            return _no("question_limit", f"at most {MAX_ASKS} questions per order")
        reply = SYNTHETIC + _answer(persona_id, question)
        self.asks.append({"persona_id": persona_id, "question": question, "reply": reply, "synthetic": True})
        return _ok({"persona_id": persona_id, "reply": reply, "synthetic": True})

    def mark_build_complete(self, order_id: str, release: dict) -> dict:
        if self.build is None:
            self.build = {"order_id": order_id, "product_id": (release or {}).get("product_id") or order_id,
                          "version": (release or {}).get("version"), "seq": 1, "release": release}
            first = True
        else:
            first = False
        b = self.build
        return _ok({"order_id": b["order_id"], "product_id": b["product_id"], "version": b["version"], "seq": b["seq"], "repeat": not first})

    def report_change_live(self, order_id: str, version: str) -> dict:
        if self.build is None:
            return _no("build_not_complete", "mark_build_complete first")
        c = self.changes.setdefault(order_id, {"order_id": order_id, "version": version, "seq": len(self.changes) + 2})
        return _ok({"order_id": order_id, "version": c["version"], "seq": c["seq"]})

    def service(self, kind: str, tool: str, args: dict) -> dict:
        if kind == "app" and self.build is None:
            return _no("not_live", "the live copy opens after the build is marked complete")
        copy = self.practice if kind == "factory" else self.live          # factory token -> practice copy, app token -> live copy
        out = {"accounts_get": copy.get, "accounts_credit": copy.credit, "notes_post": copy.post_note}[tool](args)
        if copy.lose_response:
            copy.lose_response, self.drop_response = False, True
        return out

    def state(self) -> dict:
        return {"phase": self.phase(), "build": self.build and {k: v for k, v in self.build.items() if k != "release"}, "changes": self.changes,
                "asks": {"count": len(self.asks), "log": self.asks}, "practice": self.practice.snapshot(), "live": self.live.snapshot(),
                "tool_calls": dict(self.tool_counts), "empty_polls": self.empty_polls, "endpoint_events": self.endpoint_events,
                "relay": {"states": dict(Counter(e["state"] for e in self.items.values())),
                          "reoffered": {m: {"tool": e["item"].get("tool"), "offers": e["offers"], "acks_dropped": e["acks_dropped"], "reply_calls": e["reply_calls"]}
                                      for m, e in self.items.items() if e["offers"] > 1 or e["acks_dropped"]}}}


def build_app(sim: SimWorld) -> Any:
    relay = FastMCP("simworld-relay", stateless_http=True, streamable_http_path=RELAY_PATH)
    world = FastMCP("simworld-world", stateless_http=True, streamable_http_path=WORLD_PATH)

    def guard(ctx: Context, tool: str, need: str, args: dict) -> str:
        kind = sim.kind_of(ctx)
        if kind != need:
            sim.record("relay", tool, kind, args, {"refused": "forbidden"})
            raise ToolError(f"forbidden: {tool} needs the {need} key")
        return kind

    # ---- endpoint side (the harness) ----
    @relay.tool()
    async def endpoint_inbox_next(ctx: Context, wait_s: int = 0) -> dict[str, Any]:
        """Next inbox item for the endpoint (long poll, wait_s 0-25). An item not acknowledged is offered again after 30 s."""
        kind = guard(ctx, "endpoint_inbox_next", "endpoint", {"wait_s": wait_s})
        item = await sim.poll(wait_s)
        if item is None:
            sim.empty_polls += 1
            return {"item": None}
        sim.record("relay", "endpoint_inbox_next", kind, {"wait_s": wait_s}, item)
        return {"item": item}

    @relay.tool()
    async def endpoint_inbox_ack(ctx: Context, message_id: str) -> dict[str, Any]:
        """Claim an item so it is not offered again."""
        kind = guard(ctx, "endpoint_inbox_ack", "endpoint", {"message_id": message_id})
        out = sim.ack(message_id)
        sim.record("relay", "endpoint_inbox_ack", kind, {"message_id": message_id}, out)
        return out

    @relay.tool()
    async def endpoint_reply(ctx: Context, message_id: str, output: Any = None, error: dict[str, Any] | None = None) -> dict[str, Any]:
        """Answer an item: output (up to 64 KiB) or error {code, message}."""
        kind = guard(ctx, "endpoint_reply", "endpoint", {"message_id": message_id})
        out = sim.reply(message_id, output, error)
        sim.record("relay", "endpoint_reply", kind, {"message_id": message_id, "output": output, "error": error}, out)
        return out

    @relay.tool()
    async def run_webhook_send(ctx: Context, type: str, data: dict[str, Any], webhook_id: str | None = None) -> dict[str, Any]:
        """Send an event from the endpoint's app back to the world (recorded; nothing is signed over the relay)."""
        kind = guard(ctx, "run_webhook_send", "endpoint", {"type": type})
        sim.endpoint_events.append({"type": type, "data": data, "webhook_id": webhook_id})
        out = {"ok": True}
        sim.record("relay", "run_webhook_send", kind, {"type": type, "data": data, "webhook_id": webhook_id}, out)
        return out

    # ---- client side (Sim Hours' role) ----
    @relay.tool()
    async def client_call(ctx: Context, tool: str, arguments: dict[str, Any] | None = None, timeout_s: int = 30) -> dict[str, Any]:
        """Enqueue a call (describe, submit_order, order_status, deliver) for the endpoint and wait for its reply."""
        args = {"tool": tool, "arguments": arguments or {}, "timeout_s": timeout_s}
        kind = guard(ctx, "client_call", "client", args)
        if tool not in CALL_TOOLS:
            raise ToolError(f"unknown_tool: tool must be one of {list(CALL_TOOLS)}")
        timeout_s = max(1, min(int(timeout_s), 300))
        mid, reply = await sim.enqueue("call", {"tool": tool, "arguments": arguments or {}}, timeout_s, wait=True)
        out = {"message_id": mid, **(reply if reply is not None else {"timeout": True})}
        sim.record("relay", "client_call", kind, args, out)
        return out

    @relay.tool()
    async def client_webhook(ctx: Context, type: str, data: dict[str, Any], timeout_s: int = 0) -> dict[str, Any]:
        """Enqueue an item of kind webhook, body {type, timestamp, data}; with timeout_s > 0 wait for the endpoint's reply."""
        args = {"type": type, "data": data, "timeout_s": timeout_s}
        kind = guard(ctx, "client_webhook", "client", args)
        wid = "wh_" + secrets.token_hex(6)
        body = json.dumps({"type": type, "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"), "data": data})
        mid, reply = await sim.enqueue("webhook", {"body": body, "headers": {"webhook-id": wid}}, timeout_s or None, wait=timeout_s > 0)
        out = {"message_id": mid, "webhook_id": wid, **(reply or ({"timeout": True} if timeout_s > 0 else {}))}
        sim.record("relay", "client_webhook", kind, args, out)
        return out

    @relay.tool()
    async def client_state(ctx: Context) -> dict[str, Any]:
        """The world's recorded state: build, changes, both service copies (balances, credits, notes), asks, relay counters."""
        kind = guard(ctx, "client_state", "client", {})
        return sim.state()

    # ---- the world ----
    def wguard(ctx: Context, tool: str, args: dict, factory_only: bool = False) -> tuple[str, dict | None]:
        kind = sim.kind_of(ctx)
        if kind not in ("factory", "app"):
            raise ToolError("forbidden")
        if factory_only and kind != "factory":
            return kind, _no("wrong_token", f"{tool} needs the factory token")
        return kind, None

    def done(kind: str, tool: str, args: dict, out: dict) -> dict[str, Any]:
        if sim.drop_response:                             # the effect happened; the transport below drops the answer
            sim.record("world", tool, kind, args, out, note="applied, response dropped (connection cut)")
            DROP.get()["drop"], sim.drop_response = True, False
        else:
            sim.record("world", tool, kind, args, out)
        return out

    @world.tool()
    def view(ctx: Context) -> dict[str, Any]:
        """The run as it stands: the brief, the people you can ask, the virtual time and the phase."""
        kind, bad = wguard(ctx, "view", {}, True)
        return done(kind, "view", {}, bad or _ok(sim.view()))

    @world.tool()
    def ask_person(ctx: Context, persona_id: str, question: str) -> dict[str, Any]:
        """Ask one of the people a question (up to 500 characters, 60 per order). Answers are scripted synthetic test data."""
        args = {"persona_id": persona_id, "question": question}
        kind, bad = wguard(ctx, "ask_person", args, True)
        return done(kind, "ask_person", args, bad or sim.ask(persona_id, question))

    @world.tool()
    def mark_build_complete(ctx: Context, order_id: str, release: dict[str, Any]) -> dict[str, Any]:
        """Say the order's app is built and deployed. A second call returns the first result."""
        args = {"order_id": order_id, "release": release}
        kind, bad = wguard(ctx, "mark_build_complete", args, True)
        return done(kind, "mark_build_complete", args, bad or sim.mark_build_complete(order_id, release))

    @world.tool()
    def report_change_live(ctx: Context, order_id: str, version: str, commit_sha: str | None = None,
                           endpoints: dict[str, Any] | None = None) -> dict[str, Any]:
        """Say the change order's release is serving. Before the build is marked complete: build_not_complete."""
        args = {"order_id": order_id, "version": version, "commit_sha": commit_sha}
        kind, bad = wguard(ctx, "report_change_live", args, True)
        return done(kind, "report_change_live", args, bad or sim.report_change_live(order_id, version))

    @world.tool()
    def practice_reset(ctx: Context, instance: str | None = None) -> dict[str, Any]:
        """Restore the practice copy of the services."""
        kind, bad = wguard(ctx, "practice_reset", {}, True)
        if not bad:
            sim.practice.reset()
        return done(kind, "practice_reset", {"instance": instance}, bad or _ok({"reset": True, "instance": "practice"}))

    @world.tool()
    def accounts_get(ctx: Context, account: str) -> dict[str, Any]:
        """Read an account (a missing account answers exists=false). Factory token: practice copy; app token: live copy."""
        kind, _ = wguard(ctx, "accounts_get", {})
        return done(kind, "accounts_get", {"account": account}, sim.service(kind, "accounts_get", {"account": account}))

    @world.tool()
    def accounts_credit(ctx: Context, account: str, amount_cents: int, idempotency_key: str | None = None) -> dict[str, Any]:
        """Credit an account. Needs an idempotency_key; a repeat answers the first result. The first credit to acct-503 answers 503."""
        args = {"account": account, "amount_cents": amount_cents, "idempotency_key": idempotency_key}
        kind, _ = wguard(ctx, "accounts_credit", {})
        return done(kind, "accounts_credit", args, sim.service(kind, "accounts_credit", args))

    @world.tool()
    def notes_post(ctx: Context, text: str, idempotency_key: str | None = None) -> dict[str, Any]:
        """Post a note. Needs an idempotency_key."""
        args = {"text": text, "idempotency_key": idempotency_key}
        kind, _ = wguard(ctx, "notes_post", {})
        return done(kind, "notes_post", args, sim.service(kind, "notes_post", args))

    @contextlib.asynccontextmanager
    async def lifespan(_):
        async with contextlib.AsyncExitStack() as st:
            for m in (relay, world):
                await st.enter_async_context(m.session_manager.run())
            yield

    async def healthz(_):
        return JSONResponse({"ok": True})

    inner = Starlette(routes=[*relay.streamable_http_app().routes, *world.streamable_http_app().routes, Route("/healthz", healthz)], lifespan=lifespan)

    async def app(scope, receive, send):
        # 401 before MCP sees the request: an unknown bearer, or a key for the other endpoint, never reaches a tool.
        if scope["type"] == "http" and scope["path"] in (RELAY_PATH, WORLD_PATH):
            hdr = dict(scope["headers"]).get(b"authorization", b"").decode()
            if sim.kind_for(scope["path"], hdr) is None:
                return await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
        if scope["type"] != "http" or scope["path"] != WORLD_PATH:
            return await inner(scope, receive, send)
        flag = {"drop": False}
        tok = DROP.set(flag)

        async def cut(msg):
            # Scripted failure: after a tool applied its effect, break the response stream so the caller sees a dropped connection,
            # not an answer (an ambiguous outcome: it may or may not have happened).
            if flag["drop"] and msg["type"] == "http.response.body":
                raise ConnectionResetError("simworld: response dropped")
            await send(msg)
        try:
            await inner(scope, receive, cut)
        finally:
            DROP.reset(tok)
    return app


def main():
    import uvicorn
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="Sim Hours stand-in world (see demo/simworld/README.md)")
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--state-dir", required=True, help="run directory: calls.jsonl, secrets.json, harness.env (keep out of git)")
    ap.add_argument("--certs-dir", default=os.path.join(here, ".certs"))
    ap.add_argument("--reoffer-s", type=float, default=30.0)
    ap.add_argument("--drop-first-ack-for", metavar="TOOL[:ACCOUNT]", help="lose the first ack of the first matching `call` item (e.g. deliver:acct-503), "
                    "so it is offered again after --reoffer-s while the endpoint may still be handling it")
    ap.add_argument("--no-tls", action="store_true", help="plain http (tests only: the harness refuses a non-https world as synthetic)")
    a = ap.parse_args()
    sim = SimWorld(a.state_dir, a.port, a.reoffer_s, "http" if a.no_tls else "https", a.drop_first_ack_for)
    ca = "" if a.no_tls else os.path.join(a.certs_dir, "ca.pem")
    sim.write_secrets(ca)
    tls = {} if a.no_tls else {"ssl_certfile": os.path.join(a.certs_dir, "server.pem"), "ssl_keyfile": os.path.join(a.certs_dir, "server.key")}
    print(f"simworld on {sim.base}  relay={RELAY_PATH} world={WORLD_PATH}  state={a.state_dir} (keys: secrets.json, harness.env)", flush=True)
    uvicorn.run(build_app(sim), host="127.0.0.1", port=a.port, log_level="warning", **tls)


if __name__ == "__main__":
    main()
