"""A product-neutral test product: charges an account once per delivery, and recognises one change order. It exercises the same seams a
client product would (Tools, the step ledger, the version schedule, deliveries and events) without any client rules."""
from __future__ import annotations

import json

from harness.product import NullProduct, Result
from harness.store import scope
from harness.world import Refused, Tools, Transient, Uncertain

CHANGE = "Switch to version two: charges now post a note."
TOOLS = Tools(mutating={"notes_post"}, consequential={"ledger_charge"}, observed={"ledger_get", "ledger_list"})


class ChargeDesk:
    def __init__(self, store, world, run_id, emit):
        self.store, self.world, self.run = store, world, run_id

    def _charge(self, key, account, amount):
        try:
            resp = self.world.call("ledger_charge", {"account": account, "amount": amount}, key=key)
        except (Transient, Uncertain):
            return None                                   # unknown outcome: stays SENT, retried with the same key
        except Refused:
            self.store.mark_step(key, "FAILED")
            return "refused"
        self.store.mark_step(key, "DONE", json.dumps(resp))
        return "done"

    def handle_delivery(self, kind, request_id, payload, virtual_now):
        if kind != "work.created":
            return None
        version = self.store.version_for(virtual_now, self.run)
        key = scope(self.run, f"charge:{request_id}")
        step, created = self.store.begin_step(key, request_id, payload["account"], "charge", str(payload.get("amount", 100)), version)
        if created or step["state"] in ("INTENT", "SENT"):
            self.world.call("ledger_get", {"account": payload["account"]})          # a read before the charge is made
            self.store.mark_step(key, "SENT")
            self._charge(key, payload["account"], int(payload.get("amount", 100)))
        state = self.store.get_step(key)["state"]
        status = {"DONE": "handled", "FAILED": "rejected"}.get(state, "deferred")
        if version == "2" and state == "DONE":
            self.world.call("notes_post", {"text": f"charged {request_id}"}, key=scope(self.run, f"note:{request_id}"))
        return Result(status, f"charge {state.lower()}", version, ("C1",))

    def handle_event(self, event_type, data) -> bool:
        if event_type != "charge.settled":
            return False
        if self.store.claim_event("charge.settled", str(data.get("id"))):
            self.store.diag("charge.settled", data)
        return True

    def retry_pending(self):
        for s in self.store.stuck_steps():
            if s["key"].startswith(scope(self.run, "charge:")):
                self._charge(s["key"], s["target"], int(s["value"]))


class ChargeProduct(NullProduct):
    name = "Charge desk"
    notes = "Test product."
    tools = TOOLS

    def version_label(self, version):
        return {"1": "1.0.0", "2": "1.1.0"}.get(version, version)

    def mold(self, discovery):
        return "# Charge desk mold\n\nCharges an account once per delivery.\n\n- (nothing confirmed beyond the brief)"

    def change_from_text(self, text, virtual_now, findings=None):
        from harness.vtime import parse_virtual
        if "version two" in (text or "").lower():
            parse_virtual(virtual_now)                    # an unreadable instant raises, as a real product's date rules would
            return {"version": "2", "params": {}}
        return None

    def plan_questions(self, people):
        """Fixed fallback questions for when the discovery model fails: [(persona_id, topic, question)], [topics not asked]."""
        qs = ("What should the charge desk know from your side that is easy to get wrong?", "Which requests must always go to a person?", "How should outages and retries be handled?")
        return [(p["id"], "general", q) for p in people for q in qs], []

    def make_desk(self, store, world, run_id, emit):
        return ChargeDesk(store, world, run_id, emit)
