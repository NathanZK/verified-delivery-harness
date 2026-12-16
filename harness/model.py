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


class ModelError(Exception):
    def __init__(self, kind: str, msg: str = ""):
        super().__init__(f"{kind}: {msg}" if msg else kind)
        self.kind = kind


def _detail(r, key: str) -> str:
    """Google's own words for a failure (status and message), bounded, with the key removed: what the provider said, not our guess."""
    try:
        e = r.json()["error"]
        msg = f"{e.get('status') or ''} {e.get('message') or ''}".strip()
    except Exception:
        msg = ""
    msg = (msg or str(r.text)[:300]).replace("\n", " ")
    return f"HTTP {r.status_code} {msg}"[:400].replace(key, "[redacted]") if key else f"HTTP {r.status_code} {msg}"[:400]


class Model(Protocol):
    def generate(self, system: str, prompt: str) -> str: ...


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
        if r.status_code == 429 or (r.status_code != 200 and "RESOURCE_EXHAUSTED" in r.text[:2000]):
            raise ModelError("quota", _detail(r, self.key))
        if r.status_code in (401, 403) or (r.status_code == 400 and "API_KEY_INVALID" in r.text[:2000]):
            raise ModelError("auth", _detail(r, self.key))
        if r.status_code in (408, 504):
            raise ModelError("timeout", _detail(r, self.key))
        if r.status_code >= 500:
            raise ModelError("unavailable", _detail(r, self.key))
        if r.status_code >= 400:                                # 400, 404, ...: a rejected request, with the provider's reason
            raise ModelError("invalid", _detail(r, self.key))
        try:
            cand = r.json()["candidates"][0]
            if cand.get("finishReason") not in (None, "STOP"):
                raise ModelError("invalid", f"finishReason {cand.get('finishReason')}")      # MAX_TOKENS, SAFETY: the text cannot be trusted
            return "".join(p["text"] for p in cand["content"]["parts"] if not p.get("thought"))
        except (ValueError, KeyError, IndexError, TypeError):
            raise ModelError("invalid", "no text in response (blocked or empty)") from None


def model_from_env(env=None) -> Model | None:
    """The configured provider, or None when no key is set (discovery then reports `skipped`)."""
    e = os.environ if env is None else env
    key = (e.get("GEMINI_API_KEY") or "").strip()
    return GeminiModel(key, (e.get("DISCOVERY_MODEL") or DEFAULT_GEMINI_MODEL).strip()) if key else None
