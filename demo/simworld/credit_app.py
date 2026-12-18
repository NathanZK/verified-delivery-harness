"""The credit-desk app the SCRIPTED builder writes as `app.py` (deterministic test double, no model): the correct implementation of R1-R4.

Standard library only; runs as the deployed app (harness/apphost.py), where `world.call` is its only way to the live world.
`LIMIT_CENTS` is the single configuration value a change order changes (the scripted builder rewrites that one line).
"""
import threading
import time

LIMIT_CENTS = 5000
UNSURE = ("Transient", "Unavailable", "Uncertain")      # the outcome of the call is not known: the same key is safe to send again


def idempotency_key(request_id):
    return f"credit:{request_id}"


def decide(amount_cents, limit_cents, account):
    if not isinstance(amount_cents, int) or isinstance(amount_cents, bool) or amount_cents < 1 or not account or not account.get("exists") or account.get("frozen"):
        return {"action": "reject", "rule": "R3"}
    return {"action": "reject", "rule": "R2"} if amount_cents > limit_cents else {"action": "credit", "rule": "R1"}


def _cls(e):
    return (getattr(e, "info", None) or {}).get("class", "")


def _credit(world, account, amount, key):
    return world.call("accounts_credit", {"account": account, "amount_cents": amount, "idempotency_key": key})


def _resend(world, account, amount, key):
    """Background: an unanswered credit is sent again with the SAME key until it is answered (a replay moves nothing twice)."""
    for delay in (1, 2, 4, 8):
        time.sleep(delay)
        try:
            _credit(world, account, amount, key)
            return
        except Exception as e:
            if _cls(e) not in UNSURE:
                return


def handle(message, world):
    if message.get("op") == "event":
        return {"handled": False}
    if message.get("kind") != "credit.requested":
        return {"status": "handled", "summary": f"No action for kind {message.get('kind')}."}
    payload, rid = message.get("payload") or {}, message["request_id"]
    account, amount = payload.get("account"), payload.get("amount_cents")
    known = world.call("accounts_get", {"account": account}) if isinstance(account, str) and account else None
    d = decide(amount, LIMIT_CENTS, known)
    if d["action"] == "reject":
        why = f"amount {amount} is above the credit limit of {LIMIT_CENTS} cents" if d["rule"] == "R2" else "unknown or frozen account, or a malformed request"
        return {"status": "rejected", "summary": f"{d['rule']}: not credited; {why}"}
    key = idempotency_key(rid)
    try:
        _credit(world, account, amount, key)
    except Exception as e:
        if _cls(e) in UNSURE:
            threading.Thread(target=_resend, args=(world, account, amount, key), daemon=True).start()
            return {"status": "deferred", "summary": f"R4: credit to {account} not confirmed yet; it is retried with the same key {key}"}
        return {"status": "rejected", "summary": f"R3: the credit service refused the credit to {account}"}
    return {"status": "handled", "summary": f"R1: credited {amount} cents to {account} (limit {LIMIT_CENTS} cents)"}
