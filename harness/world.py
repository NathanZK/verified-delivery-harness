"""Sim Hours world client. Reusable: tool names and tokens, no Halden rules.

Token choice is by tool and copy, never by phase: factory-only tools and the practice copy use
the factory token; the live copy uses the app token. An explicit 503 on a mutation (not executed) is retried
with the same idempotency key; an ambiguous failure (timeout, dropped connection) is "uncertain" and never resent here.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Callable

FACTORY_ONLY = {"view", "ask_person", "mark_build_complete", "report_change_live", "practice_reset"}
# Service mutations. Names follow the brief; anything not listed is treated as a read.
MUTATING = {
    "helpdesk_reply", "helpdesk_note", "helpdesk_set_status",
    "payments_refund", "payments_credit", "payments_exchange", "payments_replacement", "payments_label",
    "teamchat_request_approval", "teamchat_post",
}
MONEY = {"payments_refund", "payments_credit", "payments_exchange", "payments_replacement", "payments_label"}


class WorldError(Exception):
    pass


class Transient(WorldError):
    """503, timeout, connection error: the call may or may not have happened."""


class Unavailable(Transient):
    """An explicit 503 / unavailable answer: the call was not executed, so a bounded retry is safe."""


class Refused(WorldError):
    """A definite refusal from the world (for example a refund over the line's remaining amount)."""


class Uncertain(WorldError):
    """A mutation hit an ambiguous failure (timeout, dropped connection): it may have executed.
    Recovery establishes the facts before any resend."""


def _scrub(text: str, *secrets: str) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "[redacted]")
    return text


def _is_503(msg: str) -> bool:
    return any(x in msg.lower() for x in ("503", "unavailable", "temporar"))


def describe_error(e: BaseException) -> str:
    """The MCP client wraps HTTP errors in ExceptionGroups: describe every leaf, including HTTP status codes."""
    if isinstance(e, BaseExceptionGroup):
        return "; ".join(describe_error(x) for x in e.exceptions)
    code = getattr(getattr(e, "response", None), "status_code", None)
    return f"{type(e).__name__}: {e}" + (f" (HTTP {code})" if code else "")


def mcp_transport(url: str, timeout: float = 30.0) -> Callable[[str, str, dict], dict]:
    """Production transport: one short MCP session per call (volume is tiny; simpler than pooling)."""
    async def _acall(token, tool, args):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        async with streamablehttp_client(url, headers={"Authorization": f"Bearer {token}"}, timeout=timeout) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                if tool == "__list_tools__":
                    listed = await session.list_tools()
                    return {"tools": {t.name: t.inputSchema for t in listed.tools}}
                return await session.call_tool(tool, args)

    def call(token, tool, args):
        try:
            res = asyncio.run(asyncio.wait_for(_acall(token, tool, args), timeout))
        except Exception as e:  # network, timeout, protocol: unknown outcome
            msg = _scrub(describe_error(e), token)
            raise (Unavailable if _is_503(msg) else Transient)(msg) from None
        if isinstance(res, dict):
            return res
        text = "".join(getattr(c, "text", "") for c in (res.content or []))
        data = getattr(res, "structuredContent", None)
        if data is None:
            try:
                data = json.loads(text) if text else {}
            except ValueError:
                data = {"text": text}
        if getattr(res, "isError", False):
            msg = _scrub(text or json.dumps(data)[:300], token)
            if _is_503(msg):
                raise Unavailable(msg)
            raise Refused(msg)
        return data if isinstance(data, dict) else {"result": data}
    return call


class WorldPair:
    def __init__(self, mcp_url: str, factory_token: str, app_token: str,
                 transport: Callable[[str, str, dict], dict] | None = None,
                 max_retries: int = 4, sleep: Callable[[float], None] = time.sleep, base_delay: float = 0.5):
        self.factory_token, self.app_token = factory_token, app_token
        self.transport = transport or mcp_transport(mcp_url)
        self.max_retries, self.sleep, self.base_delay = max_retries, sleep, base_delay

    def _token(self, tool: str, copy: str | None) -> str:
        if tool in FACTORY_ONLY:
            if copy == "live":
                raise ValueError(f"{tool} is a factory-token tool and cannot target the live copy")
            return self.factory_token
        return self.factory_token if copy == "practice" else self.app_token  # services default to the live copy

    def call(self, tool: str, args: dict | None = None, key: str | None = None, copy: str | None = None) -> dict:
        args = dict(args or {})
        token = self._token(tool, copy)
        if tool in MUTATING:
            if not key:
                raise ValueError(f"{tool} changes state and needs an idempotency key")
            args["idempotency_key"] = key
        attempts = 0
        while True:
            try:
                return self.transport(token, tool, args)
            except Transient as e:
                msg = _scrub(str(e), self.factory_token, self.app_token)
                if tool in MUTATING and not isinstance(e, Unavailable):
                    raise Uncertain(msg) from None       # timeout / dropped connection: may have executed
                # an explicit 503 means the call was not executed: retry with the SAME idempotency key (args are reused)
                if attempts >= self.max_retries:
                    raise (Unavailable if isinstance(e, Unavailable) else Transient)(msg) from None
                attempts += 1
                self.sleep(min(self.base_delay * 2 ** (attempts - 1), 4.0))

    def list_tools(self, copy: str = "practice") -> dict:
        return self.transport(self._token("tools/list", copy), "__list_tools__", {})
