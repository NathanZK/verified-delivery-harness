import json
import os

import pytest

from harness import bridge_spool as bs
from harness.agentbase import AgentError
from harness.bridge import BridgeAgent, BridgeConfig, BridgeError
from tests.bridge_support import FakeApp, FakeOrchestrator

RUN = "run-20261217T120000Z-abc123"


class Rig:
    def __init__(self, tmp_path, role="implement", frozen=False, behaviour=None, orch=True, cfg=None, **agent_kw):
        self.t = [1_800_000_000.0]
        self.clock = lambda: self.t[0]
        self.app = FakeApp(tmp_path, self.clock)
        self.cfg = cfg or BridgeConfig(spool=str(tmp_path / "spool"), projects_dir=self.app.projects, sessions_dir=self.app.sessions, agent_timeout_s=900,
                                       heartbeat_s=120, start_grace_s=300, settle_s=6, poll_s=2, stop_grace_s=30, reject_confirm_s=10)
        self.spool = bs.Spool(self.cfg.spool, clock=self.clock)
        self.orch = FakeOrchestrator(self.spool, self.app, role="examiner" if role == "checks" else "builder", behaviour=behaviour, clock=self.clock) if orch else None
        if role == "checks":
            self.spool.set_phase("examiner")
        self.kv = {}
        self.cwd = str(tmp_path / "ws"); os.makedirs(self.cwd)
        self.ordinal = 1
        self.role, self.frozen = role, frozen
        self.agent = BridgeAgent("haiku", effort="low", config=self.cfg, clock=self.clock, sleep=self._sleep, verifier=agent_kw.pop("verifier", lambda *a: []), **agent_kw)
        self.on_sleep = []

    def _sleep(self, s):
        self.t[0] += s
        for f in self.on_sleep:
            f()
        if self.orch:
            self.orch.step()

    def ctx(self, ordinal=None, deadline=None):
        return {"run_id": RUN, "role": self.role, "stage": self.role, "ordinal": ordinal or self.ordinal, "deadline_epoch": deadline or self.t[0] + 900,
                "frozen": self.frozen, "kv_get": lambda k, d=None: self.kv.get(k, d), "kv_set": self.kv.__setitem__}

    def run(self, prompt="the task text", stop=None, **kw):
        return self.agent.run(prompt, self.cwd, "t", stop=stop, ctx=self.ctx(**kw))

    def state(self, ordinal=1):
        return self.kv[f"bridge:{RUN}.{ordinal}"]["state"]


def test_finished_record_comes_from_the_apps_files_and_the_order_carries_no_client_text(tmp_path):
    seen = {}
    def behaviour(order, sid):
        seen["task"] = open(os.path.join(order["cwd"], "TASK.md")).read()
        seen["order"] = order
        r.app.finish(sid, text="done", marker_dir=order["cwd"])
    r = Rig(tmp_path, behaviour=behaviour)
    rec = r.run(prompt="build the thing; secret rule text")
    assert seen["task"].startswith("build the thing; secret rule text") and "AGENT_DONE" in seen["task"] and "secret rule text" not in json.dumps(seen["order"])
    assert rec["finished"] is True and rec["harness"] == "claude-desktop" and rec["requested_agent"] == "claude-desktop"
    assert rec["models_used"] == ["claude-haiku-5-5"] and rec["identity_source"] == "execution_record" and rec["tokens"] == {"input": 10, "output": 5}
    assert rec["inv"] == f"{RUN}.1" and rec["session_id"].startswith("local_") and rec["cost_usd"] is None and rec["evidence"]["messages"] == 1
    assert not os.path.exists(os.path.join(r.cwd, "TASK.md")) and not os.path.exists(os.path.join(r.cwd, "AGENT_DONE"))
    assert r.state() == "finished"


def test_the_kv_record_is_written_before_the_order_file(tmp_path):
    r = Rig(tmp_path)
    orig = r.agent.spool.write_order
    def check(o):
        assert r.kv[f"bridge:{RUN}.1"]["state"] == "issued"
        return orig(o)
    r.agent.spool.write_order = check
    r.run()


def test_no_model_in_the_transcript_is_unverifiable_and_a_downgrade_is_reported_not_judged(tmp_path):
    r = Rig(tmp_path, behaviour=lambda o, sid: r.app.finish(sid, model="", marker_dir=o["cwd"]))
    rec = r.run()
    assert rec["models_used"] == [] and rec["identity_source"] == "none"
    r2 = Rig(tmp_path / "b", behaviour=lambda o, sid: r2.app.finish(sid, model="claude-sonnet-5-5", marker_dir=o["cwd"])) if (tmp_path / "b").mkdir() is None else None
    assert r2.run()["models_used"] == ["claude-sonnet-5-5"]                     # the pipeline's identity gate refuses it; the adapter only reports


def test_prompt_substitution_is_an_evidence_mismatch(tmp_path):
    def behaviour(order, sid):
        pass
    r = Rig(tmp_path, behaviour=behaviour)
    orig = r.app.start_session
    r.app.start_session = lambda o, **k: orig(dict(o, prompt=o["prompt"].split("\n")[0] + "\nDo something else entirely."))
    with pytest.raises(BridgeError) as e:
        r.run()
    assert e.value.code == "evidence_mismatch" and r.state() == "failed"


@pytest.mark.parametrize("kw", [{"effort": "high"}, {"permission": "bypassPermissions"}])
def test_effort_or_permission_mismatch_is_an_evidence_mismatch(tmp_path, kw):
    r = Rig(tmp_path, behaviour=lambda o, sid: None)
    orig = r.app.start_session
    r.app.start_session = lambda o, **k: orig(o, **kw)
    with pytest.raises(BridgeError) as e:
        r.run()
    assert e.value.code == "evidence_mismatch"


def test_two_sessions_for_one_invocation_is_an_evidence_mismatch(tmp_path):
    r = Rig(tmp_path, behaviour=lambda o, sid: r.app.start_session(o))          # the orchestrator started it twice
    with pytest.raises(BridgeError) as e:
        r.run()
    assert e.value.code == "evidence_mismatch"


def test_no_orchestrator_means_lost_after_the_start_grace(tmp_path):
    r = Rig(tmp_path, orch=False)
    with pytest.raises(BridgeError) as e:
        r.run()
    assert e.value.code == "orchestrator_lost" and r.state() == "lost" and r.t[0] >= 1_800_000_000 + 300


def test_an_unclaimed_order_is_withdrawn_when_the_harness_gives_up(tmp_path):
    r = Rig(tmp_path, orch=False)
    with pytest.raises(BridgeError):
        r.run()
    assert r.spool.poll("builder")["kind"] == "idle"       # a relay that starts late must not launch an agent for the abandoned invocation


def test_orchestrator_that_stops_polling_mid_run_is_lost_not_unfinished(tmp_path):
    def behaviour(order, sid):                                                   # starts the child, then the orchestrator dies
        r.orch.alive = False
    r = Rig(tmp_path, behaviour=behaviour)
    with pytest.raises(BridgeError) as e:
        r.run()
    assert e.value.code == "orchestrator_lost"
    assert any(f.startswith("stop.json") for f in os.listdir(os.path.join(r.spool.root, f"{RUN}.1")))   # a stop order for the known session was left


def test_hung_child_with_a_live_orchestrator_is_unfinished_at_the_deadline(tmp_path):
    r = Rig(tmp_path, behaviour=lambda o, sid: None)
    rec = r.run(deadline=1_800_000_000 + 120)
    assert rec["finished"] is False and rec["timed_out"] and r.state() == "unfinished" and r.t[0] >= 1_800_000_000 + 120
    assert r.t[0] < 1_800_000_000 + 130                                         # it did not wait past the deadline


def test_marker_without_end_turn_and_end_turn_without_marker_are_not_finished(tmp_path):
    def marker_only(order, sid):
        open(os.path.join(order["cwd"], "AGENT_DONE"), "w").write("")
    r = Rig(tmp_path, behaviour=marker_only)
    assert r.run(deadline=1_800_000_000 + 60)["finished"] is False
    r2 = Rig(tmp_path / "b", behaviour=lambda o, sid: r2.app.assistant(sid, stop="end_turn", text="done")) if (tmp_path / "b").mkdir() is None else None
    assert r2.run(deadline=1_800_000_000 + 60)["finished"] is False


def test_a_transcript_still_changing_delays_completion_by_the_settle_window(tmp_path):
    r = Rig(tmp_path, behaviour=lambda o, sid: r.app.finish(sid, marker_dir=o["cwd"]))
    t_start = r.t[0]
    rec = r.run()
    assert rec["finished"] and r.t[0] - t_start >= r.cfg.settle_s


def test_stop_before_any_session_cancels_the_order_and_returns_stopped_at_once(tmp_path):
    r = Rig(tmp_path, orch=False)
    rec = r.run(stop=lambda: "kill_switch")
    assert rec["stopped"] == "kill_switch" and rec["finished"] is False and rec["session_id"] is None
    assert os.path.exists(os.path.join(r.spool.root, f"{RUN}.1", "cancel")) and r.state() == "stopped"
    assert r.spool.poll("builder", session="x")["kind"] == "idle"               # a cancelled order is never delivered


def test_stop_with_a_running_child_writes_a_stop_order_and_returns_after_the_grace(tmp_path):
    flag = {"stop": None}
    r = Rig(tmp_path, behaviour=lambda o, sid: None)
    r.on_sleep.append(lambda: flag.__setitem__("stop", "budget_time") if r.orch.started else None)
    rec = r.run(stop=lambda: flag["stop"])
    assert rec["stopped"] == "budget_time" and r.state() == "stopped" and r.orch.stopped == r.orch.started
    assert r.t[0] >= 1_800_000_000 + r.cfg.stop_grace_s


def test_completion_at_the_instant_of_a_stop_counts_as_finished(tmp_path):
    flag = {"stop": None}
    r = Rig(tmp_path, behaviour=lambda o, sid: (r.app.finish(sid, marker_dir=o["cwd"]), flag.__setitem__("stop", "kill_switch")))
    rec = r.run(stop=lambda: flag["stop"])
    assert rec["finished"] is True and r.state() == "finished"


def test_a_rejected_start_is_confirmed_before_it_counts(tmp_path):
    def reject(order, sid):
        pass
    r = Rig(tmp_path, orch=False)
    state = {"acked": False}
    def orch_step():
        o = r.spool.poll("builder", session="local_o", sleep=lambda s: None)
        if o.get("kind") == "start":
            r.spool.ack(o["inv"], "rejected", o["sha256"], detail="refused")
    r.on_sleep.append(orch_step)
    with pytest.raises(BridgeError) as e:
        r.run()
    assert e.value.code == "orchestrator_rejected" and r.t[0] >= 1_800_000_000 + r.cfg.reject_confirm_s


def test_a_rejected_ack_followed_by_real_evidence_is_still_a_started_session(tmp_path):
    r = Rig(tmp_path, behaviour=lambda o, sid: (r.app.finish(sid, marker_dir=o["cwd"]), r.spool.ack(o["inv"], "rejected", o["sha256"])))
    assert r.run()["finished"] is True                                           # evidence wins over a bare acknowledgement


def test_checks_invocations_need_the_freeze_record(tmp_path):
    r = Rig(tmp_path, role="checks", frozen=False)
    with pytest.raises(BridgeError) as e:
        r.run()
    assert e.value.code == "quiescence_failed" and not [n for n in os.listdir(r.spool.root) if n.startswith("run-")]       # nothing was ordered
    r2 = Rig(tmp_path / "b", role="checks", frozen=True, behaviour=lambda o, sid: r2.app.finish(sid, marker_dir=o["cwd"])) if (tmp_path / "b").mkdir() is None else None
    assert r2.run()["finished"] is True


def test_resume_closes_earlier_invocations_and_never_adopts_them(tmp_path):
    r = Rig(tmp_path, orch=False)
    inv1 = f"{RUN}.1"
    r.kv[f"bridge:{inv1}"] = {"state": "started", "session_id": "local_old", "phase": "builder", "role": "implement"}
    r.kv["bridge:index"] = [inv1]
    o = r.spool.make_order(inv=inv1, run=RUN, role="implement", nonce="x" * 16, cwd=r.cwd, model="haiku", effort="low", permission_mode="acceptEdits", deadline_epoch=r.t[0] + 900)
    r.spool.write_order(o)
    r.orch = FakeOrchestrator(r.spool, r.app, behaviour=lambda o, sid: r.app.finish(sid, marker_dir=o["cwd"]))
    rec = r.run(ordinal=2)
    assert rec["inv"] == f"{RUN}.2" and rec["finished"]
    assert r.kv[f"bridge:{inv1}"]["state"] == "lost" and r.kv[f"bridge:{inv1}"]["closed"] == "resume"
    assert r.kv["bridge:index"] == [inv1, f"{RUN}.2"]
    assert os.path.exists(os.path.join(r.spool.root, inv1, "stop.json"))        # the old child is told to stop, not adopted


def test_a_verifier_violation_fails_the_invocation_with_its_code(tmp_path):
    r = Rig(tmp_path, behaviour=lambda o, sid: r.app.finish(sid, marker_dir=o["cwd"]), verifier=lambda *a: [{"code": "isolation_violation", "detail": "x"}])
    with pytest.raises(BridgeError) as e:
        r.run()
    assert e.value.code == "isolation_violation" and r.state() == "failed"


def test_costly_models_and_a_missing_context_are_refused_before_anything_is_written(tmp_path):
    r = Rig(tmp_path)
    r.agent.model = "claude-opus-4-5"
    with pytest.raises(AgentError, match="costly_model_blocked"):
        r.run()
    assert not os.listdir(r.spool.root)
    r.agent.model = "haiku"
    with pytest.raises(BridgeError):
        r.agent.run("x", r.cwd, "t", ctx=None)


def test_the_deadline_is_the_smaller_of_the_agent_timeout_and_the_run_budget(tmp_path):
    r = Rig(tmp_path, behaviour=lambda o, sid: r.app.finish(sid, marker_dir=o["cwd"]))
    r.run(deadline=r.t[0] + 100)
    o = json.load(open(os.path.join(r.spool.root, f"{RUN}.1", "order.json")))
    assert o["deadline_epoch"] == 1_800_000_000 + 100
    r2 = Rig(tmp_path / "b", behaviour=lambda o, sid: r2.app.finish(sid, marker_dir=o["cwd"])) if (tmp_path / "b").mkdir() is None else None
    r2.run(deadline=r2.t[0] + 99999)
    o2 = json.load(open(os.path.join(r2.spool.root, f"{RUN}.1", "order.json")))
    assert o2["deadline_epoch"] == 1_800_000_000 + 900
