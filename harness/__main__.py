"""Run the harness: python -m harness  (configuration from the environment).

TRANSPORT=relay (default): connect out to the Sim Hours relay and work its inbox; no inbound port.
TRANSPORT=https: serve the signed MCP front door with uvicorn.
"""
import os
import signal
import sys
import threading

from harness.config import Config
from harness.core import Core
from harness.halden.product import HaldenProduct
from harness.store import Store


def main():
    cfg = Config.from_env()
    if cfg.transport not in ("relay", "https"):
        sys.exit(f"TRANSPORT must be 'relay' or 'https', got {cfg.transport!r}")
    if cfg.transport == "relay" and not (cfg.relay_url and cfg.relay_key):
        sys.exit("TRANSPORT=relay needs SIMHOURS_RELAY_URL and SIMHOURS_RELAY_KEY in the environment")
    os.makedirs(os.path.dirname(cfg.db_path) or ".", exist_ok=True)
    store = Store(cfg.db_path)
    core = Core(cfg, store, HaldenProduct())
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
