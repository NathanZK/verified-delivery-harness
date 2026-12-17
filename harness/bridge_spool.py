"""The spool between the harness and an orchestrator session, and the orchestrator's two commands.

The orchestrator is a Claude Desktop session that only relays: `python -m harness.bridge_spool poll --role builder|examiner` returns ONE order
to execute with the app's own session tools, and `... ack` reports what happened. Nothing it prints or writes decides an outcome: the
harness resolves every result from the app's own records (harness/bridge_evidence.py). Honest limits (see docs/BRIDGE_RUNBOOK.md and the README):
all actors run as the same macOS user, so the order's sha256 is an integrity check and not proof of origin, and a `--role` is a self-declaration.

Layout under the spool root (mode 0700), one directory per invocation `<inv>` (shape `run-YYYYMMDDTHHMMSSZ-xxxxxx.N`, validated; no other name is
ever joined to a path):
  <inv>/order.json  cancel  stop.json  delete.json   written by the harness
  <inv>/claim-start claim-stop claim-delete          created O_EXCL by `poll` (delivery is AT MOST ONCE: a claimed order is never printed again)
  <inv>/ack-<n>-<event>.json                         numbered, never overwritten
  heartbeat-<role>.json  phase  shutdown-<role>  shutdown-<role>.ack  orchestrator-<role>.lock
The order text is a FIXED sentence plus a nonce line; the task itself is in TASK.md in the invocation's working directory, so no client text, rule or
hidden check ever passes through the orchestrator or the spool.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time

INV_RE = re.compile(r"^run-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}\.[0-9]{1,4}$")
SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
EVENTS = {"started", "rejected", "error", "stopped", "deleted"}
ROLES = ("builder", "examiner")
FIXED_PROMPT = ("Your task is in the file TASK.md in this directory. Read it and do exactly what it says. "
                "Reply with the single word: done")
FIXED_BACKGROUND = ("This session was started by the delivery harness to do one small, self-contained piece of work described in TASK.md in its "
                    "working directory. Do only that work, inside this directory, and nothing else.")
HEARTBEAT_STALE_S = 120


class SpoolError(ValueError):
    pass


def valid_inv(inv) -> str:
    if not isinstance(inv, str) or not INV_RE.match(inv):
        raise SpoolError("invalid invocation id")
    return inv


def prompt_line(inv: str, nonce: str, role: str) -> str:
    return f"vdh-inv:{inv}:{nonce}:{role}"


def order_phase(role: str) -> str:
    return "examiner" if role == "checks" else "builder"


def canonical_sha(obj: dict) -> str:
    body = {k: v for k, v in obj.items() if k != "sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def clean_detail(text) -> str:
    return re.sub(r"[^A-Za-z0-9 _:.-]", "", str(text or ""))[:200]


class Spool:
    def __init__(self, root: str, clock=time.time):
        self.root, self.clock = root, clock
        os.makedirs(root, mode=0o700, exist_ok=True)
        try:
            os.chmod(root, 0o700)
        except OSError:
            pass

    # ---- helpers --------------------------------------------------------------------------------------------------
    def inv_dir(self, inv: str, create=False) -> str:
        d = os.path.join(self.root, valid_inv(inv))
        if create:
            os.makedirs(d, mode=0o700, exist_ok=True)
        return d

    def _write(self, path: str, obj) -> None:
        tmp = f"{path}.tmp-{os.getpid()}"
        with open(tmp, "w") as fh:
            json.dump(obj, fh, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def _read(self, path: str):
        try:
            with open(path) as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None

    def _claim(self, path: str, who: str = "") -> bool:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w") as fh:
            json.dump({"at": self.clock(), "by": who}, fh)
        return True

    # ---- harness side ---------------------------------------------------------------------------------------------
    def make_order(self, *, inv, run, role, nonce, cwd, model, effort, permission_mode, deadline_epoch) -> dict:
        valid_inv(inv)
        order = {"kind": "start", "inv": inv, "run": run, "role": role, "phase": order_phase(role), "nonce": nonce,
                 "prompt": f"{prompt_line(inv, nonce, role)}\n{FIXED_PROMPT}", "background": FIXED_BACKGROUND, "title": f"vdh:{inv}", "cwd": cwd,
                 "model": model, "effort": effort, "permission_mode": permission_mode, "deadline_epoch": deadline_epoch}
        order["sha256"] = canonical_sha(order)
        return order

    def write_order(self, order: dict) -> None:
        d = self.inv_dir(order["inv"], create=True)
        if order.get("sha256") != canonical_sha(order):
            raise SpoolError("order sha256 does not match its content")
        self._write(os.path.join(d, "order.json"), order)

    def cancel(self, inv: str) -> None:
        d = self.inv_dir(inv, create=True)
        self._write(os.path.join(d, "cancel"), {"at": self.clock()})

    def write_follow_up(self, inv: str, kind: str, session_id: str, phase: str) -> None:
        if kind not in ("stop", "delete") or not SESSION_RE.match(session_id or ""):
            raise SpoolError("bad follow-up order")
        o = {"kind": kind, "inv": valid_inv(inv), "session_id": session_id, "phase": phase}
        o["sha256"] = canonical_sha(o)
        self._write(os.path.join(self.inv_dir(inv, create=True), f"{kind}.json"), o)

    def set_phase(self, phase: str) -> None:
        if phase not in ROLES:
            raise SpoolError("bad phase")
        self._write(os.path.join(self.root, "phase"), {"phase": phase, "at": self.clock()})

    def phase(self) -> str:
        d = self._read(os.path.join(self.root, "phase"))
        return d["phase"] if isinstance(d, dict) and d.get("phase") in ROLES else "builder"

    def shutdown(self, role: str) -> None:
        if role not in ROLES:
            raise SpoolError("bad role")
        self._write(os.path.join(self.root, f"shutdown-{role}"), {"at": self.clock()})

    def clear_shutdown(self, role: str) -> None:
        for n in (f"shutdown-{role}", f"shutdown-{role}.ack"):
            try:
                os.unlink(os.path.join(self.root, n))
            except FileNotFoundError:
                pass

    def heartbeat(self, role: str) -> dict | None:
        if role not in ROLES:
            raise SpoolError("bad role")
        d = self._read(os.path.join(self.root, f"heartbeat-{role}.json"))
        if not isinstance(d, dict) or not isinstance(d.get("at"), (int, float)) or d.get("role") != role:
            return None
        return d

    def shutdown_acked(self, role: str) -> bool:
        """True once an orchestrator's poll has actually returned `shutdown` for this role (observed, not assumed)."""
        return os.path.exists(os.path.join(self.root, f"shutdown-{role}.ack"))

    def acks(self, inv: str) -> list[dict]:
        d = self.inv_dir(inv)
        out = []
        if os.path.isdir(d):
            for n in os.listdir(d):
                m = re.match(r"^ack-([0-9]+)-([a-z]+)\.json$", n)
                if m:
                    a = self._read(os.path.join(d, n))
                    if isinstance(a, dict) and a.get("event") in EVENTS:
                        out.append({**a, "n": int(m.group(1))})
        return sorted(out, key=lambda a: a["n"])

    def claimed(self, inv: str, kind: str = "start") -> bool:
        return os.path.exists(os.path.join(self.inv_dir(inv), f"claim-{kind}"))

    def order_sha(self, inv: str) -> str | None:
        o = self._read(os.path.join(self.inv_dir(inv), "order.json"))
        return o.get("sha256") if isinstance(o, dict) and o.get("sha256") == canonical_sha(o) else None

    # ---- orchestrator side (the CLI) --------------------------------------------------------------------------------
    def _touch_heartbeat(self, role: str, session: str | None) -> None:
        self._write(os.path.join(self.root, f"heartbeat-{role}.json"), {"at": self.clock(), "role": role, "orchestrator_session": session})

    def _lock(self, role: str, session: str | None) -> bool:
        """One orchestrator per role: a second session polling while a fresh lock exists gets idle."""
        path = os.path.join(self.root, f"orchestrator-{role}.lock")
        cur = self._read(path)
        now = self.clock()
        if isinstance(cur, dict) and cur.get("session") != session and now - float(cur.get("at", 0)) < HEARTBEAT_STALE_S:
            return False
        self._write(path, {"session": session, "at": now})
        return True

    def _next_order(self, role: str):
        try:
            names = sorted(n for n in os.listdir(self.root) if INV_RE.match(n))
        except OSError:
            return None
        if self.phase() != role:
            return None
        for kind in ("start", "stop", "delete"):
            for inv in names:
                d = os.path.join(self.root, inv)
                o = self._read(os.path.join(d, "order.json" if kind == "start" else f"{kind}.json"))
                if not isinstance(o, dict) or o.get("sha256") != canonical_sha(o) or o.get("inv") != inv or o.get("phase") != role:
                    continue
                if kind == "start" and (os.path.exists(os.path.join(d, "cancel")) or float(o.get("deadline_epoch", 0)) <= self.clock()):
                    continue
                if self._claim(os.path.join(d, f"claim-{kind}"), role):
                    return o
        return None

    def poll(self, role: str, wait: float = 0.0, session: str | None = None, sleep=time.sleep) -> dict:
        if role not in ROLES:
            raise SpoolError("bad role")
        wait = max(0.0, min(float(wait), 25.0))
        end = self.clock() + wait
        while True:
            self._touch_heartbeat(role, session)
            if os.path.exists(os.path.join(self.root, f"shutdown-{role}")):
                self._write(os.path.join(self.root, f"shutdown-{role}.ack"), {"at": self.clock(), "session": session})
                return {"kind": "shutdown"}
            if not self._lock(role, session):
                return {"kind": "idle"}
            o = self._next_order(role)
            if o is not None:
                return o
            if self.clock() >= end:
                return {"kind": "idle"}
            sleep(min(1.0, max(0.05, end - self.clock())))

    def ack(self, inv: str, event: str, sha: str, session: str | None = None, detail: str = "") -> dict:
        valid_inv(inv)
        if event not in EVENTS:
            raise SpoolError("bad event")
        if session is not None and not SESSION_RE.match(session):
            raise SpoolError("bad session id")
        d = self.inv_dir(inv)
        known = {self.order_sha(inv)}
        for k in ("stop", "delete"):
            o = self._read(os.path.join(d, f"{k}.json"))
            if isinstance(o, dict) and o.get("sha256") == canonical_sha(o):
                known.add(o["sha256"])
        if sha not in known - {None}:
            return {"ok": False, "why": "sha mismatch"}
        n = len([x for x in os.listdir(d) if x.startswith("ack-")]) + 1
        while True:
            path = os.path.join(d, f"ack-{n}-{event}.json")
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                break
            except FileExistsError:
                n += 1
        with os.fdopen(fd, "w") as fh:
            json.dump({"event": event, "session_id": session, "detail": clean_detail(detail), "order_sha256": sha, "at": self.clock()}, fh)
        return {"ok": True, "n": n}


def orchestrator_session(env=None) -> str | None:
    """The app's own id for this session (`local_...`, in CLAUDE_CODE_HOST_SESSION_ID), else the CLI session id. The app's records match either (verified: the CLI id
    equals a record's cliSessionId and never its sessionId, so the host id is the one that names the record directly). Identifiers, not credentials."""
    e = os.environ if env is None else env
    return e.get("CLAUDE_CODE_HOST_SESSION_ID") or e.get("CLAUDE_CODE_SESSION_ID") or None


def default_root() -> str:
    return os.environ.get("BRIDGE_SPOOL") or os.path.join(os.environ.get("HARNESS_WORKDIR") or os.path.expanduser("~/.vdh-harness/work"), "harness", "bridge")


def main(argv=None, spool: Spool | None = None, out=None) -> int:
    out = out or sys.stdout
    ap = argparse.ArgumentParser(prog="harness.bridge_spool")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("poll")
    p.add_argument("--role", required=True, choices=ROLES)
    p.add_argument("--wait", type=float, default=0.0)
    a = sub.add_parser("ack")
    a.add_argument("--inv", required=True)
    a.add_argument("--event", required=True)
    a.add_argument("--sha", required=True)
    a.add_argument("--session")
    a.add_argument("--detail", default="")
    ns = ap.parse_args(argv)
    sp = spool or Spool(default_root())
    try:
        res = sp.poll(ns.role, ns.wait, session=orchestrator_session()) if ns.cmd == "poll" else sp.ack(ns.inv, ns.event, ns.sha, ns.session, ns.detail)
    except SpoolError as e:
        print(json.dumps({"ok": False, "error": str(e)[:100]}), file=out)
        return 0
    print(json.dumps(res, sort_keys=True), file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
