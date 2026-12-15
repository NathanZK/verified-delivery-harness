import base64

from harness.webhooks import TOLERANCE_S, sign, verify

SECRET = "whsec_" + base64.b64encode(b"k" * 24).decode()
OTHER = "whsec_" + base64.b64encode(b"z" * 24).decode()
BODY = b'{"jsonrpc":"2.0","id":1,"method":"tools/call"}'
NOW = 1_800_000_000


def headers(secret=SECRET, msg_id="msg_1", ts=NOW, body=BODY, sig=None):
    return {
        "webhook-id": msg_id,
        "webhook-timestamp": str(ts),
        "webhook-signature": sig if sig is not None else sign(secret, msg_id, ts, body),
    }


def test_valid_signature_accepted():
    r = verify(SECRET, headers(), BODY, now=NOW)
    assert r.ok and r.msg_id == "msg_1" and r.key_mode == "base64"


def test_header_names_are_case_insensitive():
    h = {k.title(): v for k, v in headers().items()}
    assert verify(SECRET, h, BODY, now=NOW).ok


def test_any_of_several_signatures_may_match():
    good = sign(SECRET, "msg_1", NOW, BODY)
    sig = "v1,AAAA " + good
    assert verify(SECRET, headers(sig=sig), BODY, now=NOW).ok


def test_tampered_body_rejected():
    r = verify(SECRET, headers(), BODY + b" ", now=NOW)
    assert not r.ok and r.reason == "bad_signature"


def test_wrong_secret_rejected():
    r = verify(OTHER, headers(), BODY, now=NOW)
    assert not r.ok and r.reason == "bad_signature"


def test_missing_headers_rejected():
    h = headers()
    del h["webhook-signature"]
    r = verify(SECRET, h, BODY, now=NOW)
    assert not r.ok and r.reason == "missing_headers"


def test_timestamp_window_is_five_minutes_both_directions():
    assert TOLERANCE_S == 300
    assert verify(SECRET, headers(ts=NOW - 300), BODY, now=NOW).ok
    assert verify(SECRET, headers(ts=NOW + 300), BODY, now=NOW).ok
    old = verify(SECRET, headers(ts=NOW - 301), BODY, now=NOW)
    new = verify(SECRET, headers(ts=NOW + 301), BODY, now=NOW)
    assert not old.ok and old.reason == "stale_timestamp"
    assert not new.ok and new.reason == "stale_timestamp"


def test_non_numeric_timestamp_rejected():
    h = headers()
    h["webhook-timestamp"] = "yesterday"
    assert verify(SECRET, h, BODY, now=NOW).reason == "bad_timestamp"


def test_raw_key_fallback_is_recorded():
    # A sender that signs with the raw secret string, not the base64-decoded key.
    import hashlib, hmac
    content = f"msg_1.{NOW}.".encode() + BODY
    sig = "v1," + base64.b64encode(hmac.new(SECRET.encode(), content, hashlib.sha256).digest()).decode()
    r = verify(SECRET, headers(sig=sig), BODY, now=NOW)
    assert r.ok and r.key_mode == "raw"


def test_secret_never_in_result_repr():
    r = verify(SECRET, headers(), BODY, now=NOW)
    assert SECRET not in repr(r)
