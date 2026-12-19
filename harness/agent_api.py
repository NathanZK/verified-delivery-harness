"""A coding agent that is one bounded API call: the model reads the files in its directory and answers with the files to write.

`model` is "<provider>:<model id>", provider gemini (GEMINI_API_KEY), groq (GROQ_API_KEY) or openrouter (OPENROUTER_API_KEY; the named
model only, provider fallbacks off). One run = one request. Hard limits, all from the
environment: API_AGENT_MAX_CALLS calls per process (default 12), API_AGENT_MAX_OUTPUT_TOKENS per call (default 16000), API_AGENT_TIMEOUT_S per call
(default 180), API_AGENT_THINKING_BUDGET for Gemini and OpenRouter (default 4096, at most half the output). Only a transient failure (overloaded, unavailable, timed out) is tried again: at most API_AGENT_RETRIES more calls (default 1, max 2),
each after a jittered exponential wait from API_AGENT_RETRY_WAIT_S (default 30), ended early by the run's stop (kill switch or budget)
and each counted against the cap. Any other failure is an AgentError at once.
The model has no tools: it sees only the text files of its own directory and can write only inside it, so it cannot reach another stage's
files (the examiner's scratch directory holds only its task). The model id and usage come from the provider's response for that call,
which is the provider's execution record (`identity_source: execution_record`).
"""
from __future__ import annotations

import json
import math
import os
import random
import threading
import time

import httpx

from harness.agentbase import AgentError
from harness.backoff import backoff
from harness.model import GEMINI_URL, GROQ_URL, TRANSIENT, ModelError, _status_error

DONE = "AGENT_DONE"
SYSTEM = ("You are a coding agent with no tools. You are given the text files of your working directory and a task. Answer with one JSON "
          'object only: {"files": [{"path": "<relative path>", "content": "<complete new file content>"}, ...]}. List only files you create or change; paths are '
          "relative to the working directory. Do not include any other text.")
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
PROVIDERS = {"gemini": (GEMINI_URL, "GEMINI_API_KEY"), "groq": (GROQ_URL, "GROQ_API_KEY"), "openrouter": (OPENROUTER_URL, "OPENROUTER_API_KEY")}
SCHEMA = {"type": "OBJECT", "required": ["files"], "properties": {"files": {"type": "ARRAY", "items": {
    "type": "OBJECT", "required": ["path", "content"], "properties": {"path": {"type": "STRING"}, "content": {"type": "STRING"}}}}}}
MAX_IN_BYTES, MAX_FILES, MAX_FILE_BYTES = 300_000, 40, 200_000
_calls, _lock = {"n": 0}, threading.Lock()


def _limit(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


def _read_dir(workdir: str) -> dict:
    files, total = {}, 0
    for dp, dns, fns in os.walk(workdir):
        dns[:] = sorted(d for d in dns if d != ".git" and not os.path.islink(os.path.join(dp, d)))
        for fn in sorted(fns):
            p = os.path.join(dp, fn)
            if fn == DONE or os.path.islink(p):
                continue
            try:
                text = open(p, encoding="utf-8").read()
            except (UnicodeDecodeError, OSError):
                continue
            total += len(text)
            if total > MAX_IN_BYTES:
                raise AgentError(f"api_agent: the directory holds more than {MAX_IN_BYTES} bytes of text", code="workspace_too_large")
            files[os.path.relpath(p, workdir)] = text
    return files


def _safe_target(workdir: str, rel: str) -> str:
    root = os.path.realpath(workdir)
    if not isinstance(rel, str) or not rel or os.path.isabs(rel) or ".git" in rel.replace("\\", "/").split("/"):
        raise AgentError(f"api_agent: refused path {rel!r}", code="bad_answer")
    target = os.path.realpath(os.path.join(root, rel))
    if not target.startswith(root + os.sep):
        raise AgentError(f"api_agent: refused path outside the directory {rel!r}", code="bad_answer")
    return target


def write_files(workdir: str, files) -> list:
    """Validate every path and size first, then write: a bad answer writes nothing."""
    if isinstance(files, list):                         # the asked-for shape: [{"path", "content"}]
        try:
            files = {f["path"]: f["content"] for f in files}
        except (TypeError, KeyError):
            raise AgentError("api_agent: an entry in `files` lacks path or content", code="bad_answer") from None
    if not isinstance(files, dict) or not files or len(files) > MAX_FILES:
        raise AgentError(f"api_agent: the answer has no usable `files` list (got {type(files).__name__})", code="bad_answer")
    plan = []
    for rel, content in files.items():
        if not isinstance(content, str) or len(content) > MAX_FILE_BYTES:
            raise AgentError(f"api_agent: bad content for {rel!r}", code="bad_answer")
        plan.append((_safe_target(workdir, rel), content))
    for target, content in plan:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(content)
    return sorted(files)


def _tokens(usage: dict) -> dict | None:
    """Input and output token counts from either provider shape; None when the provider reported neither."""
    i = usage.get("prompt_tokens", usage.get("promptTokenCount"))
    o = usage.get("completion_tokens")
    if o is None and "candidatesTokenCount" in usage:
        o = usage["candidatesTokenCount"] + usage.get("thoughtsTokenCount", 0)      # thinking tokens are billed as output
    return None if i is None and o is None else {"input": i, "output": o}


class ApiAgent:
    name = "api"
    spend = None          # set by the pipeline for paid escalation: reserve(usd) before EVERY request, settle(reserved, reported) after
    max_price = None      # {"in", "out"} USD per million tokens; sent to OpenRouter as provider.max_price, so no dearer endpoint is used

    @staticmethod
    def paid(model: str) -> bool:
        """Can a call to `model` cost money? Only an OpenRouter `:free` model is known not to; anything else counts as paid."""
        provider, _, mid = (model or "").partition(":")
        return not (provider == "openrouter" and mid.endswith(":free"))

    def cost_bound(self, prompt_full: str, max_out: int):
        """The most one request can cost in USD, or None when that cannot be bounded. Only OpenRouter with max_price: reasoning counts toward
        max_tokens there, and the provider refuses endpoints dearer than max_price. Input tokens are bounded by bytes (a token is at least one)."""
        if self.provider != "openrouter" or not isinstance(self.max_price, dict):
            return None
        p_in, p_out = self.max_price.get("in"), self.max_price.get("out")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in (p_in, p_out)):
            return None
        bound = (len((SYSTEM + prompt_full).encode()) * p_in + max_out * p_out) / 1e6
        return bound if math.isfinite(bound) and bound >= 0 else None

    def __init__(self, model: str, post=None, env=None):
        provider, _, mid = (model or "").partition(":")
        if provider not in PROVIDERS or not mid:
            raise AgentError(f"api_agent: model must be <provider>:<id> with provider one of {sorted(PROVIDERS)}, got {model!r}")
        self.model, self.provider, self.mid = model, provider, mid
        self._post, self.env = post or httpx.post, os.environ if env is None else env
        self._sleep, self._rand, self._clock = time.sleep, random.random, time.time       # injectable for deterministic tests

    def _request(self, prompt: str, max_out: int):
        if self.provider == "gemini":
            key = (self.env.get("GEMINI_API_KEY") or "").strip()
            body = {"systemInstruction": {"parts": [{"text": SYSTEM}]}, "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "responseSchema": SCHEMA, "temperature": 0.2, "maxOutputTokens": max_out,
                                         # thinking counts toward maxOutputTokens: cap it so the answer always has room
                                         "thinkingConfig": {"thinkingBudget": min(_limit("API_AGENT_THINKING_BUDGET", 4096), max_out // 2)}}}
            return key, GEMINI_URL.format(model=self.mid), body, {"x-goog-api-key": key}
        url, key_env = PROVIDERS[self.provider]                # OpenAI-compatible chat completions (Groq, OpenRouter)
        key = (self.env.get(key_env) or "").strip()
        body = {"model": self.mid, "temperature": 0.2, "max_tokens": max_out,
                "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]}
        body["response_format"] = {"type": "json_object"}
        if self.provider == "openrouter":                      # the named model only, never a silent substitute, and only if it honours JSON mode
            body["provider"] = {"allow_fallbacks": False, "require_parameters": True}
            body["reasoning"] = {"max_tokens": min(_limit("API_AGENT_THINKING_BUDGET", 4096), max_out // 2)}   # reasoning counts toward max_tokens
            if self.max_price:                                 # paid escalation only: a provider-enforced price cap, and the provider's own cost in the answer
                body["provider"]["max_price"] = {"prompt": self.max_price["in"], "completion": self.max_price["out"]}
                body["usage"] = {"include": True}
        return key, url, body, {"Authorization": f"Bearer {key}"}

    def _parse(self, data: dict):
        if self.provider == "gemini":
            cand = data["candidates"][0]
            if cand.get("finishReason") not in (None, "STOP"):
                raise AgentError(f"api_agent: finishReason {cand.get('finishReason')}", code="bad_answer")
            text = "".join(p["text"] for p in cand["content"]["parts"] if not p.get("thought"))
            return text, data.get("modelVersion"), data.get("usageMetadata") or {}
        ch = data["choices"][0]
        if ch.get("finish_reason") not in (None, "stop"):
            raise AgentError(f"api_agent: finish_reason {ch.get('finish_reason')}", code="bad_answer")
        return ch["message"]["content"], data.get("model"), data.get("usage") or {}

    def _cost(self, reported: list, r) -> float | None:
        """The paid ledger's charge for an escalation; otherwise the provider's own figure when it gives one. Never estimated."""
        if reported:
            return round(sum(reported), 6)
        try:
            c = (r.json().get("usage") or {}).get("cost")
        except Exception:
            return None
        return round(c, 6) if isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) and c >= 0 else None

    def run(self, prompt: str, workdir: str, title: str = "harness", stop=None) -> dict:
        t0 = time.time()
        if stop and stop():
            return {"harness": self.name, "requested_agent": self.name, "requested_model": self.model, "models_used": [], "identity_source": "none",
                    "conversation_id": None, "finished": False, "stopped": stop(), "seconds": 0.0, "model_calls": 0, "usage_raw": [], "cost_usd": None}
        files = _read_dir(workdir)
        prompt_full = f"TASK:\n{prompt}\n\nFILES IN YOUR WORKING DIRECTORY (JSON, path -> content):\n{json.dumps(files)}"
        max_out = _limit("API_AGENT_MAX_OUTPUT_TOKENS", 16000)
        bound = self.cost_bound(prompt_full, max_out) if self.spend else None
        if self.spend and bound is None:
            raise AgentError("api_agent: the cost of this request cannot be bounded; paid use refused", code="budget_usd")
        key, url, body, headers = self._request(prompt_full, max_out)
        reported = []
        if not key:
            raise AgentError(f"api_agent: no {PROVIDERS[self.provider][1]} in the environment", code="provider_auth")
        with _lock:
            if _calls["n"] >= _limit("API_AGENT_MAX_CALLS", 12):
                raise AgentError("api_agent: API_AGENT_MAX_CALLS reached; no further calls this process", code="budget_calls")
            _calls["n"] += 1
        try:
            retries = min(2, max(0, int(self.env.get("API_AGENT_RETRIES", 1))))
        except ValueError:
            retries = 1
        calls = 0
        for attempt in range(retries + 1):
            if attempt:                                   # a TRANSIENT failure only: jittered exponential wait, cut short by a stop, counted against the cap
                end = self._clock() + backoff(attempt - 1, _limit("API_AGENT_RETRY_WAIT_S", 30), 120, self._rand)
                while self._clock() < end:
                    if stop and (why := stop()):
                        raise AgentError(f"api_agent: {err}; not retried: {why}", code=f"provider_{err.kind}") from None
                    self._sleep(min(1.0, max(0.0, end - self._clock())))
                with _lock:
                    if _calls["n"] >= _limit("API_AGENT_MAX_CALLS", 12):
                        raise AgentError(f"api_agent: {err}; API_AGENT_MAX_CALLS reached, not retried", code="budget_calls") from None
                    _calls["n"] += 1
            calls += 1
            res_id = None
            if self.spend:
                res_id = self.spend.reserve(bound)         # raises AgentError BEFORE the request when unaffordable, blocked, or lock fails
            r, cost = None, None
            try:
                r = self._post(url, json=body, headers=headers, timeout=_limit("API_AGENT_TIMEOUT_S", 180))
                err = _status_error(r, key)
            except httpx.TimeoutException:
                err = ModelError("timeout")
            except httpx.HTTPError as e:
                err = ModelError("unavailable", type(e).__name__)
            finally:
                if self.spend:                             # the provider's own figure when it gives one; otherwise the whole reservation stays spent
                    try:
                        cost = (r.json().get("usage") or {}).get("cost") if r is not None and r.status_code == 200 else None
                    except Exception:
                        cost = None
                    if isinstance(res_id, str):
                        reported.append(self.spend.settle(bound, cost, reservation_id=res_id))
                    else:
                        valid_cost = cost if isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0 else None
                        reported.append(self.spend.settle(bound, valid_cost))
            if err is None or err.kind not in TRANSIENT:
                break
        if err is not None:
            raise AgentError(f"api_agent: {err} (after {calls} call(s))", code=f"provider_{err.kind}") from None
        usage, actual, written = {}, None, None
        try:
            try:
                text, actual, usage = self._parse(r.json())
                text = text.strip()                            # a null reply is an unusable answer too
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                raise AgentError("api_agent: the provider's response had no answer text", code="bad_answer") from None
            if text.startswith("```"):                         # some models fence their JSON despite the instruction
                text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
            try:
                answer = json.loads(text)
            except ValueError:
                raise AgentError(f"api_agent: the answer is not JSON ({len(text)} chars)", code="bad_answer") from None   # no excerpt: an examiner's answer is the hidden checks
            written = write_files(workdir, answer.get("files") if isinstance(answer, dict) else None)
        except AgentError as e:                            # a refused answer was still paid for: the ledger gets what the provider reported
            if not usage:                                  # refused before the answer was read: the usage is still in the response
                try:
                    d = r.json()
                    usage = d.get("usage") or d.get("usageMetadata") or {}
                except Exception:
                    usage = {}
            e.record = {"model": [actual] if actual else [], "model_calls": calls, "usage_raw": [usage], "tokens": _tokens(usage),
                        "cost_usd": self._cost(reported, r)}
            raise
        return {"harness": self.name, "requested_agent": self.name, "requested_model": self.model,
                "models_used": [actual] if actual else [], "identity_source": "execution_record" if actual else "none",
                "conversation_id": None, "finished": True, "seconds": round(time.time() - t0, 2), "model_calls": calls,
                "usage_raw": [usage], "tokens": _tokens(usage), "cost_usd": self._cost(reported, r), "files_written": written}
