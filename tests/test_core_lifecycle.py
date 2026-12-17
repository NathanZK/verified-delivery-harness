"""Core lifecycle: synthetic world guard, relay release shape, change orders. Product-neutral (tests/support.py)."""
import json
import time

import pytest

from harness.config import Config
from harness.core import Core
from harness.store import Store
from tests.fakes import FakeWorld
from tests.support import CHANGE, ChargeProduct

REAL = {"mcp_url": "https://world/mcp", "factory_token": "F", "app_token": "A", "webhook_secret": "s"}
SYN = {"mcp_url": "synthetic://check", "factory_token": "F", "app_token": "A", "webhook_secret": "s2"}


class Env:
    def __init__(self, tmp_path, transport="relay", fw=None):
        self.fw = fw or FakeWorld()
        self.cfg = Config(db_path=str(tmp_path / "h.db"), evidence_dir=str(tmp_path / "ev"), repo_url="https://github.com/x/y",
                          public_base_url="https://harness.example", transport=transport, deliver_budget_s=5,
                          retry_base_s=0.01, change_deadline_s=4)
        self.store = Store(self.cfg.db_path)
        self.factory_calls = []
        self.core = Core(self.cfg, self.store, ChargeProduct(), world_factory=self._factory, commit_fn=lambda: "abc1234")

    def _factory(self, w):
        self.factory_calls.append(w["mcp_url"])
        assert w["mcp_url"].startswith("https://"), "a world client was built for a synthetic world"
        return self.fw.pair()

    def order(self, oid, run, kind="new_product", world=REAL, **kw):
        a = dict(order_id=oid, run_id=run, kind=kind, product_id=kw.pop("product_id", "P-" + run), client_name="Client",
                 request_text="charge desk", world=world, virtual_now="2025-12-14T08:00:00Z")
        a.update(kw)
        return self.core.submit_order(a)

    def wait(self, oid, state, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            st = self.core.order_status(oid)
            if st["state"] == state:
                return st
            time.sleep(0.03)
        raise AssertionError(f"{oid} never reached {state}: {st}")

    def live(self, oid="o1", run="run1"):
        self.order(oid, run)
        return self.wait(oid, "live")

    def calls(self, tool):
        return [c for c in self.fw.calls if c[1] == tool]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# ---- 1. synthetic world guard -------------------------------------------------------------------
def test_synthetic_new_product_does_no_work_and_leaves_the_real_run_alone(env):
    env.live("o1", "run1")
    n = len(env.fw.calls)
    r = env.order("s1", "runS", world=SYN, product_id="P-S")
    assert r == {"accepted": True, "product_id": "P-S", "message": "order accepted"}
    time.sleep(0.2)
    st = env.core.order_status("s1")
    assert st["state"] == "queued" and "synthetic" in st["note"]
    assert env.store.kv_get("active_run") == "run1"
    assert env.store.kv_get("serving:run1") is True and env.store.kv_get("serving:runS") is None
    assert env.store.kv_get("synthetic:runS") is True and env.store.kv_get("product:P-S") == "runS"
    assert len(env.fw.calls) == n and env.factory_calls == ["https://world/mcp"] * len(env.factory_calls)
    with pytest.raises(RuntimeError):
        env.core.world("runS")
    # idempotent resubmit, and the real run still serves
    assert env.order("s1", "runS", world=SYN, product_id="P-S")["product_id"] == "P-S"
    out = env.core.deliver({"request_id": "d1", "product_id": "P-run1", "kind": "work.created", "virtual_now": "2025-12-14T09:00:00Z",
                            "payload": {"account": "acct1"}})
    assert out["status"] in ("handled", "deferred")
    rej = env.core.deliver({"request_id": "d2", "product_id": "P-S", "kind": "work.created", "virtual_now": "2025-12-14T09:00:00Z",
                            "payload": {"account": "acct1"}})
    assert rej["status"] == "rejected" and "No product is registered" in rej["summary"]


def test_synthetic_change_order_is_queued_and_makes_no_schedule_or_world_change(env):
    env.live("o1", "run1")
    n = len(env.fw.calls)
    env.order("s1", "runS", world=SYN, product_id="P-S")
    env.order("sc", "runS", kind="change", world=SYN, product_id="P-S", request_text=CHANGE)
    env.order("sc2", "run1", kind="change", world=SYN, product_id="P-run1", request_text=CHANGE)   # synthetic world on a real run
    time.sleep(0.2)
    for o in ("sc", "sc2"):
        assert env.core.order_status(o)["state"] == "queued" and "synthetic" in env.core.order_status(o)["note"]
    assert len(env.fw.calls) == n and env.store.version_for("2025-12-20T00:00:00Z", "run1") == "1"
    assert env.store.kv_get("worlds:run1") == [REAL]
    assert env.store.kv_get("synthetic:run1") is None
    env.core.resume_orders()
    assert len(env.fw.calls) == n


def test_synthetic_run_is_skipped_by_the_retry_loop(env):
    env.order("s1", "runS", world=SYN)
    env.store.kv_set("serving:runS", True)          # even if serving were set, the loop must not touch it
    env.core.desk = lambda run: (_ for _ in ()).throw(AssertionError("desk used for a synthetic run"))
    time.sleep(3.3)
    assert env.store.diags("retry_loop.error") == []


def test_https_world_still_runs_the_pipeline(env):
    assert env.live()["release"] == "1.0.0"


# ---- 2. release shape ---------------------------------------------------------------------------
def release_of(env):
    return env.calls("mark_build_complete")[0][2]["release"]


def test_relay_release_has_exactly_five_keys_and_no_https_gate(tmp_path):
    e = Env(tmp_path, "relay")
    e.cfg.public_base_url = ""                      # relay needs no PUBLIC_BASE_URL
    assert e.live()["release"] == "1.0.0"
    assert set(release_of(e)) == {"version", "product_id", "repo_url", "commit_sha", "notes"}
    assert release_of(e)["product_id"] == "P-run1"


def test_https_release_keeps_webhook_url_and_gate(tmp_path):
    e = Env(tmp_path, "https")
    e.live()
    assert set(release_of(e)) == {"version", "product_id", "repo_url", "commit_sha", "notes", "webhook_url"}
    assert release_of(e)["webhook_url"] == "https://harness.example/webhooks/world"
    (tmp_path / "g").mkdir(); g = Env(tmp_path / "g", "https"); g.cfg.public_base_url = ""
    g.order("o1", "run1")
    assert g.wait("o1", "failed")["note"].startswith("RuntimeError")


# ---- 6. change-order handling -------------------------------------------------------------------
def test_unrecognised_change_is_not_failed_and_not_reported(env):
    env.live()
    env.order("c1", "run1", kind="change", product_id="P-run1", request_text="Please add something else", virtual_now="2025-12-14T10:00:00Z")
    st = env.core.order_status("c1")
    assert st["state"] == "building" and st["stage"] == "change" and "not recognised" in st["note"] and "previous version still serving" in st["note"]
    assert env.store.diags("change.unrecognised")[-1]["text"] == "Please add something else"
    assert env.calls("report_change_live") == [] and env.store.version_for("2025-12-15T00:00:00Z", "run1") == "1"


def test_unreadable_virtual_now_on_a_change_is_not_failed(env):
    env.live()
    env.order("c1", "run1", kind="change", product_id="P-run1", request_text=CHANGE, virtual_now="")
    st = env.core.order_status("c1")
    assert st["state"] == "building" and "previous version still serving" in st["note"]
    assert env.store.diags("change.unreadable") and env.calls("report_change_live") == []


@pytest.mark.parametrize("world", [{}, None])
def test_real_change_order_without_a_world_block_is_processed_with_the_runs_tokens(env, world):
    # A change order belongs to the run's existing world: no world (or an empty one) is not "synthetic".
    env.live()
    env.order("c1", "run1", kind="change", product_id="P-run1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z",
              world=world)
    assert env.wait("c1", "live")["release"] == "1.1.0"
    assert env.calls("report_change_live")
    assert not env.store.kv_get("synthetic_order:c1")
    assert env.store.kv_get("worlds:run1") == [REAL]          # the empty block never replaced the run's tokens

