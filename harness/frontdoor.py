"""MCP front door (Streamable HTTP, stateless) with Standard Webhooks signature verification.

Calls from Sim Hours are verified with the endpoint registration secret. Webhooks from the world
are verified with the per-run world.webhook_secret on a separate route. The two secrets are never
interchangeable. A webhook-id seen before replays its stored response and acts on nothing.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

from harness.core import Core
from harness.webhooks import verify


def _hdrs(scope) -> dict:
    return {k.decode().lower(): v.decode() for k, v in scope["headers"]}


class SignedMCP:
    """Pure ASGI wrapper: verify, dedupe by webhook-id, capture the response for replay."""

    def __init__(self, app, core: Core):
        self.app, self.core = app, core

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/mcp"):
            return await self.app(scope, receive, send)
        body = b""
        while True:
            msg = await receive()
            body += msg.get("body", b"")
            if not msg.get("more_body"):
                break
        secret = self.core.cfg.signing_secret
        mode = self.core.s.kv_get("key_mode:registration")
        res = verify(secret, _hdrs(scope), body, mode=mode) if secret else None
        if res is None or not res.ok:
            reason = "not_configured" if res is None else res.reason
            self.core.s.diag("auth.rejected", {"reason": reason, "path": scope["path"]})
            return await self._plain(send, 401 if res else 503, {"error": reason})
        if mode is None:
            self.core.s.kv_set("key_mode:registration", res.key_mode)       # AUTH-5: fix the derivation after the first success
        state, stored = self.core.s.claim_webhook(res.msg_id, stale_before=self.core.started)
        if state == "in_progress":
            end = time.time() + self.core.cfg.webhook_wait_s
            while time.time() < end and state == "in_progress":
                await asyncio.sleep(0.05)
                state, stored = self.core.s.claim_webhook(res.msg_id, stale_before=self.core.started)
            if state == "in_progress":
                return await self._plain(send, 503, {"error": "first copy still processing"})
        if state == "done":
            return await self._replay(send, stored, body)
        cap = {"status": 500, "ct": "application/json", "body": b""}

        async def recv():
            return {"type": "http.request", "body": body, "more_body": False}

        async def snd(m):
            if m["type"] == "http.response.start":
                cap["status"] = m["status"]
                for k, v in m.get("headers", []):
                    if k.lower() == b"content-type":
                        cap["ct"] = v.decode()
            elif m["type"] == "http.response.body":
                cap["body"] += m.get("body", b"")
            await send(m)
        await self.app(scope, recv, snd)
        self.core.s.finish_webhook(res.msg_id, cap["status"], json.dumps({"ct": cap["ct"], "body": cap["body"].decode("utf-8", "replace")}))

    async def _replay(self, send, stored, body):
        status, blob = stored
        data = json.loads(blob)
        text = data["body"]
        try:                                    # the retry's JSON-RPC id may differ from the first call's
            new_id = json.loads(body).get("id")
            obj = json.loads(text)
            if isinstance(obj, dict) and new_id is not None:
                obj["id"] = new_id
                text = json.dumps(obj)
        except (ValueError, AttributeError):
            pass
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", data["ct"].encode())]})
        await send({"type": "http.response.body", "body": text.encode()})

    async def _plain(self, send, status, obj):
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": json.dumps(obj).encode()})


def create_app(core: Core):
    mcp = FastMCP(core.cfg.name, stateless_http=True, json_response=True,
                  transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))

    # describe, submit_order and order_status are SQLite plus a queue push (milliseconds): run them inline so a
    # burst of slow deliveries can never delay them past their 5 s / 10 s limits.
    @mcp.tool()
    async def describe() -> dict:
        """Health check and identity."""
        return core.describe()

    @mcp.tool()
    async def submit_order(order_id: str, run_id: str, kind: str = "new_product", product_id: str | None = None,
                           client_name: str = "", request_text: str = "", world: dict | None = None,
                           virtual_now: Any = "", model_gateway: dict | None = None) -> dict:
        """Place a new_product or change order. Acknowledges at once; work continues in the background."""
        a = dict(order_id=order_id, run_id=run_id, kind=kind, product_id=product_id, client_name=client_name,
                 request_text=request_text, world=world or {}, virtual_now=virtual_now)
        return core.submit_order(a)

    @mcp.tool()
    async def order_status(order_id: str) -> dict:
        """State of an order, from persisted state."""
        return core.order_status(order_id)

    @mcp.tool()
    async def deliver(request_id: str, product_id: str = "", kind: str = "", virtual_now: Any = "",
                      payload: dict | None = None) -> dict:
        """Serve one live request through the product's current version."""
        a = dict(request_id=request_id, product_id=product_id, kind=kind, virtual_now=virtual_now, payload=payload or {})
        return await asyncio.get_running_loop().run_in_executor(core.deliver_pool, core.deliver, a)

    app = mcp.streamable_http_app()

    async def world_webhook(request: Request):
        body = await request.body()
        headers = dict(request.headers)
        for run_id, secret in core.webhook_secrets():
            wmode = core.s.kv_get(f"key_mode:world:{run_id}")
            res = verify(secret, headers, body, mode=wmode)
            if res.ok:
                if wmode is None:
                    core.s.kv_set(f"key_mode:world:{run_id}", res.key_mode)
                core.accept_webhook(res.msg_id, run_id, body.decode("utf-8", "replace"))
                return JSONResponse({"ok": True})
        core.s.diag("webhook.rejected", {"len": len(body)})
        return JSONResponse({"error": "bad signature"}, status_code=401)

    async def health(request: Request):
        return JSONResponse({"ok": True})

    app.add_route("/webhooks/world", world_webhook, methods=["POST"])
    app.add_route("/health", health, methods=["GET"])
    return SignedMCP(app, core)
