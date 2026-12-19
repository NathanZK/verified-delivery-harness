"""Deployment, traffic and change-while-live (#21): through Core, with a fake pipeline that releases a real directory holding a real app.py
(standing in for built code), real app processes, and the in-memory world. No agent, no network."""
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

from harness.build import read_files
from harness.core import Core
from harness.credentials import is_secret_name
from harness.pipeline import tree_digest
from harness.product import ProductError, validate_product
from harness.store import Store, scope
from tests.support import CHANGE, ChargeProduct
from tests.test_core_lifecycle import Env
from tests.test_pipeline_core import completes

APP = '''
import os, time
V = "@V@"
def handle(msg, world):
    if msg["op"] == "event":
        return {"handled": msg["type"] == "charge.settled"}
    p = msg["payload"]
    if p.get("env"):
        return {"status": "handled", "summary": ",".join(sorted(os.environ))}
    if p.get("die"):
        os._exit(1)
    time.sleep(p.get("sleep", 0))
    while p.get("wait") and not os.path.exists(p["wait"]):      # blocks until the test says so: the delivery is in flight for as long as the test wants
        time.sleep(0.02)
    if p.get("charge"):
        args = {"account": "a1", "amount": 100}
        if p.get("key"):
            args["idempotency_key"] = p["key"]
        try:
            world.call("ledger_charge", args)
        except Exception as e:
            if not p.get("retry"):
                return {"status": "rejected", "summary": str(e)}
            world.call("ledger_charge", args)           # the same key: the world must not charge twice
    return {"status": "handled", "summary": V + ":" + msg["request_id"]}
'''
BROKEN = "raise RuntimeError('does not start')\n"


class AppProduct(ChargeProduct):
    app = "app:handle"

    def rules(self, brief, findings):
        return {"r1": "charges once"}


class Pipe:
    """Releases the snapshot registered for the run key; records what it was asked."""
    def __init__(self):
        self.out, self.specs = {}, []

    def run(self, spec, run_id=None, resume=False):
        self.specs.append(spec)
        return {"state": "released", "reason": "", "release": self.out[spec["run_key"]]}


def snap(tmp_path, name, src):
    d = tmp_path / name
    d.mkdir()
    (d / "app.py").write_text(src.replace("@V@", name) if "@V@" in src else src)
    return {"commit": name[-1] * 40, "repo_url": "https://github.com/bot/p", "snapshot": str(d), "tree_digest": tree_digest(read_files(str(d)))}


@pytest.fixture
def rig(tmp_path):
    e = Env(tmp_path)
    e.pipe = Pipe()
    e.pipe.out["run1"] = snap(tmp_path, "v1", APP)
    e.cores = []
    e.boot = lambda store=None: e.cores.append(Core(e.cfg, store or Store(e.cfg.db_path), AppProduct(), world_factory=e._factory,
                                                    commit_fn=lambda: "abc1234", pipeline=e.pipe)) or e.cores[-1]
    e.core = e.boot(e.store)
    e.d = lambda rid, payload=None, vnow="2025-12-14T09:00:00Z": e.core.deliver(
        {"request_id": rid, "product_id": "P-run1", "kind": "work.created", "virtual_now": vnow, "payload": payload or {}})
    yield e
    for c in e.cores:
        c.deploy.stop_all()


def lines(e):
    p = os.path.join(e.cfg.evidence_dir, "deliveries", "run1.jsonl")
    return [json.loads(x) for x in open(p)] if os.path.exists(p) else []


def test_a_released_version_is_started_checked_recorded_and_survives_a_restart(rig):
    e = rig
    seen = []
    e.fw.on_factory = lambda tool, a: seen.append((tool, e.core.deploy.live("run1") is not None))
    e.live()
    assert ("mark_build_complete", True) in seen                       # built is reported only once it runs
    rel = e.calls("mark_build_complete")[0][2]["release"]
    assert rel["commit_sha"] == "1" * 40 and "serves the deliveries" in rel["notes"] and rel["version"] == "1.0.0"
    rec = e.store.kv_get("live:run1")
    assert rec["version"] == "1.0.0" and rec["commit"] == "1" * 40 and rec["entry"] == "app:handle" and os.path.isdir(rec["snapshot"])
    out = e.d("d1")
    assert (out["status"], out["summary"], out["served_by_version"]) == ("handled", "v1:d1", "1.0.0")
    assert lines(e)[0]["served_by_version"] == "1.0.0" and lines(e)[0]["commit"] == "1" * 40
    e.core.deploy.stop_all()                                          # the process dies with the old worker
    e.core = e.boot(Store(e.cfg.db_path))                             # a restart on the same database file
    assert e.core.deploy.live("run1").commit == "1" * 40
    assert e.d("d2")["summary"] == "v1:d2" and e.d("d2")["served_by_version"] == "1.0.0"


def test_an_app_that_fails_its_health_check_is_never_switched_live(rig, tmp_path):
    e = rig
    e.live()
    e.pipe.out["run1:c1"] = snap(tmp_path, "v2", BROKEN)
    e.order("c1", "run1", kind="change", product_id="P-run1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    st = e.wait("c1", "failed")
    assert "health" in st["note"] and e.calls("report_change_live") == []
    assert e.core.deploy.live("run1").label == "1.0.0" and e.d("d1")["summary"] == "v1:d1"
    spec = e.pipe.specs[-1]
    assert spec["run_key"] == "run1:c1" and spec["brief"].startswith("charge desk") and "Change order:\n" + CHANGE in spec["brief"] and spec["rules"] == {"r1": "charges once"}


def test_a_duplicate_request_returns_the_first_answer_and_the_app_sees_it_once(rig):
    e = rig
    e.live()
    a = e.d("d1", {"charge": True, "key": "k1"})
    b = e.d("d1", {"charge": True, "key": "k1"})
    assert a == b and len(e.fw.effects_of("ledger_charge")) == 1
    assert [x["disposition"] for x in lines(e)] == ["served", "repeat"]          # both answers were given, so both are recorded


def test_change_over_with_deliveries_in_flight_drops_and_duplicates_nothing(rig, tmp_path):
    e = rig
    e.live()
    e.pipe.out["run1:c1"] = snap(tmp_path, "v2", APP)
    old, gate = e.core.deploy.live("run1"), str(tmp_path / "gate")
    e.fw.fail["ledger_charge"] = ["503", "lost"]                     # injected while the switch is happening
    early, ids = {}, [f"e{i}" for i in range(6)]
    ts = [threading.Thread(target=lambda r=r: early.__setitem__(r, e.d(r, {"wait": gate, "charge": True, "key": "k" + r, "retry": True}))) for r in ids]
    [t.start() for t in ts]
    end = time.time() + 10
    while old.refs < 6 and time.time() < end:
        time.sleep(0.02)
    e.order("c1", "run1", kind="change", product_id="P-run1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    while e.core.deploy.live("run1").label != "1.1.0" and time.time() < end:
        time.sleep(0.02)
    assert e.core.deploy.live("run1").label == "1.1.0"
    assert old.refs == 6 and not old.stopped.is_set()                 # the old version holds every in-flight delivery at the moment of the switch
    late = e.d("l1")
    open(gate, "w").close()                                           # only now may the old version answer
    [t.join(10) for t in ts]
    assert all(early[r]["status"] == "handled" and early[r]["summary"] == f"v1:{r}" and early[r]["served_by_version"] == "1.0.0" for r in ids)
    assert late["summary"] == "v2:l1" and late["served_by_version"] == "1.1.0"
    assert old.stopped.wait(10) and old.proc.poll() is not None
    e.wait("c1", "live")
    rep = e.calls("report_change_live")[0][2]
    assert rep["version"] == "1.1.0" and rep["commit_sha"] == "2" * 40
    ls = lines(e)
    assert sorted(x["request_id"] for x in ls) == sorted(ids + ["l1"])
    assert {x["request_id"]: x["served_by_version"] for x in ls}["l1"] == "1.1.0"
    assert sorted(x[1] for x in e.fw.effects_of("ledger_charge")) == sorted(scope("run1", "k" + r) for r in ids)      # each charged once, 503 and lost included


def test_a_failed_report_rolls_traffic_back_and_retires_the_new_version(rig, tmp_path):
    e = rig
    e.live()
    e.pipe.out["run1:c1"] = snap(tmp_path, "v2", APP)
    e.fw.fail["report_change_live"] = ["refuse"] * 30
    e.order("c1", "run1", kind="change", product_id="P-run1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    e.wait("c1", "failed")
    assert e.core.deploy.live("run1").label == "1.0.0" and e.d("d1")["summary"] == "v1:d1"
    assert e.fw.effects_of("report_change_live") == [] and e.store.kv_get("live:run1")["version"] == "1.0.0"
    new = [h for h in e.core.deploy._all if h.label == "1.1.0"][0]
    assert new.stopped.wait(10)


def test_a_restart_after_a_completed_change_restores_the_new_version(rig, tmp_path):
    e = rig
    e.live()
    e.pipe.out["run1:c1"] = snap(tmp_path, "v2", APP)
    e.order("c1", "run1", kind="change", product_id="P-run1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    e.wait("c1", "live")
    e.core.deploy.stop_all()
    e.core = e.boot(Store(e.cfg.db_path))
    assert e.core.deploy.live("run1").label == "1.1.0" and e.d("d2")["summary"] == "v2:d2"


def test_a_restart_after_the_switch_but_before_the_report_never_stops_the_live_version(rig, tmp_path):
    e = rig
    e.live()
    snap2 = e.pipe.out["run1:c1"] = snap(tmp_path, "v2", APP)
    e.store.create_order("c1", "run1", "change", {"request_text": CHANGE, "virtual_now": "2025-12-14T10:00:00Z", "product_id": "P-run1"})
    e.store.set_order_state("c1", "deploying", stage="change", run_id="run1")
    e.core.deploy.deploy_release("run1", snap2["commit"], snap2["snapshot"], "app:handle", lambda n: e.core.product.version_label(str(n)), snap2["tree_digest"])
    e.core.deploy.stop_all()                                          # the worker dies after the switch, before the report
    e.fw.fail["report_change_live"] = ["refuse"] * 30
    e.core = e.boot(Store(e.cfg.db_path))
    e.wait("c1", "failed")
    live = e.core.deploy.live("run1")
    assert live.label == "1.1.0" and live.alive and e.d("d1")["summary"] == "v2:d1"


def test_a_change_order_that_was_mid_build_is_resumed_after_a_restart(rig, tmp_path):
    e = rig
    e.live()
    e.pipe.out["run1:c1"] = snap(tmp_path, "v2", APP)
    e.store.create_order("c1", "run1", "change", {"request_text": CHANGE, "virtual_now": "2025-12-14T10:00:00Z", "product_id": "P-run1"})
    e.store.set_order_state("c1", "building", stage="pipeline", run_id="run1")
    e.core.deploy.stop_all()
    e.core = e.boot(Store(e.cfg.db_path))
    assert e.wait("c1", "live")["release"] == "1.1.0" and e.d("d1")["summary"] == "v2:d1"


def test_two_change_orders_in_a_row_build_on_each_other(rig, tmp_path):
    e = rig
    e.live()
    e.pipe.out["run1:c1"] = snap(tmp_path, "v2", APP)
    e.pipe.out["run1:c2"] = snap(tmp_path, "v3", APP)
    two = "Switch to version two: and then also this."
    e.order("c1", "run1", kind="change", product_id="P-run1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    e.wait("c1", "live")
    e.order("c2", "run1", kind="change", product_id="P-run1", request_text=two, virtual_now="2025-12-14T11:00:00Z")
    assert e.wait("c2", "live")["release"] == "3"
    brief = e.pipe.specs[-1]["brief"]
    assert brief.startswith("charge desk") and brief.index(CHANGE) < brief.index(two) and e.d("d1")["served_by_version"] == "3"


def test_a_live_app_that_dies_defers_the_delivery_and_is_started_again(rig):
    e = rig
    e.live()
    t0 = time.time()
    assert e.d("x", {"die": True})["status"] == "deferred" and time.time() - t0 < 4
    out = e.d("y")                                                    # the dead process is replaced from the recorded live version
    assert (out["status"], out["summary"]) == ("handled", "v1:y")
    p = e.core.deploy.live("run1").proc; p.kill(); p.wait()
    assert e.d("z")["summary"] == "v1:z"


def test_a_snapshot_that_does_not_match_its_digest_is_never_run(rig):
    e = rig
    e.pipe.out["run1"]["tree_digest"] = "0" * 64
    e.order("o1", "run1")
    assert "digest" in e.wait("o1", "failed")["note"] and e.core.deploy.live("run1") is None


def test_a_learning_release_still_refuses_a_snapshot_that_does_not_match_its_digest(rig):
    e = rig
    e.pipe.cfg = SimpleNamespace(learning_release=True)
    e.pipe.out["run1"]["tree_digest"] = "0" * 64
    e.order("o1", "run1")
    assert "digest" in e.wait("o1", "failed")["note"] and not completes(e)


@pytest.mark.parametrize("mode", [None, "503", "lost"])
def test_world_calls_from_the_app_keep_their_idempotency_key_and_exactly_once(rig, mode):
    e = rig
    e.live()
    no_key = e.d("n1", {"charge": True})
    assert no_key["status"] == "rejected" and "idempotency_key" in no_key["summary"] and e.fw.effects_of("ledger_charge") == []
    if mode:
        e.fw.fail["ledger_charge"] = [mode]
    out = e.d("k1", {"charge": True, "key": "ck1", "retry": True})
    assert out["status"] == "handled"
    eff = e.fw.effects_of("ledger_charge")
    assert len(eff) == 1 and eff[0][1] == scope("run1", "ck1")
    assert e.store.get_step(scope("run1", "ck1"))["state"] == "DONE"          # recorded before the call, settled after


def test_the_app_environment_holds_no_secret(rig, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken-value-1234"); monkeypatch.setenv("SOME_API_KEY", "key-value-1234")
    e = rig
    e.live()
    names = e.d("env", {"env": True})["summary"].split(",")
    assert not [n for n in names if is_secret_name(n)] and "GITHUB_TOKEN" not in names and "SOME_API_KEY" not in names
    assert {"PATH", "HOME", "TMPDIR"} <= set(names)


def test_world_webhooks_go_to_the_live_version(rig):
    e = rig
    e.live()
    e.core.accept_webhook("m1", "run1", json.dumps({"type": "charge.settled", "data": {}}))
    e.core.accept_webhook("m2", "run1", json.dumps({"type": "other", "data": {}}))
    end = time.time() + 5
    while len(e.store.query("SELECT 1 FROM webhook_events WHERE processed=1")) < 2 and time.time() < end:
        time.sleep(0.03)
    assert [d["type"] for d in e.store.diags("webhook.unknown_type")] == ["other"]


def test_app_entry_must_look_like_module_function():
    class P(ChargeProduct):
        app = "no colon"
    with pytest.raises(ProductError):
        validate_product(P())
    validate_product(AppProduct())


def test_repeating_a_request_never_charges_twice_even_if_the_app_changes_its_key(rig):
    """Release-critical: no duplicate refunds or credits. The harness answers an already answered request itself, so the built code is not run again. A
    crash between the charge and the answer, or the same action under a new id, rests on the app's own key."""
    e = rig
    e.live()
    first = e.d("k1", {"charge": True, "key": "ck1"})
    assert e.d("k1", {"charge": True, "key": "another"}) == first and len(e.fw.effects_of("ledger_charge")) == 1
    e.core.deploy.stop_all()
    e.core = e.boot(Store(e.cfg.db_path))                                     # and after a restart
    assert e.d("k1", {"charge": True, "key": "a-third"}) == first
    assert e.d("k2", {"charge": True, "key": "ck1"})["status"] == "handled"   # the same action under a new request id: the app's own key holds it
    assert len(e.fw.effects_of("ledger_charge")) == 1


def test_a_delivery_with_no_live_application_says_so_and_promises_nothing(rig):
    e = rig
    e.live()
    e.core.deploy.stop_all()
    e.core.deploy._live.clear()
    a = e.d("d1", {"charge": True, "key": "k1"})
    assert a["status"] == "deferred" and a["served_by_version"] == ""
    assert a["summary"] == "No live application answered this request; nothing is queued."
    assert e.d("d1", {"charge": True, "key": "k1"}) == a and e.fw.effects_of("ledger_charge") == []


def test_a_live_application_that_fails_mid_delivery_never_claims_nothing_changed(rig):
    e = rig
    e.live()
    out = e.d("x", {"die": True})
    assert out["summary"] == "The live application did not finish this request; it may be partly done. Nothing is queued."
