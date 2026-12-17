"""Demonstration product 2: a text slugifier. Unrelated to product 1 in domain, rules, deliveries and planted bugs."""
from __future__ import annotations

import re

from harness.product import NullProduct, Result

BRIEF = "Build a small Python module `slugs` with a function `slugify(text)` that turns a title into a URL slug, and pytest tests for it."
RULES = {"lower": "`slugs.slugify(text)` lower-cases the text.",
         "separator": "Every run of characters that are not ASCII letters or digits becomes a single `-`.",
         "trim": "No leading or trailing `-` in the result.",
         "empty": "Text with no letters or digits gives an empty string."}
PLANTED = [{"id": "no-lower", "rule": "lower", "file": "slugs.py", "old": ".lower()", "new": ""},
           {"id": "no-trim", "rule": "trim", "file": "slugs.py", "old": ".strip(\"-\")", "new": ""}]


class Desk:
    def __init__(self, store, world, run_id, emit):
        pass

    def handle_delivery(self, kind, request_id, payload, virtual_now):
        if kind != "text.slugify":
            return None
        return Result("handled", re.sub(r"[^a-z0-9]+", "-", str(payload["text"]).lower()).strip("-"), "1", ("separator",))

    def handle_event(self, event_type, data) -> bool:
        return False

    def retry_pending(self):
        return None


class SlugProduct(NullProduct):
    name = "Text slugifier"
    notes = "Demonstration product."
    rules_version = "2"
    rules_source = "examples/slugify/product.py"
    planted = PLANTED
    smoke_brief = BRIEF

    def mold(self, discovery):
        return "# Text slugifier mold\n\nTurns titles into URL slugs. Rules: " + ", ".join(RULES) + "."

    def rules(self, brief, findings):
        return dict(RULES)

    def make_desk(self, store, world, run_id, emit):
        return Desk(store, world, run_id, emit)
