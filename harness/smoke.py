"""Local end-to-end run of the pipeline on one small product (a temperature converter), for the owner to run by hand.

  python -m harness.smoke        (or HARNESS_SMOKE=1 beside the front door)

It needs real configuration and the owner's go-ahead: HARNESS_ROUTES (role -> agent, model, accepts; see README), HARNESS_GITHUB_TOKEN and
HARNESS_GITHUB_LOGIN (the bot), HARNESS_CHECKS_REPO, and HARNESS_ALLOW_GITHUB_WRITES=1. Without that go-ahead nothing is written to GitHub.
There is no default agent or model. It prints one `SMOKE {json}` line (the pipeline's outcome) and writes $EVIDENCE_DIR/smoke.json; the ledger
is under LEDGER_DIR and the harness-only evidence (per-rule results, planted bugs) under $EVIDENCE_DIR/pipeline/.
Tests use fakes (tests/test_pipeline_*.py); this module is not run by them against a real agent.
"""
from __future__ import annotations

import json
import os
import time
import uuid

from harness.pipeline import Pipeline
from harness.store import Store

PRODUCT = "smoke-c2f"
BRIEF = ("Build a small Python module `temperature` with a function `celsius_to_fahrenheit(c)` and pytest tests for it (0 -> 32, 100 -> 212).")
RULES = {"c2f": "Module `temperature`, function `celsius_to_fahrenheit(c)`: converts degrees Celsius to degrees Fahrenheit, F = C * 9/5 + 32, returned as a number.",
         "negative": "It is exact for negative temperatures, including -40 where both scales agree.",
         "fractional": "It is exact for fractional values, including body temperature (37 C is 98.6 F)."}
PLANTED = [{"id": "wrong-offset", "rule": "c2f", "file": "temperature.py", "old": "+ 32", "new": "+ 31"},
           {"id": "wrong-ratio", "rule": "fractional", "file": "temperature.py", "old": "9 / 5", "new": "9 / 4"},
           {"id": "dropped-offset", "rule": "negative", "file": "temperature.py", "old": " + 32", "new": ""}]


def run(env=None, pipeline=None, store=None) -> dict:
    env = dict(os.environ if env is None else env)
    store = store or Store(env.get("HARNESS_DB", "data/harness.db"))
    pipeline = pipeline or Pipeline.from_env(store, env)
    order = env.get("SMOKE_ORDER") or f"smoke-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{uuid.uuid4().hex[:6]}"
    out = pipeline.run({"product": PRODUCT, "order_id": order, "brief": BRIEF, "rules": RULES, "planted": PLANTED})
    line = json.dumps(out, default=str)
    print("SMOKE " + line, flush=True)
    d = env.get("EVIDENCE_DIR")
    if d:
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "smoke.json"), "w") as fh:
            fh.write(line)
    return out


if __name__ == "__main__":
    run()
