"""Sim Hours world client. Reusable: tokens, transport and retry rules; which tools mutate or are consequential comes from the product (Tools).

Token choice is by tool and copy, never by phase: factory-only tools and the practice copy use
the factory token; the live copy uses the app token. An explicit 503 on a mutation (not executed) is retried
with the same idempotency key; an ambiguous failure (timeout, dropped connection) is "uncertain" and never resent here.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable

from harness.backoff import backoff
from harness.shape import describe_mcp_result, structure, text_paths

FACTORY_ONLY = {"view", "ask_person", "mark_build_complete", "report_change_live", "practice_reset"}


@dataclass(frozen=True)
class Tools:
    """What a product declares about the world's service tools. Anything not listed is treated as a read.

    mutating: calls that change state. They need an idempotency key, are retried only on an explicit 503 with the same key, and an
              ambiguous failure (timeout, dropped connection) becomes Uncertain and is never resent here.
    consequential: the mutating calls whose success must be confirmed by their own payload, because someone relies on them having happened
              (any side effect the product cannot cheaply undo). An ok wrapper whose payload says failed/refused/... is a refusal.
    observed: reads whose response SHAPE is recorded (structure only, see harness/shape.py), because real shapes are rarely documented.
    """
    mutating: frozenset = frozenset()
    consequential: frozenset = frozenset()
    observed: frozenset = frozenset()

    def __post_init__(self):
        if any(isinstance(v, (str, bytes)) for v in (self.mutating, self.consequential, self.observed)):
            raise TypeError("Tools fields take a set of tool names, not a single string")
        object.__setattr__(self, "mutating", frozenset(self.mutating) | frozenset(self.consequential))   # consequential implies mutating
        object.__setattr__(self, "consequential", frozenset(self.consequential))
        object.__setattr__(self, "observed", frozenset(self.observed))


class WorldError(Exception):
    code = None             # the world's machine-readable error code when the refusal carried one (unwrap sets it)


class Transient(WorldError):
    """503, timeout, connection error: the call may or may not have happened."""


class Unavailable(Transient):
    """An explicit 503 / unavailable answer (an envelope error, or an action wrapper with status "unavailable"): treated as not executed. A bounded
    retry with the SAME idempotency key is safe either way, because a repeat with the same key answers the first result and changes nothing."""


class Refused(WorldError):
    """A definite refusal from the world (for example an amount over what remains)."""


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


def unwrap(resp):
    """The world answers every tool with {ok, data, error, grade} (seen live on `view` and `ask_person`). Return `data`;
    an ok:false answer is a definite refusal (Refused) or, for a 5xx/unavailable code, an Unavailable (the call did not run)."""
    if not isinstance(resp, dict) or "ok" not in resp or not ("data" in resp or "error" in resp):
        return resp
    err = resp.get("error")
    if resp.get("ok") is False or (resp.get("ok") is not True and err):
        if isinstance(err, dict):
            text = f"{err.get('code') or 'error'}: {err.get('message') or ''}".strip()
        else:
            text = str(err or "error")
        text = text[:300]
        # a structured error is classified by its code only: free text such as "temporarily frozen" is a refusal, never an outage
        code = err.get("code") if isinstance(err, dict) else None
        e = (Unavailable if _is_503(code if isinstance(code, str) and code else text) else Refused)(text)
        e.code = err.get("code") if isinstance(err, dict) and isinstance(err.get("code"), str) else None
        raise e
    data = resp.get("data")
    return data if isinstance(data, dict) else ({} if data is None else {"result": data})


class ActionResult(dict):
    """The payload of a service-tool answer, with the action wrapper's own fields kept in `.meta` (status, replayed, tool, ...)."""
    meta: dict = {}


_ACTION_KEYS = {"status", "replayed", "tool", "response"}


def peel_action(data, tool: str):
    """Service tools answer with an action wrapper `{status, replayed, tool, response}` (seen live on a read and several writes); the payload the adapters read is `response`. Peeled only when the wrapper is unmistakable: all four
    keys, `tool` equal to the tool just called, `status` "ok", `replayed` a bool and `response` an object or a list. Anything else (any other
    dict, even one that has a `response` key) is returned untouched."""
    if not (isinstance(data, dict) and _ACTION_KEYS <= set(data) and data.get("tool") == tool and data.get("status") == "ok"
            and isinstance(data.get("replayed"), bool) and isinstance(data.get("response"), (dict, list))):
        return data
    inner = data["response"]
    out = ActionResult(inner if isinstance(inner, dict) else {"result": inner})
    out.meta = {k: v for k, v in data.items() if k != "response"}
    return out


def non_ok_action(data, tool: str):
    """(code, message) when `data` is an UNMISTAKABLE action wrapper (all four keys, `tool` equal to the tool called, `replayed` a bool) whose
    status is not "ok": the world is saying the action did not succeed. None for everything else. The message carries the status and, if the
    payload names one, a short error code and a bounded error text; never the rest of the payload."""
    if not (isinstance(data, dict) and _ACTION_KEYS <= set(data) and data.get("tool") == tool and isinstance(data.get("replayed"), bool)):
        return None
    status = data.get("status")
    if status == "ok":
        return None
    label = re.sub(r"[^a-z0-9]+", "_", str(status).lower()).strip("_")[:30] or "none"
    body = data.get("response")
    err = body.get("error") if isinstance(body, dict) else None
    sub = err.get("code") if isinstance(err, dict) else err if isinstance(err, str) else (body.get("code") if isinstance(body, dict) else None)
    text = err.get("message") if isinstance(err, dict) else (body.get("message") if isinstance(body, dict) else None)
    detail = (f" [{sub}]" if isinstance(sub, str) and re.match(r"^[A-Za-z0-9_.-]{1,60}$", sub) else "") + \
             (f": {text[:120]}" if isinstance(text, str) and text.strip() else "")
    return f"action_{label}", f"{tool}: action status {str(status)[:30]!r}{detail}"


_NOT_SUCCESS = {"failed", "rejected", "refused", "error", "declined", "denied", "unavailable"}      # a status that can never mean a consequential action succeeded


def _wrapper_of(data, tool: str):
    """`data` when it is an UNMISTAKABLE action wrapper for `tool` (the same test as non_ok_action), else None."""
    ok = isinstance(data, dict) and _ACTION_KEYS <= set(data) and data.get("tool") == tool and isinstance(data.get("replayed"), bool)
    return data if ok else None


def action_transient(data, tool: str) -> bool:
    """Is this wrapper the world saying "try again"?  Observed live (seen live on a read):
    {status: "unavailable", replayed, tool, response: {error: "service_unavailable", status: <int>}}. Only that is recognised: the wrapper's
    status "unavailable", or any non-ok status whose response says error "service_unavailable". Every other non-ok status stays a refusal."""
    w = _wrapper_of(data, tool)
    if w is None:
        return False
    status, body = str(w.get("status")).strip().lower(), w.get("response")
    return status == "unavailable" or (status != "ok" and isinstance(body, dict) and body.get("error") == "service_unavailable")


def inner_failure(inner, tool: str, consequential: frozenset = frozenset()):
    """(code, message) when the payload INSIDE an ok wrapper says the action did not succeed, else None. An outer `status: "ok"` is not a
    confirmation by itself. Refused here: `ok` present and not exactly True; a non-empty `error`; for consequential tools a `status` that can never mean
    success. Nothing else is guessed: an inner `status` is otherwise domain data (a status-setting call may answer {ok: true, status: <the new state>})."""
    if not isinstance(inner, dict):
        return None
    ok, err, status = inner.get("ok"), inner.get("error"), inner.get("status")
    if "ok" in inner and ok is not True:
        why = "ok is false" if ok is False else "ok is not a boolean"
    elif err not in (None, "", {}, []):
        why = "it carries an error"
    elif tool in consequential and isinstance(status, str) and status.strip().lower() in _NOT_SUCCESS:
        why = f"status {status.strip()[:30]!r}"
    else:
        return None
    sub = err.get("code") if isinstance(err, dict) else err if isinstance(err, str) else None
    text = err.get("message") if isinstance(err, dict) else inner.get("message")
    detail = (f" [{sub}]" if isinstance(sub, str) and re.match(r"^[A-Za-z0-9_.-]{1,60}$", sub) else "") + \
             (f": {text[:120]}" if isinstance(text, str) and text.strip() else "")
    return "action_inner_not_ok", f"{tool}: the action answered ok but its result says it did not succeed ({why}){detail}"


def _from_mcp(res, tool: str, token: str, tap: Callable | None = None) -> dict:
    """An MCP result -> the dict our client works with. `tap`, if given, first sees the untouched result (structure only)."""
    if tap is not None:
        try:
            tap(tool, describe_mcp_result(res))
        except Exception:
            pass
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


def _code(res) -> str:
    """The error code of an ok:false envelope when it is a short identifier (never the message)."""
    code = ((res or {}).get("error") or {}).get("code") if isinstance(res, dict) and isinstance(res.get("error"), dict) else None
    return code if isinstance(code, str) and re.match(r"^[a-z][a-z0-9_.]{0,63}$", code) else "<none>"


def mcp_transport(url: str, timeout: float = 30.0, tap: Callable[[str, dict], None] | None = None, observed: frozenset = frozenset()) -> Callable[[str, str, dict], dict]:
    """Production transport: one short MCP session per call (volume is tiny; simpler than pooling)."""
    async def _acall(token, tool, args):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        async with streamablehttp_client(url, headers={"Authorization": f"Bearer {token}"}, timeout=timeout) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                if tool == "__list_tools__":
                    listed = await session.list_tools()
                    out = {"tools": {t.name: t.inputSchema for t in listed.tools}}
                    schemas = {t.name: getattr(t, "outputSchema", None) for t in listed.tools if getattr(t, "outputSchema", None)}
                    if schemas:                                    # only when the server provides them; `tools` keeps its shape
                        out["output_schemas"] = schemas
                    return out
                return await session.call_tool(tool, args)

    def call(token, tool, args):
        try:
            res = asyncio.run(asyncio.wait_for(_acall(token, tool, args), timeout))
        except Exception as e:  # network, timeout, protocol: unknown outcome
            msg = _scrub(describe_error(e), token)
            raise (Unavailable if _is_503(msg) else Transient)(msg) from None
        return _from_mcp(res, tool, token, tap if tool in observed else None)
    return call


class WorldPair:
    def __init__(self, mcp_url: str, factory_token: str, app_token: str,
                 transport: Callable[[str, str, dict], dict] | None = None,
                 max_retries: int = 4, sleep: Callable[[float], None] = time.sleep, base_delay: float = 0.5,
                 observer: Callable[[str, dict], None] | None = None, tools: Tools = Tools()):
        self.factory_token, self.app_token, self.tools = factory_token, app_token, tools
        self.observer, self._tl = observer, threading.local()
        self.transport = transport or mcp_transport(mcp_url, tap=self._tap if observer else None, observed=tools.observed)
        self.max_retries, self.sleep, self.base_delay = max_retries, sleep, base_delay
        self.ended, self.on_ended = False, None          # set once the world answers `run_ended`: these tokens are not used again

    # -- structure-only observation of selected reads (never changes what the caller receives) --------------------
    def _tap(self, tool, desc):
        self._tl.raw = desc

    def _observe(self, tool, copy, **stages):
        if not (self.observer and tool in self.tools.observed):
            return
        try:
            rep = {"tool": tool, "copy": copy or "live", "transport": getattr(self._tl, "raw", None), **stages}
            self._tl.raw = None
            self.observer(tool, rep)
        except Exception:
            pass

    def _token(self, tool: str, copy: str | None) -> str:
        if tool in FACTORY_ONLY:
            if copy == "live":
                raise ValueError(f"{tool} is a factory-token tool and cannot target the live copy")
            return self.factory_token
        return self.factory_token if copy == "practice" else self.app_token  # services default to the live copy

    def call(self, tool: str, args: dict | None = None, key: str | None = None, copy: str | None = None) -> dict:
        if self.ended:
            e = Refused("run_ended: the run has ended")
            e.code = "run_ended"
            raise e
        try:
            return self._call(tool, args, key, copy)
        except WorldError as e:
            if e.code == "run_ended":
                self.ended = True
                if self.on_ended:
                    self.on_ended()
            raise

    def _call(self, tool, args, key, copy):
        args = dict(args or {})
        token = self._token(tool, copy)
        mutating = tool in self.tools.mutating or key is not None      # a caller that supplies a key means a mutation, declared or not
        if mutating:
            if not key:
                raise ValueError(f"{tool} changes state and needs an idempotency key")
            args["idempotency_key"] = key
        attempts = 0
        while True:
            try:
                try:
                    res = self.transport(token, tool, args)
                except Refused as e:                        # an MCP isError result: the transport raised before any envelope existed
                    self._observe(tool, copy, error={"class": type(e).__name__, "code": "<mcp_is_error>"})
                    raise
                if tool == "__list_tools__":
                    return res
                try:
                    out = unwrap(res)
                except WorldError as e:
                    self._observe(tool, copy, envelope=structure(res), error={"class": type(e).__name__, "code": _code(res)})
                    raise
                peeled = out if tool in FACTORY_ONLY else peel_action(out, tool)
                # checked before AND after the one layer is peeled: an ok wrapper must not carry a non-ok one as its payload
                if tool not in FACTORY_ONLY and (bad := non_ok_action(out, tool) or non_ok_action(peeled, tool)
                                                 or (inner_failure(peeled, tool, self.tools.consequential) if peeled is not out else None)):
                    code, msg = bad
                    # the world's own "try again" is retryable (same idempotency key); every other non-success is a refusal, never a success
                    cls = Unavailable if action_transient(out, tool) else Refused
                    e = cls(_scrub(msg, self.factory_token, self.app_token))
                    e.code = code
                    if not isinstance(e, Unavailable):
                        self._observe(tool, copy, envelope=structure(res), unwrapped=structure(out), error={"class": "Refused", "code": code})
                        raise e
                    self._observe(tool, copy, envelope=structure(res), unwrapped=structure(out), error={"class": "Unavailable", "code": code})
                    raise e
                self._observe(tool, copy, envelope=structure(res), envelope_text_paths=text_paths(res),
                              unwrapped=structure(out), unwrapped_text_paths=text_paths(out),
                              action_wrapper=peeled is not out, adapter_input=structure(peeled) if peeled is not out else "same as unwrapped",
                              adapter_input_text_paths=text_paths(peeled) if peeled is not out else "same as unwrapped")
                return peeled
            except Transient as e:
                msg = _scrub(str(e), self.factory_token, self.app_token)
                if mutating and not isinstance(e, Unavailable):
                    raise Uncertain(msg) from None       # timeout / dropped connection: may have executed
                # an explicit 503 means the call was not executed: retry with the SAME idempotency key (args are reused)
                if attempts >= self.max_retries:
                    raise (Unavailable if isinstance(e, Unavailable) else Transient)(msg) from None
                attempts += 1
                self.sleep(backoff(attempts - 1, self.base_delay, 4.0))

    def list_tools(self, copy: str = "practice") -> dict:
        return self.transport(self._token("tools/list", copy), "__list_tools__", {})
