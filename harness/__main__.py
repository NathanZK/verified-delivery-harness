"""Run the harness: python -m harness  (configuration from the environment).

TRANSPORT=relay (default): connect out to the Sim Hours relay and work its inbox; no inbound port.
TRANSPORT=https: serve the signed MCP front door with uvicorn.
HARNESS_PRODUCT=package.module:Class selects the client product (default harness.product:NullProduct).
"""
import importlib
import os
import signal
import sys
import threading

from harness.config import Config
from harness.core import Core
from harness.store import Store


def load_product(spec: str):
    """HARNESS_PRODUCT=package.module:Class -> an instance. Default is the product-neutral NullProduct."""
    module, _, attr = (spec or "harness.product:NullProduct").partition(":")
    return getattr(importlib.import_module(module), attr or "Product")()


def main():
    cfg = Config.from_env()
    if cfg.transport not in ("relay", "https"):
        sys.exit(f"TRANSPORT must be 'relay' or 'https', got {cfg.transport!r}")
    if cfg.transport == "relay" and not (cfg.relay_url and cfg.relay_key):
        sys.exit("TRANSPORT=relay needs SIMHOURS_RELAY_URL and SIMHOURS_RELAY_KEY in the environment")
    os.makedirs(os.path.dirname(cfg.db_path) or ".", exist_ok=True)
    store = Store(cfg.db_path)
    pipe = None
    if cfg.pipeline:
        from harness.pipeline import Pipeline
        pipe = Pipeline.from_env(store)
    core = Core(cfg, store, load_product(os.environ.get("HARNESS_PRODUCT", "")), pipeline=pipe)
    if os.environ.get("HARNESS_SMOKE") == "1":          # sandbox self-check beside the front door (harness/smoke.py)
        from harness import smoke
        threading.Thread(target=smoke.run, name="smoke", daemon=True).start()
    if cfg.transport == "https":
        import uvicorn
        from harness.frontdoor import create_app
        uvicorn.run(create_app(core), host="0.0.0.0", port=cfg.port, log_level="info")
        return
    from harness.relay import RelayRunner
    runner = RelayRunner(core, store, cfg)
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    runner.start()
    print(f"relay transport running ({cfg.relay_pollers} pollers); Ctrl-C to stop", flush=True)
    try:
        done.wait()
    except KeyboardInterrupt:
        pass
    runner.stop()


if __name__ == "__main__":
    main()
