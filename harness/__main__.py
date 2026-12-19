"""Run the harness: python -m harness  (configuration from the environment).

TRANSPORT=relay (default): connect out to the Sim Hours relay and work its inbox; no inbound port.
TRANSPORT=https: serve the signed MCP front door with uvicorn.
HARNESS_PRODUCT=package.module:Class selects the client product; it is required (`null` is the explicit do-nothing product).
"""
import fcntl
import os
import signal
import sys
import threading

from harness.config import Config
from harness.core import Core, start_blocker
from harness.product import ProductError, load_product
from harness.store import Store


def main():
    cfg = Config.from_env()
    if cfg.transport not in ("relay", "https"):
        sys.exit(f"TRANSPORT must be 'relay' or 'https', got {cfg.transport!r}")
    if cfg.transport == "relay" and not (cfg.relay_url and cfg.relay_key):
        sys.exit("TRANSPORT=relay needs SIMHOURS_RELAY_URL and SIMHOURS_RELAY_KEY in the environment")
    from harness.credentials import check_env_file
    for envfile in (os.path.join(os.getcwd(), ".env"), os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")):
        problem = check_env_file(envfile)           # a secret file readable by other users is a startup error, never a warning
        if problem:
            sys.exit(f"refusing to start: {problem}")
    try:
        product = load_product(os.environ.get("HARNESS_PRODUCT", ""))
    except ProductError as e:
        sys.exit(f"refusing to start: {e}")
    if getattr(product, "requires_pipeline", False) and not cfg.pipeline:
        sys.exit("refusing to start: this product is built by the pipeline; set PIPELINE=1")
    os.makedirs(os.path.dirname(cfg.db_path) or ".", exist_ok=True)
    lock = open(cfg.db_path + ".lock", "a")          # held for the life of the process: two harnesses would both resume the same orders
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(f"refusing to start: another harness is using {cfg.db_path}")
    blocker = start_blocker(os.environ.get("HARNESS_START", ""), cfg.db_path)
    if blocker:
        sys.exit(f"refusing to start: {blocker}")
    store = Store(cfg.db_path)
    pipe = None
    if cfg.pipeline:
        from harness.pipeline import Pipeline
        pipe = Pipeline.from_env(store)
    core = Core(cfg, store, product, pipeline=pipe)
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
