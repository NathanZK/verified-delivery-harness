"""TEST-DOUBLE-BACKED, NOT A MODEL RUN. The factory with PIPELINE=1 over the real simworld relay and HTTPS world: the coding agents and GitHub are
deterministic doubles (demo/simworld/doubles.py); the relay, world MCP, Core, store, pipeline stages, release, deploy and change-order switch are real.
Spawns the world and the harness as processes (about 30 s for the happy path)."""
import shutil

import pytest

from demo.simworld import doubles
from demo.simworld.client import CHANGE_TEXT

pytestmark = pytest.mark.skipif(not shutil.which("openssl") or not shutil.which("git"), reason="needs openssl and git")


@pytest.fixture
def stack(tmp_path, monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", "")                                           # the client sets it to the local CA; undone afterwards
    made = []

    def make(**kw):
        made.append(doubles.Stack(str(tmp_path / "run"), drop_ack=False, **kw))
        return made[-1]
    yield make
    for s in made:
        s.stop()


def test_pipeline_on_order_goes_live_is_served_by_the_deployed_app_and_the_change_order_switches_traffic(stack):
    st = stack()
    st.start_harness()
    c = st.client()
    order = c.submit()["order_id"]
    live = doubles.wait_terminal(c, order, 90)
    assert live["state"] == "live" and live["release"] == "1.0.0", live
    ok = c.deliver("t-1", "acct-1", 1000)
    assert (ok["status"], ok["served_by_version"]) == ("handled", "1.0.0") and "R1" in ok["summary"]
    assert c.deliver("t-2", "acct-1", 3000)["status"] == "handled"                       # within the original 5000 limit
    assert c.deliver("t-3", "acct-1", 5001)["status"] == "rejected"
    assert "R3" in c.deliver("t-4", "acct-frozen", 100)["summary"]
    ch = c.submit("change", CHANGE_TEXT)["order_id"]
    done = doubles.wait_terminal(c, ch, 90)
    assert done["state"] == "live" and done["release"] == "2.0.0", done
    after = c.deliver("t-5", "acct-1", 3000)                                            # now above the 2000 limit, answered by the rebuilt app
    assert (after["status"], after["served_by_version"]) == ("rejected", "2.0.0") and "R2" in after["summary"]
    world = c.state()
    keys = [k["idempotency_key"] for k in world["live"]["credits"]]
    assert len(keys) == 2 and len(set(keys)) == 2 and world["tool_calls"]["world:mark_build_complete"] == 1
    stages = [(l["stage"], l["outcome"]) for l in st.ledger() if not l.get("summary")]
    assert [s for s, _ in stages].count("release") == 2 and all(o == "ok" for _, o in stages)   # two pipeline runs, both released


def test_builder_that_writes_wrong_code_fails_the_hidden_checks_and_nothing_is_released_or_reported(stack):
    st = stack()
    st.start_harness("--builder", "wrong")
    c = st.client()
    order = c.submit()["order_id"]
    final = doubles.wait_terminal(c, order, 90)
    assert final["state"] == "failed" and "verdict_failed" in final["note"], final
    assert c.state()["tool_calls"].get("world:mark_build_complete", 0) == 0 and c.state()["build"] is None
    assert c.deliver("t-1", "acct-1", 1000)["status"] == "rejected"                      # no product is registered
    stages = [(l["stage"], l["outcome"]) for l in st.ledger() if not l.get("summary")]
    assert ("evaluate", "verdict_failed") in stages and not any(s == "release" for s, _ in stages)
