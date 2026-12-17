import base64
import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from harness.config import Config
from harness.core import Core
from harness.frontdoor import create_app
from harness.store import Store
from harness.webhooks import sign
from tests.fakes import FakeWorld
from tests.support import ChargeProduct

REG_SECRET = "whsec_" + base64.b64encode(b"registration-secret-24b!").decode()
WORLD_SECRET = "whsec_" + base64.b64encode(b"world-webhook-secret-24b").decode()
ACCEPT = "application/json, text/event-stream"


class Rig:
    def __init__(self, tmp_path):
        self.fw = FakeWorld()
        self.cfg = Config(signing_secret=REG_SECRET, public_base_url="https://harness.example", transport="https", db_path=str(tmp_path / "h.db"),
                          evidence_dir=str(tmp_path / "ev"), repo_url="https://github.com/x/y", deliver_budget_s=5, webhook_wait_s=2, retry_base_s=0.01, change_deadline_s=6)
        self.start()

    def start(self):
        self.store = Store(self.cfg.db_path)
        self.core = Core(self.cfg, self.store, ChargeProduct(), world_factory=lambda w: self.fw.pair(),
                         commit_fn=lambda: "abc123def456")
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.server = uvicorn.Server(uvicorn.Config(create_app(self.core), host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True); self.thread.start()
        for _ in range(100):
            if self.server.started:
                break
            time.sleep(0.05)
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=15)
        self._n = 0

    def stop(self):
        self.server.should_exit = True; self.thread.join(5); self.http.close()

    # -- signed requests ----------------------------------------------------------------
    def post(self, path, body: bytes, secret=REG_SECRET, msg_id=None, ts=None, headers=None):
        self._n += 1
        msg_id = msg_id or f"msg_{self._n}_{time.time_ns()}"
        ts = int(time.time()) if ts is None else ts
        h = {"content-type": "application/json", "accept": ACCEPT, "webhook-id": msg_id, "webhook-timestamp": str(ts),
             "webhook-signature": sign(secret, msg_id, ts, body)}
        h.update(headers or {})
        return self.http.post(path, content=body, headers=h)

    def rpc(self, method, params=None, rid=1, **kw):
        body = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}).encode()
        return self.post("/mcp", body, **kw)

    def tool(self, name, args=None, **kw):
        r = self.rpc("tools/call", {"name": name, "arguments": args or {}}, **kw)
        assert r.status_code == 200, r.text
        res = r.json()["result"]
        return res.get("structuredContent") or json.loads(res["content"][0]["text"])

    def wait_state(self, order_id, state, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            st = self.tool("order_status", {"order_id": order_id})
            if st["state"] == state:
                return st
            time.sleep(0.05)
        raise AssertionError(f"order {order_id} never reached {state}: {st}")

    def world_block(self, secret=WORLD_SECRET):
        return {"mcp_url": "https://world/mcp", "factory_token": "F", "app_token": "A", "webhook_secret": secret,
                "inbound_url": "https://world/inbound", "inbound_secret": "x", "expires_at": "2099-01-01T00:00:00Z"}

    def order(self, order_id="o1", run_id="run1", kind="new_product", **kw):
        a = dict(order_id=order_id, run_id=run_id, kind=kind, client_name="Client", request_text="charge desk",
                 world=self.world_block(), virtual_now="2025-12-14T08:00:00Z")
        a.update(kw)
        return self.tool("submit_order", a)

    def go_live(self, order_id="o1", run_id="run1"):
        self.order(order_id, run_id)
        self.wait_state(order_id, "live")


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.stop()


@pytest.fixture(autouse=True)
def _no_real_coding_agent(monkeypatch):
    """No test may start a real coding agent (it costs quota). Real runs need VDH_LIVE=1, which no test or CI job sets."""
    import os
    from harness import agent, agentbase, claude_code
    if os.environ.get("VDH_LIVE") == "1":
        return

    def boom(*a, **k):
        raise AssertionError("a test tried to start a real coding agent; inject a fake runner/spawner")
    for mod in (agentbase, agent, claude_code):
        for n in ("spawn", "run_cmd"):
            if hasattr(mod, n):
                monkeypatch.setattr(mod, n, boom)
    monkeypatch.delenv("VDH_ALLOW_COSTLY", raising=False)
