"""The confidentiality boundary of the Claude Desktop bridge, and the isolation evidence for a reviewer.

WHAT THIS ESTABLISHES, EXACTLY. Nothing here is an operating-system boundary: the harness, the app, the orchestrators and every session run as one macOS
user. What the ordering gives is PREVENTION BY CONSTRUCTION of one channel: no hidden check, no examiner prompt and no examiner transcript exists anywhere on the
machine while a builder-side session (analyse, plan, implement) or the builder-side orchestrator can run. `freeze` verifies that those are finished and quiet
before anything about the checks is created; `handover` requires a DIFFERENT orchestrator session for the examiner phase; `scrub` removes the examiner's
transcript (the app's own delete needs a human approval card, so the harness removes its own artifact) and sweeps for the canary and the case strings.

WHAT IT DOES NOT ESTABLISH (and the evidence says so): the credentials channel (any credential that can read the stored checks), a process the harness cannot see
that outlives quiescence and waits, the examiner-phase orchestrator (examiner-side by design), the app record's model-written summary fields (swept, not
redacted), and the owner's own sessions. `lsof` and the quiet window are bounded observations, not proof against a hostile same-user process.
"""
from __future__ import annotations

import json
import os
import subprocess
import time

import shutil

from harness import bridge_verify
from harness.agentbase import AgentError
from harness.bridge import TERMINAL, BridgeConfig
from harness.bridge_evidence import AppEvidence, EvidenceError
from harness.bridge_spool import Spool

MAX_SWEEP_FILE = 32 << 20


class BoundaryError(AgentError):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def default_proc_scan(path: str) -> list[int]:
    """PIDs other than ours with an open file or working directory under `path` (lsof). Any failure raises: the caller fails closed."""
    r = subprocess.run(["lsof", "-nP", "-t", "+D", path], capture_output=True, text=True, timeout=120)
    if r.returncode not in (0, 1):
        raise RuntimeError(f"lsof exited {r.returncode}")
    return sorted({int(x) for x in r.stdout.split() if x.isdigit() and int(x) != os.getpid()})


def distinctive_strings(cases) -> list[str]:
    """String values of the cases long enough to be a meaningful needle (shorter or numeric values would only give false positives)."""
    out = set()

    def walk(v):
        if isinstance(v, str) and len(v) >= 8:
            out.add(v)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    for c in cases or []:
        walk(c.get("expect")); walk(c.get("raises")); walk(c.get("args")); walk(c.get("kwargs"))
    return sorted(out)


class Boundary:
    def __init__(self, spool: Spool, ev: AppEvidence, cfg: BridgeConfig, *, scratch_root: str, ledger_dir: str, evidence_dir: str, snapshot_root: str = "",
                 clock=time.time, sleep=time.sleep, proc_scan=None, exposure=None, remover=os.remove, mtime_clock=time.time, tree_remover=shutil.rmtree):
        self.spool, self.ev, self.cfg = spool, ev, cfg
        self.scratch_root, self.ledger_dir, self.evidence_dir, self.snapshot_root = scratch_root, ledger_dir, evidence_dir, snapshot_root
        self.clock, self.sleep, self.proc_scan, self.exposure, self.remover = clock, sleep, proc_scan or default_proc_scan, exposure, remover
        self.tree_remover = tree_remover
        self.mtime_clock = mtime_clock                     # the clock file modification times are on (the real one); `clock` may be a test clock

    # ---- helpers ---------------------------------------------------------------------------------------------------
    def _index(self, run):
        return list(run.get("bridge:index") or [])

    def _role_of(self, run, inv):
        return (run.get(f"bridge:{inv}") or {}).get("role")

    def _builder_invs(self, run):
        return [i for i in self._index(run) if self._role_of(run, i) != "checks"]

    def _first_line_role(self, tr) -> str | None:
        t = tr.get("first_user_text") or ""
        for ln in t.splitlines():
            if ln.startswith("vdh-inv:"):
                return ln.rsplit(":", 1)[-1].strip()
        return None

    def _remove(self, path: str) -> bool:
        try:
            self.remover(path)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return not os.path.exists(path)

    def _remove_tree(self, path: str) -> bool:
        try:
            self.tree_remover(path)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return not os.path.exists(path)

    def _examiner_artifacts(self, cli: str, transcript: str | None) -> list[str]:
        """The examiner session's OWN files besides its transcript: the app's tool-result directory beside it and its file-history backups (versioned copies of
        any file it wrote, checks.json included). The record is app-owned and is never edited, so its model-written summaries remain (an open channel)."""
        out = []
        if transcript:
            out.append(os.path.splitext(transcript)[0])                                   # projects/<proj>/<cli>/ (tool results)
        out.append(os.path.join(os.path.dirname(self.ev.projects_dir), "file-history", cli))
        return out

    # ---- residue sweep: before any builder-side session of a run or resume -------------------------------------------
    def residue_sweep(self, run) -> dict:
        """Start of every run and resume: put the spool back to the builder phase (a previous run left it in the examiner phase with shutdown markers), then remove
        every earlier examiner session's transcript and its own artifacts so no builder-side session of this run can read them; an unremovable one fails the run."""
        if run.get("step:freeze") is None:                   # before the freeze this is a new run (or a resume that never got that far): builder phase, fresh markers
            self.spool.set_phase("builder")
            for r in ("builder", "examiner"):
                self.spool.clear_shutdown(r)
        removed, failed = [], []
        for rec in self.ev.records_with_title_prefix("vdh:"):
            cli = rec.get("cli_session_id")
            try:
                path = self.ev.transcript_path(cli) if cli else None
                tr = self.ev.read_transcript(path) if path else None
            except EvidenceError:
                continue
            if tr and self._first_line_role(tr) == "checks":
                ok = self._remove(path)
                for extra in self._examiner_artifacts(cli, path):
                    ok = self._remove_tree(extra) and ok
                (removed if ok else failed).append(rec["title"])
        if failed:
            raise BoundaryError("scrub_failed", f"{len(failed)} earlier examiner session(s) could not be removed")
        run.set("bridge:residue", {"removed": removed, "at": self.clock()})
        return {"residue_removed": removed}

    # ---- freeze ------------------------------------------------------------------------------------------------------
    def _a_ids(self, session: str | None) -> set:
        if not session:
            return set()
        rec = self.ev.find_record_by_session(session)
        return {session} | ({rec["cli_session_id"], rec["session_id"]} if rec else set()) - {None}

    def _resolve(self, run, inv):
        st = run.get(f"bridge:{inv}") or {}
        if st.get("session_id"):
            return self.ev.find_record_by_session(st["session_id"])
        if st.get("cwd"):                                   # an order that was claimed and stopped before the harness saw a record: the record may have appeared since
            return self.ev.find_record(inv, st["cwd"])
        return None

    def _sample(self, run, invs):
        out = {}
        for inv in invs:
            rec = self._resolve(run, inv)
            tr_m = None
            if rec and rec.get("cli_session_id"):
                p = self.ev.transcript_path(rec["cli_session_id"])
                tr_m = os.stat(p).st_mtime if p else None
            out[inv] = (rec["last_activity_epoch"] if rec else None, tr_m)
        return out

    def freeze(self, run, ws: str) -> dict:
        cfg, invs = self.cfg, self._builder_invs(run)
        hb0 = self.spool.heartbeat("builder")
        a_session = hb0.get("orchestrator_session") if hb0 else None
        a_ids = self._a_ids(a_session)
        pending = [i for i in invs if (run.get(f"bridge:{i}") or {}).get("state") not in TERMINAL]
        for inv in pending:                                         # a crash left it running: ask for a stop, wait the grace, then count it lost
            st = run.get(f"bridge:{inv}") or {}
            if st.get("session_id"):
                self.spool.write_follow_up(inv, "stop", st["session_id"], st.get("phase", "builder"))
            elif not self.spool.claimed(inv):
                self.spool.cancel(inv)
        # a stopped, unfinished or lost invocation whose session record appeared after the harness stopped waiting still has a session that may be running: stop it now
        for inv in invs:
            st = run.get(f"bridge:{inv}") or {}
            if st.get("state") in ("stopped", "unfinished", "lost") and not st.get("session_id"):
                rec = self._resolve(run, inv)
                if rec:
                    self.spool.write_follow_up(inv, "stop", rec["session_id"], st.get("phase", "builder"))
                    pending.append(inv)
        if pending:
            self.sleep(cfg.stop_grace_s)
            for inv in set(pending):
                run.set(f"bridge:{inv}", {**(run.get(f"bridge:{inv}") or {}), "state": "lost", "closed": "freeze"})
        s1 = self._sample(run, invs)
        self.sleep(cfg.quiesce_s)
        s2 = self._sample(run, invs)
        now = self.clock()
        if s1 != s2:
            raise BoundaryError("quiescence_failed", "a builder-side session was still active during the quiet window")
        last = max([x for v in s2.values() for x in v if x is not None] or [0.0])
        if last > now - cfg.quiesce_s:
            raise BoundaryError("quiescence_failed", "a builder-side session was active within the quiet window")
        leftovers = [n for n in (os.listdir(self.scratch_root) if os.path.isdir(self.scratch_root) else []) if n.startswith("checks-")]
        if leftovers:
            raise BoundaryError("quiescence_failed", "examiner scratch exists before the freeze")
        index = set(self._index(run))
        start = float(run.get("start") or 0)
        for rec in self.ev.records_with_title_prefix("vdh:"):                 # this run's own sessions that it never ordered (other runs' leftovers are the residue sweep's)
            inv = rec["title"][4:]
            if inv.startswith(run.id + ".") and inv not in index:
                raise BoundaryError("isolation_violation", "an unordered session exists")
        for rec in self.ev.records_created_since(start):                      # any session the builder-side orchestrator started during this run, whatever its title
            if a_ids & set(rec.get("lineage") or []) and rec.get("title") != f"orchestrator {a_session}" and rec["title"][4:] not in index:
                raise BoundaryError("isolation_violation", "a session the builder-side orchestrator started was never ordered")
        for rec in self.ev.records_with_title_prefix("vdh:"):
            cli = rec.get("cli_session_id")
            tp = self.ev.transcript_path(cli) if cli else None
            if tp and self._first_line_role(self.ev.read_transcript(tp)) == "checks":
                raise BoundaryError("quiescence_failed", "an examiner transcript exists before the freeze")
        self.spool.shutdown("builder")
        deadline = self.clock() + cfg.stop_grace_s + cfg.quiesce_s + cfg.poll_s * 3
        while True:
            hb = self.spool.heartbeat("builder")
            ar = self.ev.find_record_by_session(a_session) if a_session else None
            if (hb is None or self.clock() - hb["at"] >= cfg.quiesce_s) and not (ar and ar.get("last_activity_epoch") and self.clock() - ar["last_activity_epoch"] < cfg.quiesce_s):
                break
            if self.clock() >= deadline:
                raise BoundaryError("quiescence_failed", "the builder-side orchestrator did not stop polling")
            self.sleep(cfg.poll_s)
        if not a_session:
            raise BoundaryError("quiescence_failed", "the builder-side orchestrator's session id is unknown; failing closed")
        arec = self.ev.find_record_by_session(a_session)
        if not arec or arec.get("last_activity_epoch") is None:
            raise BoundaryError("quiescence_failed", "the builder-side orchestrator's session record was not found; failing closed")
        a_last = arec["last_activity_epoch"]
        if self.clock() - a_last < cfg.quiesce_s:
            raise BoundaryError("quiescence_failed", "the builder-side orchestrator was active within the quiet window")
        # only now: the app keeps a finished session's process (cwd in the workspace) alive until the orchestrator archives it at shutdown
        try:
            pids = self.proc_scan(ws)
        except Exception:
            raise BoundaryError("quiescence_failed", "the process scanner is unavailable; failing closed") from None
        if pids:
            raise BoundaryError("quiescence_failed", f"{len(pids)} process(es) hold files in the workspace")
        viol = bridge_verify.orchestrator_scan(self.ev, a_session, {"paths": [self.scratch_root, self.ledger_dir, self.evidence_dir, self.snapshot_root], "session_ids": []})
        if viol:
            raise BoundaryError(viol[0]["code"], viol[0]["detail"])
        run.set("bridge:A", {"session": a_session, "last_activity": a_last, "shutdown_at": self.clock()})
        facts = {"invocations": invs, "builder_last_activity": last, "quiescence": {"window_s": cfg.quiesce_s, "records_quiet": True, "processes_found": 0,
                                                                                   "scanner": getattr(self.proc_scan, "__name__", "scanner")},
                 "orchestrator_A": {"session_id": a_session, "last_activity_at": a_last, "shutdown_acked": self.spool.shutdown_acked("builder"), "idle_verified": True,
                                    "transcript_scanned": True}, "no_checks_artifacts": True}
        run.set("bridge:freeze_facts", facts)
        return facts

    # ---- handover to the examiner-phase orchestrator --------------------------------------------------------------------
    def handover(self, run) -> dict:
        """Always re-validated, including on a resume: the examiner-phase orchestrator may have been replaced since, and the phase must be the examiner's."""
        a = run.get("bridge:A") or {}
        a_ids = self._a_ids(a.get("session"))
        t0 = self.clock()
        self.spool.set_phase("examiner")
        self.spool.clear_shutdown("examiner")
        run.set("bridge:handover_mtime", self.mtime_clock())
        while True:
            hb = self.spool.heartbeat("examiner")
            if hb and hb["at"] > t0 and hb.get("orchestrator_session"):                 # a poll made AFTER the handover began (an older heartbeat proves nothing)
                b = hb["orchestrator_session"]
                if b in a_ids:
                    raise BoundaryError("quiescence_failed", "the examiner-phase orchestrator is the builder-side orchestrator")
                rec = self.ev.find_record_by_session(b)
                if rec is not None:
                    if a_ids & set(rec.get("lineage") or []):
                        raise BoundaryError("quiescence_failed", "the examiner-phase orchestrator is a child of the builder-side orchestrator")
                    if rec.get("created_at_epoch") is not None and a.get("last_activity") is not None and rec["created_at_epoch"] < a["last_activity"]:
                        raise BoundaryError("quiescence_failed", "the examiner-phase orchestrator existed before the builder-side orchestrator went quiet")
                    # parentage is a fact only when the app's record carries a lineage field; otherwise it is UNKNOWN and the evidence says so
                    out = {"session": b, "created_at": rec.get("created_at_epoch"), "parent_is_A": False if rec.get("lineage_known") else "unknown",
                           "lineage_known": bool(rec.get("lineage_known")), "handover_done": True}
                    run.set("bridge:B", out)
                    return out
            if self.clock() - t0 >= self.cfg.phase_wait_s:
                raise BoundaryError("handover_timeout", "no examiner-phase orchestrator appeared")
            self.sleep(self.cfg.poll_s)

    # ---- scrub ------------------------------------------------------------------------------------------------------------
    def _sweep(self, needles, roots, since) -> list[str]:
        hits = []
        for root in roots:
            if not root or not os.path.exists(root):
                continue
            for dp, _, fs in os.walk(root):
                for f in fs:
                    p = os.path.join(dp, f)
                    try:
                        st = os.stat(p)
                        if st.st_mtime < since - 1 or st.st_size > MAX_SWEEP_FILE or os.path.islink(p):
                            continue
                        data = open(p, "rb").read()
                    except OSError:
                        continue
                    if any(n.encode() in data for n in needles):
                        hits.append(p)
        return hits

    def scrub(self, run, ws, cases, canary, checks_started) -> dict:
        index = self._index(run)
        inv = next((i for i in reversed(index) if self._role_of(run, i) == "checks"), None)
        st = run.get(f"bridge:{inv}") or {} if inv else {}
        facts = {"checks": {"inv": inv, "session_id": st.get("session_id"), "record_created_at": st.get("record_created"), "canary_echoed": True}}
        removed, path = False, None
        try:
            path = self.ev.transcript_path(st["cli_session_id"]) if st.get("cli_session_id") else None
        except EvidenceError:
            pass
        artifacts_gone = True
        if path:
            removed = self._remove(path)
            for extra in self._examiner_artifacts(st["cli_session_id"], path):         # its tool-result directory and file-history backups
                artifacts_gone = self._remove_tree(extra) and artifacts_gone
        gone = (path is None or not os.path.exists(path)) and artifacts_gone
        delete_requested = False
        if self.cfg.request_app_delete and st.get("session_id"):
            self.spool.write_follow_up(inv, "delete", st["session_id"], "examiner")      # needs a human approval card; never awaited
            delete_requested = True
        self.spool.shutdown("examiner")
        strings = distinctive_strings(cases)
        # 1. builder-side clean scan FIRST, so a leak into a builder session is named for what it is. Only the canary counts: the case strings can legitimately
        #    appear in the builder's code and transcripts (they derive from the client's rules), so they are only counted, for information.
        scanned, bhits, overlap = 0, [], 0
        for i in self._builder_invs(run):
            s_ = run.get(f"bridge:{i}") or {}
            try:
                p = self.ev.transcript_path(s_["cli_session_id"]) if s_.get("cli_session_id") else None
            except EvidenceError:
                p = None
            if p:
                scanned += 1
                data = open(p, "rb").read()
                if canary.encode() in data:
                    bhits.append(i)
                overlap += any(n.encode() in data for n in strings)
        facts["builder_scan"] = {"transcripts": scanned, "canary_hits": len(bhits), "string_overlap_informational": overlap}
        facts["scrub"] = {"delete_requested": delete_requested, "delete_acked": any(a["event"] == "deleted" for a in self.spool.acks(inv)) if inv else False,
                          "transcript_gone": gone, "harness_removed": removed, "artifacts_gone": artifacts_gone}
        if bhits:                                                                    # evidence is kept as it is: a builder transcript is never removed
            run.set("bridge:scrub", facts)
            self._write_evidence(run, facts, ok=False)
            raise BoundaryError("isolation_violation", "a builder-side transcript holds examiner content")
        # 2. the sweep. The canary is random and exists only in the examiner's task: a hit ANYWHERE else means examiner content escaped.
        rec_path = (self.ev.find_record_by_session(st["session_id"]) or {}).get("path") if st.get("session_id") else None
        since = float(run.get("bridge:handover_mtime") or checks_started)                 # real-clock time the examiner phase began
        notes = os.path.join(os.path.dirname(self.ev.sessions_dir), "side-session-notes")        # the app invites every session to leave notes here
        hits = self._sweep([canary], [self.ev.projects_dir, self.ev.sessions_dir, self.spool.root, self.scratch_root, self.ledger_dir, self.evidence_dir, ws, self.snapshot_root, notes], since)
        hits += [h for h in self._sweep(strings, [self.spool.root, self.scratch_root, self.ledger_dir, self.evidence_dir, notes] + ([rec_path] if rec_path else []), since) if h not in hits]
        facts["scrub"].update({"sweep_hits": len(hits), "record_summary_hits": len([h for h in hits if h.startswith(self.ev.sessions_dir)]),
                               "scratch_deleted": not os.path.exists(self.scratch_root) or not any(n.startswith("checks-") for n in os.listdir(self.scratch_root))})
        if hits or not gone:
            for h in hits:                                  # a leak copy under the app's transcripts or the shared notes folder is removed; the run is refused either way
                if (h.startswith(self.ev.projects_dir) or h.startswith(notes)) and h != path:
                    self._remove(h)
            run.set("bridge:scrub", facts)
            self._write_evidence(run, facts, ok=False)
            raise BoundaryError("scrub_failed", f"{len(hits)} file(s) still hold examiner content" if hits else "the examiner transcript could not be removed")
        # 3. the examiner-phase orchestrator's own transcript: it must not have read the examiner's content or any protected location
        b = run.get("bridge:B") or {}
        viol = bridge_verify.orchestrator_scan(self.ev, b.get("session"), {"paths": [self.ledger_dir, self.evidence_dir, self.snapshot_root, ws],
                                                                           "session_ids": [x for x in (st.get("session_id"), st.get("cli_session_id")) if x]})
        facts["orchestrator_B_scan"] = {"violations": len(viol)}
        if viol:
            run.set("bridge:scrub", facts)
            self._write_evidence(run, facts, ok=False)
            raise BoundaryError(viol[0]["code"], viol[0]["detail"])
        run.set("bridge:scrub", facts)
        self._write_evidence(run, facts, ok=True)
        run.set("bridge:scrub_ok", True)                    # evaluate and release require this record; a restart that skips the scrub can never reach them
        return facts

    # ---- evidence ---------------------------------------------------------------------------------------------------------
    def _write_evidence(self, run, scrub_facts, ok: bool) -> str:
        fr = run.get("bridge:freeze_facts") or {}
        a, b = run.get("bridge:A") or {}, run.get("bridge:B") or {}
        created = (scrub_facts.get("checks") or {}).get("record_created_at")
        frozen = (run.get("step:freeze") or {}).get("at")
        builders_end = max([x for x in (fr.get("builder_last_activity"), frozen) if x is not None] or [0])
        inv_ok = {"builders_ended_before_checks_created": created is not None and builders_end < created,
                  "orchestrator_A_idle_before_checks_created": created is not None and a.get("last_activity") is not None and a["last_activity"] < created,
                  "no_checks_content_before_freeze": bool(fr.get("no_checks_artifacts")) and created is not None and frozen is not None and frozen < created}
        creds = self.exposure() if self.exposure else {"scanner": "not run"}
        extra_open = [] if b.get("lineage_known") else ["the examiner-phase orchestrator's lineage could not be read from the app's record: that it is not a child of the builder-side orchestrator is UNVERIFIED"]
        verdict = _verdict(inv_ok, ok, creds, extra_open)
        doc = {"run": run.id, "order": run.order, "frozen": {"at": frozen, "tree_digest": (run.get("step:freeze") or {}).get("tree_digest")},
               "quiescence": fr.get("quiescence"), "builder_invocations": fr.get("invocations"), "checks": scrub_facts.get("checks"), "scrub": scrub_facts.get("scrub"),
               "builder_scan": scrub_facts.get("builder_scan"), "residue": run.get("bridge:residue"),
               "orchestrators": {"A": {**(fr.get("orchestrator_A") or {}), "shutdown_at": a.get("shutdown_at")},
                                 "B": {"session_id": b.get("session"), "created_at": b.get("created_at"), "parent_is_A": b.get("parent_is_A", "unknown"),
                                       "lineage_known": b.get("lineage_known", False)}},
               "credentials": creds, "confidentiality": verdict["confidentiality"], "open_channels": verdict["open_channels"], "invariants": inv_ok,
               "claim": verdict["claim"]}
        d = os.path.join(self.evidence_dir, "isolation")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{run.id}.json")
        with open(path, "w") as fh:
            json.dump(doc, fh, indent=1, default=str)
        return path


def _verdict(invariants: dict, scrub_ok: bool, creds: dict, extra_open=()) -> dict:
    from harness import bridge_exposure
    return bridge_exposure.verdict(invariants, scrub_ok, creds, extra_open=tuple(extra_open))
