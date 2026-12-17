"""Demonstration product 1: a temperature converter. Numeric, stateless, no world tools. Product-owned: rules, planted bugs, instructions."""
from __future__ import annotations

from harness.product import NullProduct, Result

BRIEF = "Build a small Python module `temperature` with a function `celsius_to_fahrenheit(c)` and pytest tests for it (0 -> 32, 100 -> 212)."
RULES = {"c2f": "Module `temperature`, function `celsius_to_fahrenheit(c)`: converts degrees Celsius to degrees Fahrenheit, F = C * 9/5 + 32, returned as a number.",
         "negative": "It is exact for negative temperatures, including -40 where both scales agree.",
         "fractional": "It is exact for fractional values, including body temperature (37 C is 98.6 F)."}
PLANTED = [{"id": "wrong-offset", "rule": "c2f", "file": "temperature.py", "old": "+ 32", "new": "+ 31"},
           {"id": "wrong-ratio", "rule": "fractional", "file": "temperature.py", "old": "9 / 5", "new": "9 / 4"},
           {"id": "dropped-offset", "rule": "negative", "file": "temperature.py", "old": " + 32", "new": ""}]


class Desk:
    def __init__(self, store, world, run_id, emit):
        pass

    def handle_delivery(self, kind, request_id, payload, virtual_now):
        if kind != "convert.c2f":
            return None
        return Result("handled", f"{payload['c'] * 9 / 5 + 32:g}", "1", ("c2f",))

    def handle_event(self, event_type, data) -> bool:
        return False

    def retry_pending(self):
        return None


class TemperatureProduct(NullProduct):
    name = "Temperature converter"
    notes = "Demonstration product."
    rules_version = "1"
    rules_source = "examples/temperature/product.py"
    instructions = "Pure Python, standard library only; tests run with pytest from the workspace root."
    planted = PLANTED
    smoke_brief = BRIEF

    def mold(self, discovery):
        return "# Temperature converter mold\n\nConverts Celsius to Fahrenheit. Rules: " + ", ".join(RULES) + "."

    def rules(self, brief, findings):
        return dict(RULES)

    def make_desk(self, store, world, run_id, emit):
        return Desk(store, world, run_id, emit)
