"""A harness product for the simworld "credit desk" scenario: HARNESS_PRODUCT=demo.simworld.product:CreditDeskProduct.

It follows the product seam in harness/product.py and knows nothing the harness does not already ask of a product. `make_desk` implements the
same rules in-process, so the world and the relay path can be exercised with PIPELINE off (no model, no GitHub); with PIPELINE=1 the builder
is asked for `app.py` with `handle(message, world)` instead (the deployed-app contract, below).
"""
from __future__ import annotations

import re
import threading

from harness.product import NullProduct, Result
from harness.store import scope
from harness.vtime import parse_virtual
from harness.world import Refused, Tools, Transient, Uncertain

LIMIT_CENTS = 5000
RULES = {
    "R1": "Module `app`, function `decide(amount_cents, limit_cents, account)`, where `account` is None or {\"exists\": bool, \"frozen\": bool}, "
          "returns {\"action\": \"credit\" | \"reject\", \"rule\": \"R1\" | \"R2\" | \"R3\"}; the deployed `app.handle` acts on it. A `credit.requested` delivery {account, amount_cents, reason} is handled by crediting the account the requested amount "
          "(one `accounts_credit` call) when the amount is at most the credit limit (initially 5000 cents, so exactly 5000 is allowed) "
          "and the account exists and is not frozen.",
    "R2": "A request above the credit limit is rejected without any credit, and the summary names R2.",
    "R3": "A request for an unknown or frozen account (or with a missing account or an amount that is not a positive whole number of "
          "cents) is rejected without any credit, and the summary names R3. R3 wins over R2 when both apply.",
    "R4": "Every credit carries an idempotency key derived from the request_id, `credit:<request_id>` (module `app`, function "
          "`idempotency_key(request_id)` returns it), so a request is credited once: the "
          "same request_id again gets the first answer and moves nothing, and a 503 from the credit service is retried with the same key.",
}
INSTRUCTIONS = """Write `app.py` in the workspace root, standard library only, tests with pytest from the workspace root.
Contract for the deployed app: `handle(message: dict, world) -> dict`. `message` is {"op": "deliver", "kind", "request_id", "payload",
"virtual_now"} or {"op": "event", "type", "data"}. Return {"status": "handled" | "deferred" | "rejected", "summary": str}.
`world.call(tool, args)` reaches the live world; every call that changes state must pass `idempotency_key` in `args`.
Tools: `accounts_get(account)` -> {exists, frozen, balance_cents}; `accounts_credit(account, amount_cents, idempotency_key)`;
`notes_post(text, idempotency_key)`. The credit service may answer 503 once: retry with the SAME key.
Also define `idempotency_key(request_id: str) -> str` returning `credit:<request_id>` and use it for every credit.
Keep the decision a pure function the checks can test: `decide(amount_cents, limit_cents, account) -> {"action": "credit" | "reject", "rule": "R1" | "R2" | "R3"}`
where `account` is the accounts_get answer or None. The limit is configuration: define `LIMIT_CENTS = 5000` at module level and pass it
to `decide`; a later change order changes that single value."""
CHANGE = re.compile(r"credit limit is (\d+) cents", re.I)


def decide(amount_cents, limit_cents, account) -> dict:
    """R3 first (it wins), then R2, else R1. `account` is the accounts_get answer ({exists, frozen}) or None."""
    if not isinstance(amount_cents, int) or isinstance(amount_cents, bool) or amount_cents < 1 \
            or not account or not account.get("exists") or account.get("frozen"):
        return {"action": "reject", "rule": "R3"}
    return {"action": "reject", "rule": "R2"} if amount_cents > limit_cents else {"action": "credit", "rule": "R1"}


class CreditDesk:
    def __init__(self, store, world, run_id, emit):
        self.store, self.world, self.run, self.emit = store, world, run_id, emit
        # Core's retry loop calls retry_pending() from its own thread while a delivery may still be inside its credit call. A step whose
        # key is in this set is being worked on right now, by a delivery or by a retry: nobody else may send it.
        self._busy, self._mu = set(), threading.Lock()

    def _claim(self, key) -> bool:
        with self._mu:
            if key in self._busy:
                return False
            self._busy.add(key)
            return True

    def _release(self, key):
        with self._mu:
            self._busy.discard(key)

    def _limit(self, virtual_now):
        v = self.store.version_for(virtual_now, self.run)
        return v, int((self.store.version_params(v, self.run) or {}).get("limit_cents", LIMIT_CENTS))

    def _call(self, calls, tool, args, key=None):
        """One world call, recorded for the delivery evidence (tool, args, outcome class; no tokens ever pass through here)."""
        entry = {"tool": tool, "args": dict(args), **({"idempotency_key": key} if key else {})}
        calls.append(entry)
        try:
            out = self.world.call(tool, args, key=key) if key else self.world.call(tool, args)
            entry["outcome"] = "ok"
            return out
        except Exception as e:
            entry["outcome"] = f"{type(e).__name__}" + (f":{e.code}" if getattr(e, "code", None) else "")
            raise

    def _credit(self, step_key, request_id, account, amount, calls):
        """One exactly-once credit: the world key is `credit:<request_id>`; a lost answer stays SENT and is retried with the same key."""
        try:
            self._call(calls, "accounts_credit", {"account": account, "amount_cents": amount}, key=f"credit:{request_id}")
        except (Transient, Uncertain):
            return                                                          # unknown outcome: the step stays SENT for retry_pending
        except Refused as e:
            self.store.mark_step(step_key, "FAILED", getattr(e, "code", None) or "refused")
            return
        self.store.mark_step(step_key, "DONE")

    def handle_delivery(self, kind, request_id, payload, virtual_now):
        if kind != "credit.requested":
            return None
        calls = []
        try:
            return self._deliver(request_id, payload, virtual_now, calls)
        finally:
            self.emit({"request_id": request_id, "world_calls": calls})      # Core merges this into the delivery's evidence line

    def _deliver(self, request_id, payload, virtual_now, calls):
        version, limit = self._limit(virtual_now)
        account, amount = (payload or {}).get("account"), (payload or {}).get("amount_cents")
        known = self._call(calls, "accounts_get", {"account": account}) if isinstance(account, str) and account else None
        d = decide(amount, limit, known)
        if d["action"] == "reject":
            why = {"R2": f"amount {amount} is above the credit limit of {limit} cents", "R3": "unknown or frozen account, or a malformed request"}[d["rule"]]
            return Result("rejected", f"{d['rule']}: not credited; {why}", version, (d["rule"],))
        key = scope(self.run, f"credit:{request_id}")
        if not self._claim(key):
            return Result("deferred", "R4: this request is already being worked on", version, ("R4",))
        try:
            step, created = self.store.begin_step(key, request_id, account, "credit", str(amount), version)
            if created or step["state"] in ("INTENT", "SENT"):
                self.store.mark_step(key, "SENT")
                self._credit(key, request_id, account, amount, calls)
        finally:
            self._release(key)
        step = self.store.get_step(key)
        if step["state"] == "DONE":
            return Result("handled", f"R1: credited {amount} cents to {account} (limit {limit} cents)", version, ("R1", "R4"))
        if step["state"] == "FAILED":
            code = step["response"] or "refused"
            rule = "R3: " if code in ("unknown_account", "account_frozen") else ""      # only these refusals are the R3 case
            return Result("rejected", f"{rule}the credit service refused the credit to {account} ({code})", version, ("R3",) if rule else ())
        return Result("deferred", f"R4: credit to {account} not confirmed yet; it will be retried with the same key", version, ("R4",))

    def handle_event(self, event_type, data) -> bool:
        return False

    def retry_pending(self):
        for s in self.store.stuck_steps():
            if s["key"].startswith(scope(self.run, "credit:")) and self._claim(s["key"]):
                calls = []
                try:
                    self._credit(s["key"], s["request"], s["target"], int(s["value"]), calls)
                finally:
                    self._release(s["key"])
                    self.emit({"request_id": "retry", "retry_of": s["request"], "world_calls": calls})


class CreditDeskProduct(NullProduct):
    name = "Credit desk"
    notes = "Simworld demonstration product: credits accounts once per request under a credit limit."
    tools = Tools(mutating={"notes_post"}, consequential={"accounts_credit"}, observed={"accounts_get"})
    rules_version = "1"
    rules_source = "demo/simworld/product.py (synthetic scenario; persona answers are scripted test data)"
    instructions = INSTRUCTIONS
    app = "app:handle"

    def version_label(self, version):
        return {"1": "1.0.0", "2": "2.0.0"}.get(version, version)

    def mold(self, discovery):
        return ("# Credit desk mold\n\n> Synthetic scenario (demo/simworld). Not a client.\n\nCredits an account for a `credit.requested` request, once.\n\n"
                + "\n".join(f"- {k}: {v}" for k, v in RULES.items()))

    def rules(self, brief, findings):
        return dict(RULES)

    def high_risk(self, rules):
        return list(rules)          # every rule here decides whether, or how often, money is credited

    def change_from_text(self, text, virtual_now, findings=None):
        m = CHANGE.search(text or "")
        if not m:
            return None
        parse_virtual(virtual_now)                                          # an unreadable instant raises: never a change effective at a guessed time
        return {"version": "2", "params": {"limit_cents": int(m.group(1))}}

    def make_desk(self, store, world, run_id, emit):
        return CreditDesk(store, world, run_id, emit)
