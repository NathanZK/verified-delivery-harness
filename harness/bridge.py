"""BridgeAgent: a coding agent served by sessions the authenticated Claude Desktop app starts (no login, key or token of its own).

The harness stays the authority. It writes an ORDER (harness/bridge_spool.py); an orchestrator session the owner started relays it with the app's
own `start_session`/`stop_session`; the harness then decides what happened ONLY from the app's own files (harness/bridge_evidence.py): the session
record found by title + working directory, the transcript found by the record's session id, the ordered nonce and fixed prompt inside it, the
`AGENT_DONE` marker, the last assistant `stop_reason`, and the models and token usage the transcript records. An acknowledgement from the
orchestrator only says where to look; it never decides an outcome.

The task text is written to TASK.md in the working directory, so the orchestrator and the spool carry no client text, rule or hidden check.

Invocation states: issued -> started | rejected | lost | unfinished | stopped; started -> finished | stopped | lost | unfinished | failed.
Every wait ends in one of them; nothing waits past `deadline_epoch`. `finished` returns a record to the pipeline's unchanged identity gate;
`unfinished` and `stopped` return records; `lost`, `rejected` and a failed verification raise BridgeError carrying a reason code.
"""
from __future__ import annotations

import os
import secrets
import time
from dataclasses import dataclass

from harness import bridge_spool as bs
from harness.agentbase import AgentError, refuse_costly
from harness.bridge_evidence import AppEvidence, EvidenceError, exact_first_message

NAME = "claude-desktop"
TERMINAL = ("finished", "stopped", "lost", "unfinished", "rejected", "failed")


class BridgeError(AgentError):
    """An invocation that cannot count as a result. `code` becomes the run's reason."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


@dataclass
class BridgeConfig:
    spool: str = ""
    projects_dir: str = ""
    sessions_dir: str = ""
    agent_timeout_s: float = 900.0
    heartbeat_s: float = 120.0
    start_grace_s: float = 300.0
    settle_s: float = 6.0
    poll_s: float = 2.0
    stop_grace_s: float = 30.0
    reject_confirm_s: float = 10.0
    quiesce_s: float = 30.0
    phase_wait_s: float = 600.0
    permission_mode: str = "acceptEdits"
    request_app_delete: bool = False
    forbidden: tuple = ()               # locations a builder-side tool input must never mention (the detective control); built from the environment

    @classmethod
    def from_env(cls, env=None) -> "BridgeConfig":
        e = os.environ if env is None else env

        def f(k, d):
            try:
                return float(e.get(k) or d)
            except ValueError:
                return d
        home = os.path.expanduser("~")
        work = e.get("HARNESS_WORKDIR") or e.get("SIMHOURS_WORKDIR") or os.path.join(home, ".vdh-harness", "work")
        spool = e.get("BRIDGE_SPOOL") or bs.default_root()
        forbidden = tuple(x for x in (spool, os.path.join(work, "harness"), e.get("LEDGER_DIR") and os.path.abspath(e["LEDGER_DIR"]),
                                      e.get("EVIDENCE_DIR") and os.path.abspath(e["EVIDENCE_DIR"]), (e.get("HARNESS_CHECKS_REPO") or "").strip()) if x)
        return cls(forbidden=forbidden, spool=spool, projects_dir=e.get("CLAUDE_PROJECTS_DIR") or os.path.join(home, ".claude", "projects"),
                   sessions_dir=e.get("CLAUDE_APP_SESSIONS_DIR") or os.path.join(home, "Library", "Application Support", "Claude", "claude-code-sessions"),
                   agent_timeout_s=f("BRIDGE_AGENT_TIMEOUT_S", 900), heartbeat_s=f("BRIDGE_HEARTBEAT_S", 120), start_grace_s=f("BRIDGE_START_GRACE_S", 300),
                   settle_s=f("BRIDGE_SETTLE_S", 6), poll_s=f("BRIDGE_POLL_S", 2), stop_grace_s=f("BRIDGE_STOP_GRACE_S", 30),
                   reject_confirm_s=f("BRIDGE_REJECT_CONFIRM_S", 10), quiesce_s=f("BRIDGE_QUIESCE_S", 30), phase_wait_s=f("BRIDGE_PHASE_WAIT_S", 600),
                   request_app_delete=e.get("BRIDGE_REQUEST_APP_DELETE") == "1")


class BridgeAgent:
    name = NAME
    wants_ctx = True

    def __init__(self, model: str, effort: str | None = None, config: BridgeConfig | None = None, clock=time.time, sleep=time.sleep,
                 verifier=None, nonce=None):
        self.model, self.effort = model, effort
        self.cfg = config or BridgeConfig.from_env()
        self.clock, self.sleep = clock, sleep
        self.spool = bs.Spool(self.cfg.spool, clock=clock)
        self.ev = AppEvidence(self.cfg.projects_dir, self.cfg.sessions_dir)
        self.verifier = verifier
        self._nonce = nonce or (lambda: secrets.token_hex(8))

    @staticmethod
    def make_boundary(pcfg, env, work_root: str):
        """The confidentiality boundary this adapter needs (called by Pipeline.from_env): see harness/bridge_boundary.py."""
        from harness import bridge_exposure
        from harness.bridge_boundary import Boundary
        bc = BridgeConfig.from_env(env)
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return Boundary(bs.Spool(bc.spool), AppEvidence(bc.projects_dir, bc.sessions_dir), bc, scratch_root=os.path.join(work_root, "harness", "scratch"),
                        ledger_dir=pcfg.ledger_dir, evidence_dir=pcfg.evidence_dir, snapshot_root=os.path.join(work_root, "harness", "frozen"),
                        exposure=lambda: bridge_exposure.exposure_scan(env=env, repo_root=repo_root))

    # ---- kv helpers (scoped by the pipeline) ----------------------------------------------------------------------
    @staticmethod
    def _state(ctx, inv, **upd):
        cur = ctx["kv_get"](f"bridge:{inv}") or {}
        cur.update(upd)
        ctx["kv_set"](f"bridge:{inv}", cur)
        return cur

    def _close_stale(self, ctx, current: str) -> None:
        """Resume: an earlier invocation of this run that never reached a terminal state is cancelled or stopped and marked lost; its result is never adopted."""
        for inv in list(ctx["kv_get"]("bridge:index") or []):
            if inv == current:
                continue
            st = ctx["kv_get"](f"bridge:{inv}") or {}
            if st.get("state") in TERMINAL or not st:
                continue
            try:
                if not self.spool.claimed(inv):
                    self.spool.cancel(inv)
                if st.get("session_id"):
                    self.spool.write_follow_up(inv, "stop", st["session_id"], st.get("phase", "builder"))
            except (bs.SpoolError, OSError):
                pass
            self._state(ctx, inv, state="lost", closed="resume")

    # ---- the invocation ------------------------------------------------------------------------------------------
    def run(self, prompt: str, workdir: str, title: str = "harness", stop=None, ctx: dict | None = None) -> dict:
        refuse_costly(self.model)
        if not ctx or not all(k in ctx for k in ("run_id", "role", "ordinal", "kv_get", "kv_set", "deadline_epoch")):
            raise BridgeError("evidence_mismatch", "the bridge needs the pipeline's invocation context")
        role, inv = ctx["role"], f"{ctx['run_id']}.{ctx['ordinal']}"
        bs.valid_inv(inv)
        if role == "checks" and not ctx.get("frozen"):
            raise BridgeError("quiescence_failed", "a checks invocation was requested before the builder's tree was frozen")
        cwd = os.path.realpath(workdir)
        if not os.path.isdir(cwd):
            raise AgentError(f"workdir {workdir!r} does not exist")
        self._close_stale(ctx, inv)
        t0 = self.clock()
        order = self.spool.make_order(inv=inv, run=ctx["run_id"], role=role, nonce=self._nonce(), cwd=cwd, model=self.model, effort=self.effort,
                                      permission_mode=self.cfg.permission_mode, deadline_epoch=min(float(ctx["deadline_epoch"]), t0 + self.cfg.agent_timeout_s))
        marker, task = os.path.join(cwd, "AGENT_DONE"), os.path.join(cwd, "TASK.md")
        for p in (marker,):
            try:
                os.unlink(p)
            except FileNotFoundError:
                pass
        fd = os.open(task, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(prompt + "\n\nWhen you are completely finished, create an empty file named AGENT_DONE in this directory (the directory this file is in).")
        index = list(ctx["kv_get"]("bridge:index") or [])
        ctx["kv_set"]("bridge:index", index + [inv])
        self._state(ctx, inv, state="issued", phase=order["phase"], order_sha=order["sha256"], role=role, issued=t0, cwd=cwd)   # kv first, then the order file
        try:
            self.spool.write_order(order)
            return self._wait(ctx, order, stop, marker, t0)
        finally:
            for p in (task, marker):
                try:
                    os.unlink(p)
                except FileNotFoundError:
                    pass

    def _wait(self, ctx, order, stop, marker, t0) -> dict:
        cfg, inv, cwd, role = self.cfg, order["inv"], order["cwd"], order["role"]
        line = bs.prompt_line(inv, order["nonce"], role)
        rec = tr_path = tr = None
        stopping = None                    # (reason, since)
        stop_written = False
        comp_since, sig = None, None
        reject_since = None
        while True:
            now = self.clock()
            try:
                if rec is None:
                    rec = self.ev.find_record(inv, cwd)
                    if rec:
                        self._state(ctx, inv, state="started", session_id=rec["session_id"], cli_session_id=rec["cli_session_id"], record_created=rec["created_at_epoch"])
                if rec and tr_path is None and rec.get("cli_session_id"):
                    tr_path = self.ev.transcript_path(rec["cli_session_id"])
                tr = self.ev.read_transcript(tr_path) if tr_path else None
                if rec:                                            # keep the record fresh (activity times, turns)
                    rec = self.ev.find_record(inv, cwd) or rec
            except EvidenceError as e:
                if "more than one" in str(e):
                    self._fail(ctx, order, rec, tr, "failed", "evidence_mismatch", str(e))
                tr = None                                          # unreadable now: keep waiting; the deadline ends it
            if tr and tr["first_user_text"] is not None and not exact_first_message(tr, order["background"], order["prompt"]):
                self._fail(ctx, order, rec, tr, "failed", "evidence_mismatch", "the session's first message is not exactly what was ordered")
            if rec and ((order["effort"] and rec.get("effort") != order["effort"]) or rec.get("permission_mode") != order["permission_mode"]):
                self._fail(ctx, order, rec, tr, "failed", "evidence_mismatch", "the session's effort or permission mode differs from the order")
            marker_ok = os.path.exists(marker)
            comp = bool(tr) and marker_ok and tr["last_stop_reason"] == "end_turn"
            cur_sig = (tr["size"], tr["mtime"]) if tr else None
            if comp:
                if comp_since is None or cur_sig != sig:
                    comp_since = now
                sig = cur_sig
            else:
                comp_since, sig = None, None
            reason = stop() if stop else None
            if reason and stopping is None:
                stopping = (reason, now)
            if comp and (stopping is not None or now - comp_since >= cfg.settle_s):
                return self._finished(ctx, order, rec, tr, t0)          # completion at the instant of a stop still counts as finished
            if stopping is not None:
                if rec is None and not self.spool.claimed(inv):
                    self.spool.cancel(inv)
                    return self._stopped(ctx, order, rec, stopping[0], t0, tr)
                if rec and not stop_written:
                    self._write_stop(order, rec)
                    stop_written = True
                if now - stopping[1] >= cfg.stop_grace_s:
                    return self._stopped(ctx, order, rec, stopping[0], t0, tr)
            else:
                hb = self.spool.heartbeat(order["phase"])
                ref = hb["at"] if hb and hb["at"] >= t0 else None
                fresh = ref is not None and now - ref <= cfg.heartbeat_s
                if now >= order["deadline_epoch"]:
                    if rec:
                        self._write_stop(order, rec)
                    return self._unfinished(ctx, order, rec, tr, t0) if fresh else self._lost(ctx, order, rec, tr)
                if (ref is None and now - t0 > cfg.start_grace_s) or (ref is not None and not fresh):
                    if rec:
                        self._write_stop(order, rec)
                    return self._lost(ctx, order, rec, tr)
                rej = [a for a in self.spool.acks(inv) if a["event"] in ("rejected", "error")]
                if rej and rec is None:
                    reject_since = reject_since or now
                    if now - reject_since >= cfg.reject_confirm_s:
                        self._fail(ctx, order, rec, tr, "rejected", "orchestrator_rejected", "the orchestrator refused or failed to start the session")
            self.sleep(cfg.poll_s)

    def _write_stop(self, order, rec) -> None:
        try:
            self.spool.write_follow_up(order["inv"], "stop", rec["session_id"], order["phase"])
        except (bs.SpoolError, OSError):
            pass

    def _finish(self, ctx, inv, state, **kw):
        return self._state(ctx, inv, state=state, **kw)

    def _base(self, order, rec, t0) -> dict:
        return {"harness": NAME, "requested_agent": NAME, "requested_model": self.model, "requested_effort": self.effort, "inv": order["inv"],
                "session_id": rec["session_id"] if rec else None, "conversation_id": rec["cli_session_id"] if rec else None, "seconds": round(self.clock() - t0, 2),
                "cost_usd": None}

    def _verify(self, ctx, order, tr, finished: bool):
        """The detective controls on whatever transcript exists, for EVERY ending (a violation is a violation even when the child never finished)."""
        extra = {"forbidden": self.cfg.forbidden}
        if order["role"] == "checks" and finished:
            try:
                extra["checks_file"] = open(os.path.join(order["cwd"], "checks.json"), encoding="utf-8").read()
            except OSError:
                extra["checks_file"] = None
        violations = (self.verifier or _default_verifier)(order["role"], tr, order, extra) if tr is not None else []
        if violations:
            self._finish(ctx, order["inv"], "failed")
            v = violations[0]
            raise BridgeError(v["code"], v.get("detail", v["code"]))

    def _finished(self, ctx, order, rec, tr, t0) -> dict:
        inv = order["inv"]
        self._verify(ctx, order, tr, finished=True)
        self._finish(ctx, inv, "finished")
        return {**self._base(order, rec, t0), "models_used": tr["models"], "identity_source": "execution_record" if tr["models"] else "none",
                "finished": True, "model_calls": tr["messages"], "usage_raw": tr["usage_raw"], "tokens": tr["tokens"],
                "evidence": {"messages": tr["messages"], "transcript_sha256_prefix": tr["sha256_prefix"], "record_found": True}}

    def _unfinished(self, ctx, order, rec, tr, t0) -> dict:
        self._verify(ctx, order, tr, finished=False)
        self._finish(ctx, order["inv"], "unfinished")
        return {**self._base(order, rec, t0), "models_used": (tr or {}).get("models", []), "identity_source": "execution_record" if (tr or {}).get("models") else "none",
                "finished": False, "model_calls": (tr or {}).get("messages", 0), "usage_raw": (tr or {}).get("usage_raw", []), "tokens": (tr or {}).get("tokens"), "timed_out": True}

    def _stopped(self, ctx, order, rec, reason, t0, tr=None) -> dict:
        self._verify(ctx, order, tr, finished=False)
        self._finish(ctx, order["inv"], "stopped")
        return {**self._base(order, rec, t0), "models_used": [], "identity_source": "none", "finished": False, "stopped": reason, "model_calls": 0, "usage_raw": []}

    def _lost(self, ctx, order, rec, tr):
        self._fail(ctx, order, rec, tr, "lost", "orchestrator_lost", "the orchestrator stopped polling before the invocation completed")

    def _fail(self, ctx, order, rec, tr, state: str, code: str, message: str):
        """Every failing ending: a session the harness knows of is told to stop (a terminal state is never revisited), the detective controls run on whatever transcript
        exists FIRST (a violation outranks the ending's own code), then the invocation ends with its reason code."""
        if rec:
            self._write_stop(order, rec)
        elif not self.spool.claimed(order["inv"]):
            self.spool.cancel(order["inv"])         # an order nobody claimed must not be started later for a run that has already given up
        try:
            self._verify(ctx, order, tr, finished=False)
        except BridgeError:
            raise
        self._finish(ctx, order["inv"], state)
        raise BridgeError(code, message)


def _default_verifier(role, tr, order, extra):
    from harness import bridge_verify
    return bridge_verify.verify_child(role, tr, order, extra_forbidden=extra.get("forbidden", ()), checks_file=extra.get("checks_file", "__absent__"))
