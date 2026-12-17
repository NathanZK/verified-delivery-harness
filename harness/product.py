"""The product seam: the one place the generic core meets a client's business rules.

A product is any object with the attributes below; `Core` never imports client code. To build for a client, write a module with
a class like `NullProduct`, then point `HARNESS_PRODUCT=package.module:Class` at it (default: `harness.product:NullProduct`).

  name            str; its first word names the mold file under evidence/
  notes           str; the release note reported with mark_build_complete
  tools           harness.world.Tools; which world tools mutate state, move money or are worth recording the shape of
  version_label(v)                 -> the label the world is told for internal version `v` ("1" is the first)
  mold(discovery)                  -> markdown describing what was built, and what discovery found
  change_from_text(text, now)      -> {"version", "params"} for a recognised change order, else None
  make_desk(store, world, run, emit) -> a desk (below)
  plan_questions(personas)         -> optional: ([(persona_id, topic, question)], not_asked); fixed questions when the model fails
  rules(brief, findings)           -> optional: {rule_id: text}, the client rules the hidden checks must cover (PIPELINE=1); none => the build is refused

A desk answers one run's deliveries and events:

  handle_delivery(kind, request_id, payload, virtual_now) -> Result, or None for a kind it does not handle
  handle_event(event_type, data)  -> True if the world webhook was handled
  retry_pending()                 -> finish work an earlier crash or timeout left half done (idempotent)
"""
from __future__ import annotations

from dataclasses import dataclass

from harness.world import Tools


@dataclass
class Result:
    status: str                 # handled | deferred | rejected (the delivery contract's statuses)
    summary: str
    version: str = "1"          # internal version that served it; the core turns it into version_label
    clauses: tuple = ()         # rule ids applied, kept in the delivery evidence


class NullDesk:
    """Acknowledges every delivery and does nothing: the smallest desk that satisfies the contract."""

    def __init__(self, store, world, run_id, emit):
        self.store, self.world, self.run_id, self.emit = store, world, run_id, emit

    def handle_delivery(self, kind, request_id, payload, virtual_now):
        return None

    def handle_event(self, event_type, data) -> bool:
        return False

    def retry_pending(self):
        return None


class NullProduct:
    name = "Generic product"
    notes = "Product-neutral harness build: acknowledges deliveries, performs no actions."
    tools = Tools()

    def version_label(self, version: str) -> str:
        return {"1": "1.0.0"}.get(version, version)

    def mold(self, discovery: dict) -> str:
        return "# Generic product mold\n\nNo client rules are built in. Replace NullProduct with a client product (harness/product.py)."

    def change_from_text(self, text: str, virtual_now: str, findings: dict | None = None):
        return None

    def make_desk(self, store, world, run_id, emit):
        return NullDesk(store, world, run_id, emit)
