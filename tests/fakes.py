"""In-memory stand-in for a Sim Hours world, for automated tests only. Product-neutral: three invented service tools.

  ledger_get(account)                     read      -> {"account", "balance"}            (shape-recorded)
  ledger_charge(account, amount, key)     consequential -> {"id", "amount"}                  amount is an integer number of cents
  notes_post(text, key)                   mutating  -> {"posted": True}

Every call is validated against the tool's JSON schema, so a wrong argument name fails a test. Failures can be injected per tool:
"503" (raised before the effect), "lost" (effect applied, response lost), "drop" (lost before the effect), "refuse".
"""
from __future__ import annotations

import copy
import os
import threading

import jsonschema

from harness.world import Refused, Transient, Unavailable, WorldPair
from tests.support import TOOLS

SCHEMAS: dict[str, dict] = {
    "ledger_get": {"type": "object", "properties": {"account": {"type": "string"}}, "required": ["account"]},
    "ledger_charge": {"type": "object", "properties": {"account": {"type": "string"}, "amount": {"type": "integer"},
                                                       "idempotency_key": {"type": "string"}}, "required": ["account", "amount", "idempotency_key"]},
    "notes_post": {"type": "object", "properties": {"text": {"type": "string"}, "idempotency_key": {"type": "string"}},
                   "required": ["text", "idempotency_key"]},
    "mark_build_complete": {"type": "object", "properties": {"order_id": {"type": "string", "pattern": "^[A-Za-z0-9._-]+$"}, "release": {"type": "object"}},
                            "required": ["order_id", "release"]},
}
FACTORY = ("view", "ask_person", "mark_build_complete", "report_change_live", "practice_reset")


class FakeWorld:
    def __init__(self, honours_keys=True, wrap_actions=None):
        self.wrap_actions = (os.environ.get("FAKE_WRAP_ACTIONS") == "1") if wrap_actions is None else wrap_actions
        self.balances: dict[str, int] = {}
        self.effects, self.calls = [], []
        self.fail: dict[str, list[str]] = {}
        self.honours = honours_keys
        self._seen: dict[str, dict] = {}
        self._lock = threading.Lock()
        self.view_hook = lambda: None
        self.on_factory = lambda tool, a: None
        self.people = [{"id": p, "name": p} for p in ("rosa", "tomas", "ivy", "sam")]
        self.answers: dict[str, str] = {}            # persona id -> ask_person reply
        self.view_extra: dict = {}
        self.only_tools: set | None = None           # restrict __list_tools__
        self.practice_effects = []                   # service effects made with the factory (practice) token

    def pair(self, **kw):
        kw.setdefault("tools", TOOLS)
        return WorldPair("https://fake", "F", "A", transport=self.transport, sleep=lambda s: None, **kw)

    def effects_of(self, tool):
        return [e for e in self.effects if e[0] == tool]

    def transport(self, token, tool, args):
        """What the live world does: every tool answers {ok, data, error, grade}; a refusal is an MCP tool error (raises Refused)."""
        replayed = bool(args.get("idempotency_key") and args["idempotency_key"] in self._seen)
        resp = self._transport(token, tool, args)
        if tool == "__list_tools__":
            return resp
        if self.wrap_actions and tool not in FACTORY:
            resp = {"status": "ok", "replayed": replayed, "response": resp, "tool": tool}      # the live world's action wrapper
        return {"ok": True, "data": resp, "error": None, "grade": None}

    def _transport(self, token, tool, args):
        with self._lock:
            self.calls.append((token, tool, dict(args)))
            mode = self.fail[tool].pop(0) if self.fail.get(tool) else None
            key = args.get("idempotency_key")
            if tool in SCHEMAS:
                try:
                    jsonschema.validate(args, SCHEMAS[tool])
                except jsonschema.ValidationError as e:
                    raise AssertionError(f"{tool}: arguments do not match the schema: {e.message}") from None
            before = len(self.effects)
            if mode == "drop":      # connection lost before the call reached the world: no effect, ambiguous to the caller
                raise Transient("connection reset")
            if mode == "503":
                raise Unavailable("503 service unavailable")
            if mode == "refuse":
                raise Refused("refused")
            if key and self.honours and key in self._seen:
                resp = self._seen[key]
            else:
                resp = self._apply(tool, args)
                if token == "F" and tool not in FACTORY:
                    self.practice_effects += self.effects[before:]
                    del self.effects[before:]
                if key:
                    self._seen[key] = resp
            if mode == "lost":
                raise Transient("timeout")
            return resp

    def _apply(self, tool, a):
        if tool == "__list_tools__":
            names = SCHEMAS if self.only_tools is None else {n: v for n, v in SCHEMAS.items() if n in self.only_tools}
            return {"tools": {n: copy.deepcopy(v) for n, v in names.items()}}
        if tool == "view":
            self.view_hook()
            return {"phase": "build", "people": self.people, **self.view_extra}
        if tool == "ask_person":
            self.effects.append((tool, None, dict(a)))
            ans = self.answers.get(a["persona_id"], f"answer from {a['persona_id']}")
            return {"reply": ans(a["question"]) if callable(ans) else ans}
        if tool in ("mark_build_complete", "report_change_live", "practice_reset"):
            self.effects.append((tool, None, dict(a)))
            self.on_factory(tool, a)
            return {"order_id": a.get("order_id"), "version": (a.get("release") or a).get("version"), "seq": 1, "repeat": False}
        if tool == "ledger_list":
            return {"accounts": sorted(self.balances)}
        if tool == "ledger_get":
            return {"account": a["account"], "balance": self.balances.get(a["account"], 0)}
        self.effects.append((tool, a.get("idempotency_key"), {k: v for k, v in a.items() if k != "idempotency_key"}))
        if tool == "ledger_charge":
            self.balances[a["account"]] = self.balances.get(a["account"], 0) + a["amount"]
            return {"id": f"X{len(self.effects)}", "amount": a["amount"]}
        return {"posted": True}
