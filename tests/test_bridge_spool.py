import io
import json
import os
import stat

import pytest

from harness import bridge_spool as bs
from harness.bridge_spool import Spool, SpoolError, canonical_sha

INV = "run-20261217T120000Z-abc123.3"


def order(sp, inv=INV, role="implement", deadline=2_000_000_000.0, **kw):
    o = sp.make_order(inv=inv, run="run-20261217T120000Z-abc123", role=role, nonce="n" * 16, cwd="/w", model="haiku", effort="low",
                      permission_mode="acceptEdits", deadline_epoch=deadline, **kw)
    sp.write_order(o)
    return o


@pytest.fixture
def sp(tmp_path):
    t = [1_800_000_000.0]
    s = Spool(str(tmp_path / "spool"), clock=lambda: t[0])
    s.t = t
    return s


@pytest.mark.parametrize("bad", ["../x", "run-1", "run-20261217T120000Z-abc123.3/../..", "run-20261217T120000Z-ABC123.3", "", None, 5, "a/b"])
def test_invocation_ids_are_validated_everywhere(sp, bad):
    with pytest.raises(SpoolError):
        bs.valid_inv(bad)
    with pytest.raises(SpoolError):
        sp.inv_dir(bad)
    with pytest.raises(SpoolError):
        sp.ack(bad, "started", "x")
    out = io.StringIO()
    assert bs.main(["ack", "--inv", str(bad), "--event", "started", "--sha", "x"], spool=sp, out=out) == 0 and '"ok": false' in out.getvalue()


def test_order_is_fixed_text_with_nonce_and_integrity_only(sp):
    o = order(sp)
    assert o["prompt"].startswith(f"vdh-inv:{INV}:{'n' * 16}:implement\n") and bs.FIXED_PROMPT in o["prompt"]
    assert o["title"] == f"vdh:{INV}" and o["phase"] == "builder" and len(o["background"]) >= 80
    assert o["sha256"] == canonical_sha(o)
    on_disk = json.load(open(os.path.join(sp.root, INV, "order.json")))
    assert on_disk == o and stat.S_IMODE(os.stat(os.path.join(sp.root, INV, "order.json")).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(sp.root).st_mode) == 0o700
    tampered = dict(o, model="opus")
    with pytest.raises(SpoolError):
        sp.write_order(tampered)                       # a changed field no longer matches its sha


def test_checks_orders_belong_to_the_examiner_phase(sp):
    assert order(sp, role="checks")["phase"] == "examiner"
    assert bs.order_phase("analyse") == bs.order_phase("implement") == "builder"


def test_delivery_is_at_most_once_and_the_first_poller_wins(sp):
    o = order(sp)
    first = sp.poll("builder", session="local_a")
    assert first == o and sp.claimed(INV)
    assert sp.poll("builder", session="local_a") == {"kind": "idle"}        # never printed again, even to the same orchestrator
    assert sp.poll("builder", session="local_b") == {"kind": "idle"}        # and a second orchestrator is locked out anyway


def test_orders_are_typed_by_phase_and_role(sp):
    chk = order(sp, "run-20261217T120000Z-abc123.9", role="checks")
    assert sp.poll("builder", session="a")["kind"] == "idle"                # a builder poller never gets a checks order
    assert sp.phase() == "builder"
    sp.set_phase("examiner")
    assert sp.poll("builder", session="a")["kind"] == "idle"                # phase moved on: the builder role is idle
    assert sp.poll("examiner", session="b") == chk
    b = order(sp)
    assert sp.poll("examiner", session="b")["kind"] == "idle"               # an examiner poller never gets a builder order
    assert b["phase"] == "builder"


def test_cancelled_expired_and_forged_orders_are_not_delivered(sp):
    order(sp, deadline=sp.t[0] - 1)
    assert sp.poll("builder")["kind"] == "idle"
    o2 = order(sp, "run-20261217T120000Z-abc123.4")
    sp.cancel("run-20261217T120000Z-abc123.4")
    assert sp.poll("builder")["kind"] == "idle" and not sp.claimed("run-20261217T120000Z-abc123.4")
    inv = "run-20261217T120000Z-abc123.5"
    os.makedirs(os.path.join(sp.root, inv))
    forged = dict(order(sp, inv), model="opus")                             # edited after signing: sha no longer matches
    json.dump(forged, open(os.path.join(sp.root, inv, "order.json"), "w"))
    assert sp.poll("builder")["kind"] == "idle"
    junk = os.path.join(sp.root, "run-20261217T120000Z-abc123.6")
    os.makedirs(junk)
    open(os.path.join(junk, "order.json"), "w").write("{not json")
    assert sp.poll("builder")["kind"] == "idle"                             # a malformed entry is skipped, not fatal


def test_acks_are_numbered_filtered_and_need_the_right_sha(sp):
    o = order(sp)
    assert sp.ack(INV, "started", "0" * 64, "local_x") == {"ok": False, "why": "sha mismatch"}
    assert sp.acks(INV) == []
    assert sp.ack(INV, "started", o["sha256"], "local_x", "weird <b>text</b>\n" + "z" * 400)["n"] == 1
    assert sp.ack(INV, "started", o["sha256"], "local_x")["n"] == 2          # a repeat never overwrites
    acks = sp.acks(INV)
    assert [a["n"] for a in acks] == [1, 2] and acks[0]["detail"].startswith("weird btextb")
    assert len(acks[0]["detail"]) <= 200 and "<" not in acks[0]["detail"] and "\n" not in acks[0]["detail"]
    with pytest.raises(SpoolError):
        sp.ack(INV, "bogus", o["sha256"])
    with pytest.raises(SpoolError):
        sp.ack(INV, "started", o["sha256"], session="../x")
    for n in range(20):
        sp.ack(INV, "started", o["sha256"])
    assert [a["n"] for a in sp.acks(INV)] == list(range(1, 23))             # numeric order, not lexical


def test_follow_up_orders_stop_and_delete_are_claimed_once(sp):
    o = order(sp)
    sp.poll("builder", session="a")
    sp.write_follow_up(INV, "stop", "local_child", "builder")
    stop = sp.poll("builder", session="a")
    assert stop["kind"] == "stop" and stop["session_id"] == "local_child" and sp.ack(INV, "stopped", stop["sha256"], "local_child")["ok"]
    assert sp.poll("builder", session="a")["kind"] == "idle"
    with pytest.raises(SpoolError):
        sp.write_follow_up(INV, "stop", "bad id with spaces", "builder")


def test_shutdown_is_per_role_and_heartbeat_records_the_session_id_not_a_credential(sp):
    assert sp.poll("builder", session="local_a") == {"kind": "idle"}
    hb = sp.heartbeat("builder")
    assert hb["orchestrator_session"] == "local_a" and set(hb) == {"at", "role", "orchestrator_session"} and sp.heartbeat("examiner") is None
    sp.shutdown("builder")
    assert sp.poll("builder", session="local_a") == {"kind": "shutdown"}
    assert sp.poll("examiner", session="local_b")["kind"] == "idle"
    sp.clear_shutdown("builder")
    assert sp.poll("builder", session="local_a")["kind"] == "idle"


def test_a_second_orchestrator_is_locked_out_until_the_first_goes_stale(sp):
    assert sp.poll("builder", session="a") == {"kind": "idle"}
    order(sp)
    assert sp.poll("builder", session="b") == {"kind": "idle"} and not sp.claimed(INV)
    sp.t[0] += bs.HEARTBEAT_STALE_S + 1
    assert sp.poll("builder", session="b")["kind"] == "start"


def test_poll_waits_at_most_25_seconds_and_output_is_only_an_order(sp, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_HOST_SESSION_ID", raising=False)
    slept = []
    def fake_sleep(s):
        slept.append(s)
        sp.t[0] += s
    t0 = sp.t[0]
    assert sp.poll("builder", wait=999, sleep=fake_sleep) == {"kind": "idle"}
    assert 24 <= sp.t[0] - t0 <= 27
    out = io.StringIO()
    order(sp)
    assert bs.main(["poll", "--role", "builder"], spool=sp, out=out) == 0
    printed = json.loads(out.getvalue())
    assert set(printed) == {"kind", "inv", "run", "role", "phase", "nonce", "prompt", "background", "title", "cwd", "model", "effort", "permission_mode", "deadline_epoch", "sha256"}
    assert "state" not in printed and "verdict" not in printed


def test_the_cli_runs_with_an_empty_environment(tmp_path):
    import subprocess, sys
    r = subprocess.run([sys.executable, "-m", "harness.bridge_spool", "poll", "--role", "builder"], capture_output=True, text=True, env={"BRIDGE_SPOOL": str(tmp_path / "s"), "PATH": os.environ.get("PATH", "")},
                       cwd=os.path.dirname(os.path.dirname(os.path.abspath(bs.__file__))))
    assert r.returncode == 0 and json.loads(r.stdout) == {"kind": "idle"}
