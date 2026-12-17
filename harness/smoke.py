"""Local end-to-end run of the pipeline on one small demonstration product, for the owner to run by hand.

  HARNESS_PRODUCT=examples.temperature.product:TemperatureProduct python -m harness.smoke        (or HARNESS_SMOKE=1 beside the front door)

The product comes from HARNESS_PRODUCT through the same contract as a real order (harness/product.py); there is no built-in product, so an unset
value refuses. The demonstration products live in examples/, not here. The brief is the product's `smoke_brief` (default: its name).

It needs real configuration and the owner's go-ahead: HARNESS_ROUTES (role -> agent, model, accepts; see README), HARNESS_GITHUB_TOKEN and
HARNESS_GITHUB_LOGIN (the bot), HARNESS_CHECKS_REPO, and HARNESS_ALLOW_GITHUB_WRITES=1. Without that go-ahead nothing is written to GitHub.
There is no default agent or model. It prints one `SMOKE {json}` line (the pipeline's outcome) and writes $EVIDENCE_DIR/smoke.json; the ledger
is under LEDGER_DIR and the harness-only evidence (per-rule results, planted bugs) under $EVIDENCE_DIR/pipeline/.
Tests use fakes (tests/test_pipeline_*.py); this module is not run by them against a real agent.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid

from harness.pipeline import Pipeline
from harness.product import load_product, resolve_inputs
from harness.store import Store


def run(env=None, pipeline=None, store=None) -> dict:
    env = dict(os.environ if env is None else env)
    store = store or Store(env.get("HARNESS_DB", "data/harness.db"))
    pipeline = pipeline or Pipeline.from_env(store, env)
    order = env.get("SMOKE_ORDER") or f"smoke-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{uuid.uuid4().hex[:6]}"
    product = load_product(env.get("HARNESS_PRODUCT", ""))
    brief = getattr(product, "smoke_brief", None) or f"Build: {product.name}."
    inputs = resolve_inputs(product, brief, None)           # refuses (ProductError) when the product supplies no valid rules
    slug = re.sub(r"[^a-z0-9]+", "-", product.name.split()[0].lower()).strip("-")[:30] or "product"
    out = pipeline.run({"product": f"smoke-{slug}", "order_id": order, "brief": brief, "rules": inputs.rules, "inputs": inputs,
                        "planted": getattr(product, "planted", None)})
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
