"""Run the harness: python -m harness  (configuration from the environment)."""
import os

import uvicorn

from harness.config import Config
from harness.core import Core
from harness.frontdoor import create_app
from harness.halden.product import HaldenProduct
from harness.store import Store


def main():
    cfg = Config.from_env()
    os.makedirs(os.path.dirname(cfg.db_path) or ".", exist_ok=True)
    core = Core(cfg, Store(cfg.db_path), HaldenProduct())
    uvicorn.run(create_app(core), host="0.0.0.0", port=cfg.port, log_level="info")


if __name__ == "__main__":
    main()
