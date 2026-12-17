"""Standard Webhooks signing and verification. Reusable: knows nothing about any client."""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import time
from dataclasses import dataclass

TOLERANCE_S = 300  # reject timestamps more than 5 minutes from now, either direction


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    reason: str = ""
    msg_id: str = ""
    key_mode: str = ""  # the secret itself is never stored on the result


def _keys(secret: str) -> list[tuple[str, bytes]]:
    """Candidate HMAC keys. Standard Webhooks base64-decodes the part after 'whsec_'.
    The raw string is a second candidate so a wrong guess shows up in diagnostics
    (key_mode) instead of silently failing every call."""
    out: list[tuple[str, bytes]] = []
    body = secret[len("whsec_"):] if secret.startswith("whsec_") else secret
    try:
        out.append(("base64", base64.b64decode(body, validate=True)))
    except (binascii.Error, ValueError):
        pass
    out.append(("raw", secret.encode()))
    return out


def _mac(key: bytes, msg_id: str, ts: str | int, body: bytes) -> str:
    content = f"{msg_id}.{ts}.".encode() + body
    return base64.b64encode(hmac.new(key, content, hashlib.sha256).digest()).decode()


def sign(secret: str, msg_id: str, ts: int, body: bytes) -> str:
    """Return a 'v1,<base64>' signature header value (used by tests and by anything we send)."""
    return "v1," + _mac(_keys(secret)[0][1], msg_id, ts, body)


def verify(secret: str, headers: dict, body: bytes, now: float | None = None, mode: str | None = None) -> VerifyResult:
    """mode: once a first signature has verified, pass its key_mode so only that derivation is accepted (AUTH-5)."""
    h = {k.lower(): v for k, v in headers.items()}
    msg_id, ts, sigs = h.get("webhook-id"), h.get("webhook-timestamp"), h.get("webhook-signature")
    if not (msg_id and ts and sigs):
        return VerifyResult(False, "missing_headers")
    try:
        ts_i = int(ts)
    except ValueError:
        return VerifyResult(False, "bad_timestamp")
    now = time.time() if now is None else now
    if abs(now - ts_i) > TOLERANCE_S:
        return VerifyResult(False, "stale_timestamp", msg_id)
    offered = []
    for part in sigs.split():
        version, _, value = part.partition(",")
        if version == "v1" and value:
            offered.append(value)
    for kmode, key in _keys(secret):
        if mode and kmode != mode:
            continue
        expected = _mac(key, msg_id, ts, body)
        if any(hmac.compare_digest(expected, o) for o in offered):
            return VerifyResult(True, "", msg_id, kmode)
    return VerifyResult(False, "bad_signature", msg_id)
