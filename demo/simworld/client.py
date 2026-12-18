"""The simulated Sim Hours client: drives the harness through the stand-in world's relay, one step at a time or as one bounded script.

  python -m demo.simworld.client --state-dir DIR describe | submit-order | status [order] | deliver REQ ACCOUNT AMOUNT [--repeat] | change | state | script

It speaks only the CLIENT tools on the relay (client_call, client_state), authorised by the client key from DIR/secrets.json, so every call
reaches the harness through the real relay path (inbox -> ack -> handle -> reply). Progress between steps lives in DIR/client.json.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import sys
import time
from datetime import datetime, timedelta, timezone

CHANGE_TEXT = "From now on the credit limit is 2000 cents (R2). Everything else stays the same."
BRIEF_TEXT = "Build a credit desk: credit.requested deliveries credit an account once, within the credit limit. Ask the people for the rules."
T0 = "2026-12-14T09:00:00Z"


def bare(key):
    """The key as the product chose it. With the pipeline on, the harness scopes the app's world keys by run (`<len>.<run>.credit:<id>`); the same credit."""
    return re.sub(r"^\d+\.run-[0-9a-f]+\.", "", key)


def attempts(live, key):
    return sum(v for k, v in live["credit_attempts"].items() if bare(k) == key) or None


class ScriptFailure(Exception):
    pass


class Client:
    def __init__(self, state_dir: str):
        self.dir = state_dir
        self.sec = json.load(open(os.path.join(state_dir, "secrets.json")))
        if self.sec.get("ca_file") and not os.environ.get("SSL_CERT_FILE"):
            os.environ["SSL_CERT_FILE"] = self.sec["ca_file"]            # httpx (under the mcp client) trusts the local CA through this variable
        p = os.path.join(state_dir, "client.json")
        self.st = json.load(open(p)) if os.path.exists(p) else {"vnow": T0}

    def save(self):
        json.dump(self.st, open(os.path.join(self.dir, "client.json"), "w"), indent=1)

    def vnow(self, advance=True) -> str:
        """The scenario clock: one virtual minute per step, so a change order's effective time falls between two deliveries."""
        if advance:
            t = datetime.fromisoformat(self.st["vnow"].replace("Z", "+00:00")) + timedelta(minutes=1)
            self.st["vnow"] = t.strftime("%Y-%m-%dT%H:%M:%SZ")
            self.save()
        return self.st["vnow"]

    def rpc(self, tool: str, args: dict, timeout: float = 60) -> dict:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        async def go():
            async with streamablehttp_client(self.sec["relay_url"], headers={"Authorization": f"Bearer {self.sec['client_key']}"}, timeout=timeout) as (r, w, _):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    return await s.call_tool(tool, args, read_timeout_seconds=timedelta(seconds=timeout + 5))
        res = asyncio.run(go())
        if res.isError:
            raise ScriptFailure(f"{tool}: {''.join(getattr(c, 'text', '') for c in res.content)[:300]}")
        return res.structuredContent

    def call(self, tool: str, arguments: dict, timeout_s: int = 30) -> dict:
        """One contract call through the relay -> the endpoint's output. A missing reply or an error reply is a ScriptFailure."""
        out = self.rpc("client_call", {"tool": tool, "arguments": arguments, "timeout_s": timeout_s}, timeout_s + 5)
        if out.get("timeout"):
            raise ScriptFailure(f"{tool}: no reply from the endpoint within {timeout_s}s (is the harness running?)")
        if "error" in out:
            raise ScriptFailure(f"{tool}: endpoint answered an error {json.dumps(out['error'])[:300]}")
        return out["output"]

    # -- steps ------------------------------------------------------------------------------------
    def submit(self, kind="new_product", text=BRIEF_TEXT) -> dict:
        s = self.st
        if kind == "new_product":
            s.update(run_id="run-" + secrets.token_hex(4), order_id="order-" + secrets.token_hex(3))
            oid = s["order_id"]
        else:
            oid = s["change_order_id"] = "change-" + secrets.token_hex(3)
        args = {"order_id": oid, "run_id": s["run_id"], "kind": kind, "client_name": "Simworld credit desk (synthetic)", "request_text": text,
                "virtual_now": self.vnow()}
        if kind == "new_product":
            args["world"] = {"mcp_url": self.sec["world_url"], "factory_token": self.sec["factory_token"], "app_token": self.sec["app_token"],
                             "webhook_secret": self.sec["webhook_secret"], "inbound_url": self.sec["url"] + "/inbound",
                             "inbound_secret": self.sec["inbound_secret"],
                             "expires_at": (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        else:
            args["product_id"] = s["product_id"]
        self.last_args = args                                  # kept in memory only (it carries the world tokens)
        out = self.call("submit_order", args, 15)
        if kind == "new_product":
            s["product_id"] = out.get("product_id") or oid
        self.save()
        return {"order_id": oid, **out}

    def status(self, order_id: str) -> dict:
        return self.call("order_status", {"order_id": order_id}, 15)

    def wait_live(self, order_id: str, every: float, total: float) -> dict:
        end, last = time.monotonic() + total, None
        while True:
            last = self.status(order_id)
            if last.get("state") in ("live", "failed"):
                if last["state"] == "failed":
                    raise ScriptFailure(f"order {order_id} failed: {last.get('stage')} {last.get('note')}")
                return last
            if time.monotonic() >= end:
                raise ScriptFailure(f"order {order_id} not live within {total}s; last status {json.dumps(last)}")
            time.sleep(every)

    def deliver(self, request_id: str, account: str, amount, kind="credit.requested", reason="synthetic request") -> dict:
        return self.call("deliver", {"product_id": self.st["product_id"], "request_id": request_id, "kind": kind, "virtual_now": self.vnow(),
                                     "payload": {"account": account, "amount_cents": amount, "reason": reason}}, 60)

    def state(self) -> dict:
        return self.rpc("client_state", {})

    # -- the bounded scenario ---------------------------------------------------------------------
    def script(self, poll_s: float, build_s: float, change_s: float, relay_rules: bool = True) -> dict:
        reasons, rows, t0 = [], [], time.monotonic()
        # (step, request_id, account, amount, expected status, rule named in the summary, credits expected once settled)
        before = [("r1-basic", "req-001", "acct-1", 1000, "handled", "R1", 1), ("r1-at-limit", "req-002", "acct-1", 5000, "handled", "R1", 1),
                  ("r2-above-limit", "req-003", "acct-1", 5001, "rejected", "R2", 0), ("r4-503-recovered", "req-004", "acct-503", 2500, "handled", "R1", 1),
                  ("r3-frozen", "req-005", "acct-frozen", 1000, "rejected", "R3", 0), ("r3-unknown", "req-006", "acct-404", 1000, "rejected", "R3", 0),
                  ("duplicate-request-id", "req-001", "acct-1", 1000, "handled", "R1", None), ("r1-3000", "req-007", "acct-1", 3000, "handled", "R1", 1),
                  ("uncertain-response-lost", "req-008", "acct-lost", 1200, "deferred", "R4", 1)]
        after = [("limit-2000-at-limit", "req-101", "acct-1", 2000, "handled", "R1", 1), ("limit-2000-above", "req-102", "acct-1", 3000, "rejected", "R2", 0),
                 ("limit-2000-503-used", "req-103", "acct-503", 1500, "handled", "R1", 1),
                 ("resend-req-001-new-id", "req-201", "acct-1", 1000, "handled", "R1", 1), ("resend-req-007-new-id", "req-202", "acct-1", 3000, "rejected", "R2", 0)]
        expected_replays = 1             # the one deliberate replay: req-008's credit was applied, its answer lost, and the harness resent the same key
        summary = {"started": datetime.now(timezone.utc).isoformat(timespec="seconds"), "relay_url": self.sec["relay_url"], "synthetic": True}
        self.st["vnow"] = T0

        def settle(rid, want, total=40.0):
            """Wait (bounded) until the world holds `want` credits for the full key credit:<rid> AND the harness has resolved the uncertain
            credit by resending the same key (the applied credit is already there; only the resend proves the harness finished it)."""
            end = time.monotonic() + total
            while True:
                st = self.state()
                n = [bare(c["idempotency_key"]) for c in st["live"]["credits"]].count(f"credit:{rid}")
                if (n == want and st["live"]["replayed_keys"] >= expected_replays) or time.monotonic() >= end:
                    return n, st
                time.sleep(0.5)
        try:
            summary["describe"] = self.call("describe", {}, 10)
            sub = self.submit()
            order_id = sub["order_id"]
            summary["submit_order"] = sub
            summary["live"] = self.wait_live(order_id, poll_s, build_s)
            again = self.call("submit_order", self.last_args, 15)                      # the same order_id twice is ONE order
            summary["submit_order_resent"] = again
            if again.get("product_id") != sub.get("product_id") or again.get("accepted") is not True:
                reasons.append(f"the resent submit_order was not answered as the same order: {again}")
            hook = self.rpc("client_webhook", {"type": "approval.decided", "data": {"approval_id": "appr-1", "subject": "synthetic", "amount": 1,
                                                                                     "decision": "approved", "by": "synthetic"}, "timeout_s": 15}, 25)
            summary["webhook"] = hook
            if hook.get("timeout") or "output" not in hook:
                reasons.append(f"the webhook item was not answered with an output: {hook}")
            for phase, version, plan in (("before_change", "1.0.0", before), ("after_change", "2.0.0", after)):
                if phase == "after_change":
                    ch = self.submit("change", CHANGE_TEXT)
                    summary["change_order"] = {**ch, "virtual_now": self.st["vnow"]}
                    summary["change_live"] = self.wait_live(ch["order_id"], poll_s, change_s)
                for step, rid, acct, amt, want, rule, credits in plan:
                    t = time.monotonic()
                    got = self.deliver(rid, acct, amt)
                    first = next((r for r in rows if r["request_id"] == rid), None)
                    ok = got.get("status") == want and rule in (got.get("summary") or "") and got.get("served_by_version") == (first or {}).get("got", {}).get("served_by_version", version) \
                        and (got == first["got"] if first else True)          # a repeated request_id must answer the first result unchanged
                    rows.append({"step": step, "phase": phase, "request_id": rid, "account": acct, "amount_cents": amt,
                                 "expected": {"status": want, "rule": rule, "served_by_version": version, "credits": credits},
                                 "got": got, "ok": ok, "seconds": round(time.monotonic() - t, 2)})
                    if not ok:
                        reasons.append(f"{step}: expected {want}/{rule}/{version}, got {got.get('status')}/{got.get('served_by_version')}: {got.get('summary')}")
                    if rid == "req-008":                                          # the Uncertain path: the harness must finish it by itself
                        n, _ = settle(rid, 1)
                        rows[-1]["credits_after_wait"] = n
            # Observation only, never a failure: a refusal whose text contains "temporarily". The contract says a refusal is final (rejected).
            t = time.monotonic()
            got = self.deliver("req-301", "acct-temp", 800)
            before_n = attempts(self.state()["live"], "credit:req-301")
            time.sleep(8)
            st_obs = self.state()
            summary["observed_temporarily_refusal"] = {
                "request_id": "req-301", "answer": got, "seconds_to_answer": round(time.monotonic() - t, 2), "world_attempts_at_answer": before_n,
                "world_attempts_8s_later": attempts(st_obs["live"], "credit:req-301"), "contract_expects": "rejected",
                "credits_in_world": [c["idempotency_key"] for c in st_obs["live"]["credits"]].count("credit:req-301")}
            st = st_obs
            summary["world_state"] = {k: st[k] for k in ("phase", "build", "changes", "live", "practice", "relay", "empty_polls", "tool_calls")}
            credits = [bare(c["idempotency_key"]) for c in st["live"]["credits"]]
            for rid in sorted({r["request_id"] for r in rows}):
                want = next(r["expected"]["credits"] for r in rows if r["request_id"] == rid and r["expected"]["credits"] is not None)
                if credits.count(f"credit:{rid}") != want:
                    reasons.append(f"credit:{rid}: {credits.count(f'credit:{rid}')} credits in the world, expected {want}")
            if credits.count("credit:req-301"):
                reasons.append("credit:req-301 was credited although the service refused it")
            if len(credits) != len(set(credits)):
                reasons.append("a key was credited twice")
            bal = st["live"]["balances"]
            want_bal = {"acct-1": 22000, "acct-503": 14000, "acct-frozen": 10000, "acct-lost": 11200, "acct-temp": 10000}
            if bal != want_bal:
                reasons.append(f"final live balances {bal} differ from the expected {want_bal}")
            if st["live"]["injected_503"] != ["acct-503"]:
                reasons.append(f"the scripted 503 was injected {st['live']['injected_503']}, expected once for acct-503")
            if st["live"]["lost_responses"] != ["acct-lost"]:
                reasons.append(f"the scripted lost response happened {st['live']['lost_responses']}, expected once for acct-lost")
            if st["live"]["replayed_keys"] != expected_replays:      # any other replay means the harness resent a key it did not need to
                reasons.append(f"{st['live']['replayed_keys']} replayed idempotency keys in the live copy, expected exactly {expected_replays} (the deliberate req-008 one)")
            if st["practice"]["credits"]:
                reasons.append("the practice copy was credited (the app token must reach the live copy only)")
            build, changes = st["build"] or {}, st["changes"]
            if build.get("order_id") != order_id or build.get("version") != "1.0.0":
                reasons.append(f"build reported as {build}, expected order {order_id} at 1.0.0")
            if {k: v["version"] for k, v in changes.items()} != {summary["change_order"]["order_id"]: "2.0.0"}:
                reasons.append(f"changes reported as {changes}, expected only {summary['change_order']['order_id']} at 2.0.0")
            if st["tool_calls"].get("world:mark_build_complete") != 1:
                reasons.append(f"mark_build_complete reached the world {st['tool_calls'].get('world:mark_build_complete')} times, expected 1")
            ro = [{"message_id": m, **v} for m, v in st["relay"]["reoffered"].items() if v["tool"] == "deliver" and v["acks_dropped"]]
            summary["relay_rules"] = {"reoffered_deliver_items": ro, "webhook_reply": hook}
            if relay_rules:
                if not ro or ro[0]["offers"] < 2:
                    reasons.append("the relay re-offer rule was not exercised: start the world with --drop-first-ack-for deliver:acct-503 --reoffer-s 0.4")
                elif ro[0]["reply_calls"] != 1:
                    reasons.append(f"the re-offered deliver item was replied to {ro[0]['reply_calls']} times, expected once")
        except ScriptFailure as e:
            reasons.append(str(e))
        summary.update(deliveries=rows, seconds=round(time.monotonic() - t0, 1), reasons=reasons, ok=not reasons)
        json.dump(summary, open(os.path.join(self.dir, "client_summary.json"), "w"), indent=1)
        return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state-dir", default=os.environ.get("SIMWORLD_STATE_DIR"), required=not os.environ.get("SIMWORLD_STATE_DIR"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("describe"); sub.add_parser("submit-order"); sub.add_parser("change"); sub.add_parser("state")
    sub.add_parser("status").add_argument("order", nargs="?")
    d = sub.add_parser("deliver")
    d.add_argument("request_id"); d.add_argument("account"); d.add_argument("amount", type=int)
    d.add_argument("--repeat", action="store_true", help="send the same request_id a second time and compare the answers")
    s = sub.add_parser("script")
    s.add_argument("--poll-s", type=float, default=2.0); s.add_argument("--build-timeout", type=float, default=120.0); s.add_argument("--change-timeout", type=float, default=60.0)
    s.add_argument("--skip-relay-rules", action="store_true", help="do not require the world to have been started with --drop-first-ack-for")
    a = ap.parse_args(argv)
    c = Client(a.state_dir)
    try:
        if a.cmd == "script":
            out = c.script(a.poll_s, a.build_timeout, a.change_timeout, not a.skip_relay_rules)
            print(json.dumps(out, indent=1))
            if not out["ok"]:
                print("SCRIPT FAILED: " + "; ".join(out["reasons"]), file=sys.stderr)
            return 0 if out["ok"] else 1
        if a.cmd == "describe":
            out = c.call("describe", {}, 10)
        elif a.cmd == "submit-order":
            out = c.submit()
        elif a.cmd == "change":
            out = c.submit("change", CHANGE_TEXT)
        elif a.cmd == "status":
            out = c.status(a.order or c.st.get("change_order_id") or c.st["order_id"])
        elif a.cmd == "state":
            out = c.state()
        else:
            out = c.deliver(a.request_id, a.account, a.amount)
            if a.repeat:
                again = c.deliver(a.request_id, a.account, a.amount)
                out = {"first": out, "again": again, "same_answer": out == again}
        print(json.dumps(out, indent=1))
        return 0
    except ScriptFailure as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
