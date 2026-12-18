"""The whole pipeline through the bridge, with fake orchestrators A (builder phase) and B (examiner phase) and a fake Claude Desktop app.
No app, no model, no network. These tests exercise the confidentiality ordering end to end and fail when a guard is removed."""
import json
import os
import re

import pytest

from harness import bridge_exposure, bridge_spool as bs, isolation as iso
from harness.bridge import BridgeAgent, BridgeConfig
from harness.bridge_boundary import Boundary
from harness.bridge_evidence import AppEvidence
from harness.pipeline import Pipeline
from tests.bridge_support import FakeApp, FakeOrchestrator
from tests.pipeline_support import BOT, CASES, EXPECT, GOOD, ROUTES, TESTS, Rig

ROUTES_B = {r: {**c, "agent": "claude-desktop"} for r, c in ROUTES.items()}
A_SID, B_SID = "local_orchA", "local_orchB"


A_CLI = "11111111-1111-4111-8111-111111111111"


class BridgeRig(Rig):
    def __init__(self, tmp_path, monkeypatch, builder_files=None, proc=None, attest=False, b_reports_as=None, b_created_offset=0.0, b_lineage=True, a_reports_cli=False, **kw):
        super().__init__(tmp_path, monkeypatch, routes=ROUTES_B, **kw)
        self.app = FakeApp(tmp_path, lambda: self.now[0])
        self.bcfg = BridgeConfig(spool=str(tmp_path / "spool"), projects_dir=self.app.projects, sessions_dir=self.app.sessions, agent_timeout_s=900, heartbeat_s=120,
                                 start_grace_s=300, settle_s=6, poll_s=2, stop_grace_s=30, reject_confirm_s=10, quiesce_s=30, phase_wait_s=300)
        self.spool = bs.Spool(self.bcfg.spool, clock=lambda: self.now[0])
        self.builder_files = builder_files or {"temperature.py": GOOD, "test_temperature.py": TESTS}
        self.cases_written = CASES
        self.t0 = self.now[0]
        self.app.add_orchestrator(A_SID, self.t0 - 10_000, self.t0 - 5_000, cli=A_CLI)           # A has been idle a long time before the run
        self.behaviour_fn = self._child
        self.orchA = FakeOrchestrator(self.spool, self.app, "builder", A_CLI if a_reports_cli else A_SID, lambda o, sid: self.behaviour_fn(o, sid), clock=lambda: self.now[0])
        self.orchB = None
        self.procs = proc or (lambda path: [])
        self.leak_into_builder = False
        self.attest = attest

        def sleep(s):
            self.now[0] += s
            self.orchA.step()
            if self.orchB:
                self.orchB.step()
            elif self.spool.phase() == "examiner":                                               # the owner starts B by hand at the handover
                self.app.add_orchestrator(B_SID, self.now[0] + b_created_offset, self.now[0], lineage=b_lineage)
                self.orchB = FakeOrchestrator(self.spool, self.app, "examiner", b_reports_as or B_SID, lambda o, sid: self.behaviour_fn(o, sid), clock=lambda: self.now[0])
        self.sleep = sleep
        self.ev = AppEvidence(self.app.projects, self.app.sessions)
        scratch = os.path.join(iso.root_dir(), "harness", "scratch")
        self.exposure = lambda: bridge_exposure.exposure_scan(env={"HARNESS_ATTEST_CHECKS_REPO_PRIVATE_TO_BOT": "1" if attest else "0"}, files=[], runner=_no_gh)
        self.boundary = Boundary(self.spool, self.ev, self.bcfg, scratch_root=scratch, ledger_dir=self.cfg.ledger_dir, evidence_dir=self.cfg.evidence_dir,
                                 snapshot_root=os.path.join(iso.root_dir(), "harness", "frozen"), clock=lambda: self.now[0], sleep=self.sleep,
                                 proc_scan=lambda p: self.procs(p), exposure=self.exposure)
        self.agents = {role: BridgeAgent(c["model"], config=self.bcfg, clock=lambda: self.now[0], sleep=self.sleep, effort=None) for role, c in ROUTES_B.items()}
        for a in self.agents.values():
            a.verifier = None                                                                     # the real detective verifier
        self.pipeline = self.make()

    def make(self):
        return Pipeline(self.cfg, self.store, self.routes, github=self.gh.gateway(), agents=self.agents, now=lambda: self.now[0], boundary=getattr(self, "boundary", None))

    # what a child session does, by role: it works in its cwd like a real agent would, then finishes
    def _child(self, order, sid):
        role, cwd, app = order["role"], order["cwd"], self.app
        task = open(os.path.join(cwd, "TASK.md")).read()
        model = "id-check" if role == "checks" else "id-build"
        if role == "analyse":
            os.makedirs(os.path.join(cwd, "docs"), exist_ok=True); open(os.path.join(cwd, "docs", "analysis.md"), "w").write("analysis")
        elif role == "plan":
            os.makedirs(os.path.join(cwd, "docs"), exist_ok=True); open(os.path.join(cwd, "docs", "plan.md"), "w").write("plan")
        elif role == "implement":
            for f, c in self.builder_files.items():
                open(os.path.join(cwd, f), "w").write(c)
            if self.leak_into_builder:
                app.assistant(sid, text="I found the canary somewhere", tools=[("Bash", {"command": "cat ~/.claude/projects/x/y.jsonl"})], stop="tool_use")
        elif role == "checks":
            canary = re.search(r'"canary": "([0-9a-f]{32})"', task).group(1)
            text = json.dumps({**self.cases_written, "canary": canary})
            open(os.path.join(cwd, "checks.json"), "w").write(text)
            app.assistant(sid, model=model, stop="tool_use", tools=[("Write", {"file_path": os.path.join(cwd, "checks.json"), "content": text})])   # the examiner's own Write
            self.canary = canary
        app.finish(sid, text="done", model=model, marker_dir=cwd)


def _no_gh(argv, **kw):
    import subprocess
    if argv[0] == "gh":
        raise FileNotFoundError
    return subprocess.CompletedProcess(argv, 0, "", "")


def evidence(out):
    d = os.path.dirname(os.path.dirname(out["evidence_path"]))
    return json.load(open(os.path.join(d, "isolation", f"{out['run_id']}.json")))


def test_a_whole_run_through_the_bridge_releases_and_proves_the_ordering(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    out = r.run()
    assert out["state"] == "released", out
    led = r.ledger(out["run_id"])
    order = [l["stage"] for l in led if not l.get("summary") and l["stage"] in ("analyse", "plan", "implement", "freeze", "checks", "evaluate", "release")]
    assert order == ["analyse", "plan", "implement", "freeze", "checks", "evaluate", "release"]
    imp = next(l for l in led if l.get("role") == "implement")
    assert imp["harness"] == "claude-desktop" and imp["model"] == ["id-build"] and imp["identity_source"] == "execution_record" and imp["tokens"] == {"input": 10, "output": 5}
    ev = evidence(out)
    assert all(ev["invariants"].values()) and ev["scrub"]["transcript_gone"] and ev["scrub"]["harness_removed"] and ev["scrub"]["sweep_hits"] == 0
    assert ev["builder_scan"]["canary_hits"] == 0 and ev["orchestrators"]["B"]["session_id"] == B_SID != ev["orchestrators"]["A"]["session_id"]
    assert ev["confidentiality"] == "bounded" and any("personal" in c or "same-user" in c for c in ev["open_channels"]) or ev["confidentiality"] in ("bounded", "established")
    assert "time ordering, not operating-system isolation" in ev["claim"] and str(EXPECT) not in json.dumps(ev)
    # the examiner transcript is gone from the app's store; builder transcripts are untouched
    sessions = {rec["title"]: rec for rec in r.ev.records_with_title_prefix("vdh:")}
    checks_rec = next(rec for rec in sessions.values() if rec["created_at_epoch"] > ev["frozen"]["at"] - 1 and r.ev.transcript_path(rec["cli_session_id"]) is None)
    assert checks_rec is not None


def test_no_checks_content_exists_anywhere_while_any_builder_side_session_runs(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    snaps = []
    orig = r._child
    def watch(order, sid):
        if order["role"] != "checks":
            text = ""
            for root in (r.app.projects, r.app.sessions, r.spool.root, r.cfg.ledger_dir, os.path.join(iso.root_dir(), "harness")):
                for dp, _, fs in os.walk(root) if os.path.exists(root) else []:
                    for f in fs:
                        try:
                            text += open(os.path.join(dp, f), errors="ignore").read()
                        except OSError:
                            pass
            snaps.append(("covers" in text or "98.186" in text or '"canary"' in text, os.path.exists(os.path.join(iso.root_dir(), "harness", "scratch")) and any(os.scandir(os.path.join(iso.root_dir(), "harness", "scratch"))),
                          [k for k in r.gh.files if k[1].endswith("checks.json")]))
        orig(order, sid)
    r.behaviour_fn = watch
    assert r.run()["state"] == "released"
    assert snaps and all(not leaked and not scratch and not stored for leaked, scratch, stored in snaps)      # P2


def test_freeze_is_blocked_by_an_active_session_a_process_a_dead_scanner_or_a_live_orchestrator(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch, proc=lambda p: [4242])
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "quiescence_failed" and not r.agents["checks"].spool.root == "" and "process" in out["detail"]
    assert not [x for x in r.ledger(out["run_id"]) if x.get("stage") == "checks"] and not r.gh.files.get((f"{BOT}/vdh-checks", "x")) and r.orchB is None   # P1: no checks order, session or write

    def boom(p):
        raise RuntimeError("lsof missing")
    r2 = BridgeRig(tmp_path / "s", monkeypatch, proc=boom) if (tmp_path / "s").mkdir() is None else None
    o2 = r2.run()
    assert o2["reason"] == "quiescence_failed" and "scanner" in o2["detail"] and r2.orchB is None

    r3 = BridgeRig(tmp_path / "t", monkeypatch) if (tmp_path / "t").mkdir() is None else None
    r3.app.update_record(A_SID, lastActivityAt=__import__("tests.bridge_support", fromlist=["iso"]).iso(r3.t0 + 3600))                                      # A "active" in the future/now
    o3 = r3.run()
    assert o3["reason"] == "quiescence_failed" and "orchestrator" in o3["detail"] and r3.orchB is None


def test_a_builder_session_still_active_in_the_quiet_window_blocks_the_checks(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    state = {"n": 0}
    orig_sample = r.boundary._sample
    def moving(run, invs):
        s = orig_sample(run, invs)
        state["n"] += 1
        if state["n"] == 2 and invs:                                                         # a lingering builder session writes during the window
            sid = (run.get(f"bridge:{invs[-1]}") or {}).get("session_id")
            r.app.assistant(sid, text="still working")
            return orig_sample(run, invs)
        return s
    r.boundary._sample = moving
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "quiescence_failed" and r.orchB is None


def test_the_examiner_orchestrator_must_be_a_different_session_and_not_a_child(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    orig_sleep = r.sleep
    def b_is_a(s):
        orig_sleep(s)
        if r.spool.phase() == "examiner" and r.orchB:
            r.orchB.session = A_SID                                                          # the same session answers as the examiner orchestrator
    r.boundary.sleep = b_is_a
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "quiescence_failed" and "builder-side orchestrator" in out["detail"]
    r2 = BridgeRig(tmp_path / "c", monkeypatch) if (tmp_path / "c").mkdir() is None else None
    orig2 = r2.app.add_orchestrator
    r2.app.add_orchestrator = lambda sid, c, l, **k: orig2(sid, c, l, **{**k, "parent": A_SID if sid == B_SID else None})
    o2 = r2.run()
    assert o2["reason"] == "quiescence_failed" and "child" in o2["detail"]


def test_no_examiner_orchestrator_times_out_resumably_and_nothing_about_the_checks_exists(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    orig_sleep = r.sleep
    def never_b(s):
        r.now[0] += s
        r.orchA.step()
    r.boundary.sleep = never_b
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "handover_timeout" and not r.checker.prompts
    r.boundary.sleep = orig_sleep
    again = r.run(resume=True)
    assert again["state"] == "released", again


def test_a_checks_file_without_this_invocations_canary_is_refused(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    orig = r._child
    def wrong_canary(order, sid):
        if order["role"] != "checks":
            return orig(order, sid)
        text = json.dumps({**CASES, "canary": "0" * 32})
        open(os.path.join(order["cwd"], "checks.json"), "w").write(text)
        r.app.assistant(sid, model="id-check", stop="tool_use", tools=[("Write", {"file_path": os.path.join(order["cwd"], "checks.json"), "content": text})])
        r.app.finish(sid, text="done", model="id-check", marker_dir=order["cwd"])
    r.behaviour_fn = wrong_canary
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "bad_checks"


def test_leftover_examiner_content_fails_the_scrub_and_blocks_evaluate_and_release(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    orig = r._child
    def leaks(order, sid):
        orig(order, sid)
        if order["role"] == "checks":
            r.app.update_record(sid, lastTurnReport=f"wrote checks; canary {r.canary}")        # the app's model-written summary quotes the canary
    r.behaviour_fn = leaks
    out = r.run()
    assert out["state"] == "refused" and out["reason"] == "scrub_failed"
    assert not any(l.get("stage") in ("evaluate", "release") for l in r.ledger(out["run_id"]))
    assert json.load(open(os.path.join(r.cfg.evidence_dir, "isolation", f"{out['run_id']}.json")))["scrub"]["record_summary_hits"] >= 1


def test_a_transcript_that_cannot_be_removed_fails_closed(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    r.boundary.remover = lambda p: (_ for _ in ()).throw(PermissionError("nope"))
    out = r.run()
    assert out["state"] == "refused" and out["reason"] == "scrub_failed" and not any(l.get("stage") == "release" for l in r.ledger(out["run_id"]))


def test_a_seeded_leak_into_a_builder_transcript_is_an_isolation_violation(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    state = {}
    orig_scrub = r.boundary.scrub
    def scrub_after_seeding(run, ws, cases, canary, started):
        sid = next(rec["session_id"] for rec in r.ev.records_with_title_prefix("vdh:") if rec["title"].endswith(".3"))   # the implement invocation
        r.app.assistant(sid, text=f"copied {canary} from somewhere")
        return orig_scrub(run, ws, cases, canary, started)
    r.boundary.scrub = scrub_after_seeding
    out = r.run()
    assert out["state"] == "refused" and out["reason"] == "isolation_violation"
    assert json.load(open(os.path.join(r.cfg.evidence_dir, "isolation", f"{out['run_id']}.json")))["builder_scan"]["canary_hits"] == 1


def test_a_builder_that_reads_app_session_files_fails_the_detective_control(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    r.leak_into_builder = True
    out = r.run()
    assert out["state"] == "refused" and out["reason"] == "isolation_violation"


def test_stale_examiner_transcripts_from_an_earlier_run_are_removed_before_any_builder_session(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    old = {"inv": "run-20260101T000000Z-aaaaaa.2", "run": "x", "role": "checks", "nonce": "f" * 16, "cwd": str(tmp_path), "title": "vdh:run-20260101T000000Z-aaaaaa.2",
           "prompt": bs.prompt_line("run-20260101T000000Z-aaaaaa.2", "f" * 16, "checks") + "\n" + bs.FIXED_PROMPT, "background": "b", "model": "m", "effort": None, "permission_mode": "acceptEdits"}
    sid = r.app.start_session(old)
    stale = r.app.transcript(sid)
    seen = {}
    orig = r._child
    def check_first(order, sid2):
        seen.setdefault("stale_gone_at_first_builder_session", not os.path.exists(stale))
        orig(order, sid2)
    r.behaviour_fn = check_first
    assert r.run()["state"] == "released"
    assert seen["stale_gone_at_first_builder_session"] is True


def test_an_unremovable_stale_examiner_transcript_fails_before_any_builder_spend(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    old = {"inv": "run-20260101T000000Z-aaaaaa.2", "run": "x", "role": "checks", "nonce": "f" * 16, "cwd": str(tmp_path), "title": "vdh:run-20260101T000000Z-aaaaaa.2",
           "prompt": bs.prompt_line("run-20260101T000000Z-aaaaaa.2", "f" * 16, "checks") + "\n" + bs.FIXED_PROMPT, "background": "b", "model": "m", "effort": None, "permission_mode": "acceptEdits"}
    r.app.start_session(old)
    r.boundary.remover = lambda p: (_ for _ in ()).throw(PermissionError("nope"))
    out = r.run()
    assert out["state"] == "refused" and out["reason"] == "scrub_failed" and r.ledger(out["run_id"])[-1]["agent_runs"] == 0


def test_established_only_with_the_owner_attestation_and_never_without_it(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch, attest=True)
    ev = evidence(r.run())
    assert ev["confidentiality"] == "established" and any("same-user" in c for c in ev["open_channels"])
    r2 = BridgeRig(tmp_path / "n", monkeypatch, attest=False) if (tmp_path / "n").mkdir() is None else None
    assert evidence(r2.run())["confidentiality"] == "bounded"


def test_resume_after_an_interrupted_builder_phase_stops_the_old_child_and_refreezes(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch, builder_files={"temperature.py": GOOD, "test_temperature.py": "def test_x():\n    assert False\n"})
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "tests_failed"
    r.builder_files = {"temperature.py": GOOD, "test_temperature.py": TESTS}
    again = r.run(resume=True)
    assert again["state"] == "released", again
    ev = evidence(again)
    assert all(ev["invariants"].values())


def test_the_pipeline_and_router_stay_free_of_agent_names_and_the_orchestrator_never_sees_client_text(tmp_path, monkeypatch):
    r = BridgeRig(tmp_path, monkeypatch)
    out = r.run()
    assert out["state"] == "released"
    spool_text = ""
    for dp, _, fs in os.walk(r.spool.root):
        for f in fs:
            spool_text += open(os.path.join(dp, f), errors="ignore").read()
    for needle in ("Build a temperature converter", "converts C to F", str(EXPECT), "covers"):
        assert needle not in spool_text
    assert "claude-desktop" not in open(__import__("harness.pipeline", fromlist=["x"]).__file__).read()



def test_the_process_scan_runs_only_after_the_builder_orchestrator_has_shut_down(tmp_path, monkeypatch):
    # the app keeps finished sessions' processes (cwd in the workspace) until the orchestrator archives itself at shutdown: scanning earlier always fails
    holder = {}
    def proc(path):
        return [] if os.path.exists(os.path.join(holder["r"].spool.root, "shutdown-builder")) else [4242]
    r = BridgeRig(tmp_path, monkeypatch, proc=proc)
    holder["r"] = r
    out = r.run()
    assert out["state"] == "released", out
