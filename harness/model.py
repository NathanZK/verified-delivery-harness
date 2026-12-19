"""Provider-neutral text-model interface for discovery, plus the first provider (Gemini Flash over REST).

A provider returns JSON text for one (system, prompt) pair and raises ModelError(kind) on failure. kind is one of
quota | timeout | unavailable | auth | invalid; only timeout and unavailable are worth retrying. Credentials come from the environment only
and travel in a header, never in a URL, a log line or an error message.
"""
from __future__ import annotations

import os
from typing import Protocol

import httpx

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"      # passed a real smoke test; override with DISCOVERY_MODEL (retired ids answer 404)
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
TRANSIENT = ("timeout", "unavailable", "quota")        # kinds that justify trying the fallback; auth and invalid are configuration, never transient


class ModelError(Exception):
    def __init__(self, kind: str, msg: str = ""):
        super().__init__(f"{kind}: {msg}" if msg else kind)
        self.kind = kind


def _detail(r, key: str) -> str:
    """Google's own words for a failure (status and message), bounded, with the key removed: what the provider said, not our guess."""
    try:
        e = r.json()["error"]
        msg = f"{e.get('status') or e.get('type') or ''} {e.get('message') or ''}".strip()
    except Exception:
        msg = ""
    msg = (msg or str(r.text)[:300]).replace("\n", " ")
    return f"HTTP {r.status_code} {msg}"[:400].replace(key, "[redacted]") if key else f"HTTP {r.status_code} {msg}"[:400]


class Model(Protocol):
    def generate(self, system: str, prompt: str) -> str: ...


def _status_error(r, key: str):
    """The ModelError for a non-200 answer, same mapping for every provider; None for 200."""
    if r.status_code == 200:
        return None
    if r.status_code == 429 or (r.status_code != 200 and "RESOURCE_EXHAUSTED" in r.text[:2000]):
        return ModelError("quota", _detail(r, key))
    if r.status_code in (401, 403) or (r.status_code == 400 and "API_KEY_INVALID" in r.text[:2000]):
        return ModelError("auth", _detail(r, key))
    if r.status_code in (408, 504):
        return ModelError("timeout", _detail(r, key))
    if r.status_code >= 500:
        return ModelError("unavailable", _detail(r, key))
    return ModelError("invalid", _detail(r, key))        # 400, 404, ...: a rejected request, with the provider's reason


class GeminiModel:
    def __init__(self, api_key: str, model: str = DEFAULT_GEMINI_MODEL, timeout: float = 30.0, post=None):
        self.key, self.model, self.timeout = api_key, model, timeout
        self._post = post or httpx.post                  # injectable so tests never touch the network

    def generate(self, system: str, prompt: str) -> str:
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}
        try:
            r = self._post(GEMINI_URL.format(model=self.model), json=body, headers={"x-goog-api-key": self.key}, timeout=self.timeout)
        except httpx.TimeoutException:
            raise ModelError("timeout") from None
        except httpx.HTTPError as e:
            raise ModelError("unavailable", type(e).__name__) from None
        if (err := _status_error(r, self.key)) is not None:
            raise err
        try:
            cand = r.json()["candidates"][0]
            if cand.get("finishReason") not in (None, "STOP"):
                raise ModelError("invalid", f"finishReason {cand.get('finishReason')}")      # MAX_TOKENS, SAFETY: the text cannot be trusted
            text = "".join(p["text"] for p in cand["content"]["parts"] if not p.get("thought"))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ModelError("invalid", "no text in response (blocked or empty)") from None
        u = r.json().get("usageMetadata") or {}
        self.last = {"provider": "gemini", "model": self.model,
                     **({"tokens": {"input": u.get("promptTokenCount"), "output": (u.get("candidatesTokenCount") or 0) + (u.get("thoughtsTokenCount") or 0)}} if u else {})}
        return text


class GroqModel:
    """Groq's OpenAI-compatible Chat Completions. Same ModelError kinds as Gemini; the key travels in a header only."""

    def __init__(self, api_key: str, model: str = DEFAULT_GROQ_MODEL, timeout: float = 30.0, post=None):
        self.key, self.model, self.timeout = api_key, model, timeout
        self._post = post or httpx.post

    def generate(self, system: str, prompt: str) -> str:
        body = {"model": self.model, "temperature": 0.2,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        try:
            r = self._post(GROQ_URL, json=body, headers={"Authorization": f"Bearer {self.key}"}, timeout=self.timeout)
        except httpx.TimeoutException:
            raise ModelError("timeout") from None
        except httpx.HTTPError as e:
            raise ModelError("unavailable", type(e).__name__) from None
        if (err := _status_error(r, self.key)) is not None:
            raise err
        try:
            choice = r.json()["choices"][0]
            if choice.get("finish_reason") not in (None, "stop"):
                raise ModelError("invalid", f"finish_reason {choice.get('finish_reason')}")      # "length": the JSON may be cut off
            text = choice["message"]["content"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ModelError("invalid", "no text in response (empty or malformed)") from None
        u = r.json().get("usage") or {}
        self.last = {"provider": "groq", "model": self.model,
                     **({"tokens": {"input": u.get("prompt_tokens"), "output": u.get("completion_tokens")}} if u else {})}
        return text


class FallbackModel:
    """The primary model; when it fails TRANSIENTLY (timeout, unavailable, quota) the same prompt goes once to the fallback. Configuration errors
    (auth, invalid) are never sent on: they are surfaced. `last` says which provider answered and, for a fallback, why."""

    def __init__(self, primary, fallback):
        self.primary, self.fallback, self.last = primary, fallback, None

    def generate(self, system: str, prompt: str) -> str:
        try:
            text = self.primary.generate(system, prompt)
            self.last = self.primary.last
            return text
        except ModelError as e:
            if e.kind not in TRANSIENT:
                raise
            first = e
        pn, fn = (type(m).__name__.replace("Model", "").lower() for m in (self.primary, self.fallback))
        why = f"{pn}: {first}"[:200]
        try:
            text = self.fallback.generate(system, prompt)
        except ModelError as e2:
            raise ModelError(e2.kind, f"{why}; then {fn}: {e2}"[:400]) from None       # the fallback's kind decides: transient is retried, auth/invalid is surfaced
        self.last = {**self.fallback.last, "fallback_from": pn, "fallback_reason": why}
        return text


def model_from_env(env=None) -> Model | None:
    """The direct provider, or None when no key is set (discovery then reports `skipped`). Core calls this only when DISCOVERY_MODEL_SOURCE=api: a key alone does not select it."""
    e = os.environ if env is None else env
    key = (e.get("GEMINI_API_KEY") or "").strip()
    if not key:
        return None
    primary = GeminiModel(key, (e.get("DISCOVERY_MODEL") or DEFAULT_GEMINI_MODEL).strip())
    groq = (e.get("GROQ_API_KEY") or "").strip()
    return FallbackModel(primary, GroqModel(groq, (e.get("GROQ_MODEL") or DEFAULT_GROQ_MODEL).strip())) if groq else primary
