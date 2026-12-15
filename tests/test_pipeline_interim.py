"""Task D: synthetic world guard, relay release, discovery, boundary, practice verification, change handling."""
import json
import time

import pytest

from harness.config import Config
from harness.core import Core
from harness.halden.policy import decide, policy_v2, V1
from harness.halden.product import HaldenProduct, classify_boundary
from harness.store import Store
from tests.fakes import FakeWorld, line
from tests.test_policy import facts

CHANGE = ("Holiday policy: 45 days for orders delivered Nov 15 - Dec 31, a 10% bonus on late store credit, "
          "and the approval limit drops to $150.")
REAL = {"mcp_url": "https://world/mcp", "factory_token": "F", "app_token": "A", "webhook_secret": "s"}
SYN = {"mcp_url": "synthetic://check", "factory_token": "F", "app_token": "A", "webhook_secret": "s2"}


class Env:
    def __init__(self, tmp_path, transport="relay", fw=None):
        self.fw = fw or FakeWorld()
        self.fw.add_order("A-1001", "e1@x.com", "2025-12-01", [line("L1", "Rain jacket", 18000)])
        self.cfg = Config(db_path=str(tmp_path / "h.db"), evidence_dir=str(tmp_path / "ev"), repo_url="https://github.com/x/y",
                          public_base_url="https://harness.example", transport=transport, deliver_budget_s=5,
                          retry_base_s=0.01, change_deadline_s=4)
        self.store = Store(self.cfg.db_path)
        self.factory_calls = []
        self.core = Core(self.cfg, self.store, HaldenProduct(), world_factory=self._factory, commit_fn=lambda: "abc123")

    def _factory(self, w):
        self.factory_calls.append(w["mcp_url"])
        assert w["mcp_url"].startswith("https://"), "a world client was built for a synthetic world"
        return self.fw.pair()

    def order(self, oid, run, kind="new_product", world=REAL, **kw):
        a = dict(order_id=oid, run_id=run, kind=kind, product_id=kw.pop("product_id", "P-" + run), client_name="Halden Trail",
                 request_text="refund desk", world=world, virtual_now="2025-12-14T08:00:00Z")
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
    env.fw.tickets["T1"] = {"text": "Order A-1001. Unused.", "order": "A-1001"}
    out = env.core.deliver({"request_id": "d1", "product_id": "P-run1", "kind": "ticket.created", "virtual_now": "2025-12-14T09:00:00Z",
                            "payload": {"ticket_id": "T1", "order_id": "A-1001"}})
    assert out["status"] in ("handled", "deferred")
    rej = env.core.deliver({"request_id": "d2", "product_id": "P-S", "kind": "ticket.created", "virtual_now": "2025-12-14T09:00:00Z",
                            "payload": {"ticket_id": "T1"}})
    assert rej["status"] == "rejected" and "No product is registered" in rej["summary"]


def test_synthetic_change_order_is_queued_and_makes_no_policy_or_world_change(env):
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


# ---- 3. discovery -------------------------------------------------------------------------------
@pytest.mark.parametrize("text,want", [
    ("Exactly equal to the limit does not need approval; only amounts strictly above.", "strict"),
    ("Only above $150 needs approval.", "strict"),
    ("Yes, a refund of exactly $150.00 needs approval. At or above the limit.", "inclusive"),
    ("$150 or more goes to approval, inclusive of the limit.", "inclusive"),
    ("It depends on the day.", "unresolved"),
    ("Exactly equal does not need approval, but $150 or more goes to approval.", "unresolved"),
])
def test_boundary_classifier(text, want):
    assert classify_boundary(text) == want


def test_discovery_asks_targeted_questions_records_provenance_and_reconciles(tmp_path):
    fw = FakeWorld()
    fw.answers["tomas"] = "Approval limit is $250. Exactly equal does not need approval. Requests go to refund-approvals. Label fee is $8."
    fw.policy_pages = {"returns": "Returns window is 30 days. Late returns up to 60 days. Defects: 365 days. Deduction 15% for late.",
                       "approvals": "Approvals needed above $300."}
    e = Env(tmp_path, fw=fw)
    e.live()
    d = e.store.kv_get("discovery:o1")
    asks = e.calls("ask_person")
    assert 10 <= len(asks) <= 20 and all(len(c[2]["question"]) <= 500 for c in asks)
    assert any("exactly equal to the approval limit" in c[2]["question"] for c in asks)
    assert not any("$150" in c[2]["question"] for c in asks)
    assert {a["persona"] for a in d["answers"]} == {"rosa", "tomas", "ivy", "sam"} and all(a["status"] == "answered" for a in d["answers"])
    assert d["findings"]["approval_boundary"] == {"value": "strict", "source": "answer:tomas"}
    assert d["findings"]["approval_channel"]["value"] == "refund-approvals"
    assert [p["page"] for p in d["policy_pages"]] == ["returns", "approvals"]
    assert {c[2].get("id") for c in e.calls("policy_read")} == {"returns", "approvals"} and all(c[0] == "F" for c in e.calls("policy_read"))
    rec = e.store.diags("discovery.reconcile")[0]
    assert rec["label_fee_8"]["status"] == "confirmed" and rec["window_30_days"]["status"] == "confirmed"
    assert rec["defect_365_days"]["status"] == "confirmed" and rec["deduction_15pct"]["status"] == "confirmed"
    assert rec["approval_limit_250"]["status"] == "confirmed"          # the finance answer says $250
    assert rec["max_returns_3"]["status"] == "not found"
    assert e.store.diags("world.view.people")[0][0]["id"] == "rosa"
    mold = (tmp_path / "ev" / "mold" / "halden.md").read_text()
    assert "OWNER INSTRUCTION" not in mold and "approval_boundary = strict (source: answer:tomas)" in mold


def test_discovery_contradicted_constant_is_recorded_not_changed(tmp_path):
    fw = FakeWorld(); fw.policy_pages = {"x": "Label fee is $12 for every return."}
    e = Env(tmp_path, fw=fw); e.live()
    assert e.store.diags("discovery.reconcile")[0]["label_fee_8"] == {"status": "contradicted", "seen": [12]}


def test_discovery_maps_by_role_asks_generic_and_records_unmatched_topics(tmp_path):
    fw = FakeWorld()
    fw.people = [{"id": "p1", "name": "Ada", "role": "Finance and approvals"}, {"id": "p2", "name": "Bo", "role": "Warehouse"},
                 {"id": "rosa", "name": "Rosa", "role": "Head of customer operations"}]
    e = Env(tmp_path, fw=fw); e.live()
    d = e.store.kv_get("discovery:o1")
    by = {(a["persona"], a["topic"]) for a in d["answers"]}
    assert ("p1", "finance") in by and ("rosa", "operations") in by and ("p2", "generic") in by
    assert set(d["not_asked"]) == {"support", "systems"}
    gen = [c for c in e.calls("ask_person") if c[2]["persona_id"] == "p2"]
    assert len(gen) == 1 and gen[0][2]["question"].startswith("What should our refund-desk software know")


def test_discovery_survives_ask_and_policy_failures(tmp_path):
    fw = FakeWorld(); fw.fail["ask_person"] = ["refuse"]; fw.fail["policy_list"] = ["refuse"]
    e = Env(tmp_path, fw=fw); e.live()
    d = e.store.kv_get("discovery:o1")
    assert d["answers"][0]["status"] == "error" and d["policy_pages"] == [] and e.store.diags("discovery.policy_list.error")


# ---- 4. the $150 boundary -----------------------------------------------------------------------
def test_policy_boundaries():
    assert not decide(V1, facts("258")).needs_approval and decide(V1, facts("258.01")).needs_approval
    assert not decide(policy_v2(2025), facts("158")).needs_approval and decide(policy_v2(2025), facts("158.01")).needs_approval
    assert decide(policy_v2(2025, inclusive=True), facts("158")).needs_approval


def v2(env, run="run1"):
    return env.core.desk(run).policy("2")


def change(env, oid="c1"):
    env.order(oid, "run1", kind="change", product_id="P-run1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    return env.wait(oid, "live")


def test_v2_is_strict_by_default(env):
    env.live(); change(env)
    assert env.store.policy_params("2", "run1") == {"year": 2025}
    assert not v2(env).approval_at_or_above


def test_v2_inclusive_when_finance_confirmed_inclusive(tmp_path):
    fw = FakeWorld(); fw.answers["tomas"] = "Yes, exactly equal needs approval. At or above the limit."
    e = Env(tmp_path, fw=fw); e.live(); change(e)
    assert e.store.policy_params("2", "run1") == {"year": 2025, "approval_inclusive": True}
    assert decide(v2(e), facts("158")).needs_approval and decide(v2(e), facts("158.01")).needs_approval


def test_change_answer_resolves_an_unresolved_boundary_before_report_live(tmp_path):
    fw = FakeWorld()
    fw.answers["tomas"] = lambda q: "Yes, exactly $150.00 needs approval." if "exactly $150.00" in q else "I will get back to you."
    e = Env(tmp_path, fw=fw)
    seen = {}
    fw.on_factory = lambda tool, a: seen.update({tool: e.store.policy_params("2", "run1")}) if tool == "report_change_live" else None
    e.live(); change(e)
    assert seen["report_change_live"] == {"year": 2025, "approval_inclusive": True}
    f = e.store.kv_get("discovery:o1")["findings"]["approval_boundary"]
    assert f == {"value": "inclusive", "source": "answer:tomas (change question)"}


def test_confirmed_strict_discovery_is_not_overridden_by_a_conflicting_change_answer(tmp_path):
    fw = FakeWorld()
    fw.answers["tomas"] = lambda q: "Exactly $150.00 needs approval." if "exactly $150.00" in q else "Exactly equal does not need approval."
    e = Env(tmp_path, fw=fw); e.live(); change(e)
    assert e.store.policy_params("2", "run1") == {"year": 2025} and e.store.diags("change.boundary_conflict")


# ---- 5. practice verification -------------------------------------------------------------------
def test_practice_smoke_runs_on_practice_copy_and_is_recorded(tmp_path):
    fw = FakeWorld(); fw.view_extra = {"sample": {"ticket_id": "T-77", "order_id": "A-1001"}}
    fw.tickets["T-77"] = {"text": "Order A-1001. Unused.", "order": "A-1001"}
    e = Env(tmp_path, fw=fw); e.live()
    p = e.store.kv_get("practice:o1")
    obs = p["observed"]
    assert p["required_failures"] == [] and obs["units.payments_refund"] == "cents (schema)"
    assert obs["idempotency.teamchat_post"] == "responses equal" and obs["approval.status"] == "pending"
    assert obs["smoke.helpdesk_get_ticket"]["ok"] and obs["smoke.payments_get_order"]["ok"]
    assert len(fw.practice_effects) == 2 and fw.effects_of("teamchat_request_approval") == []   # nothing touched the live copy
    assert all(c[0] == "F" for c in e.calls("teamchat_post") + e.calls("teamchat_get_approval"))
    assert e.calls("practice_reset") and (tmp_path / "ev" / "mold" / "practice-o1.md").exists()
    keys = [c[2]["idempotency_key"] for c in e.calls("teamchat_post")]
    assert len(keys) == 2 and keys[0] == keys[1] and "o1" in keys[0]


def test_practice_units_unconfirmed_is_a_warning_not_a_failure(tmp_path):
    fw = FakeWorld(); fw.amount_type = "number"
    e = Env(tmp_path, fw=fw); e.live()
    assert e.store.diags("practice.units_unconfirmed") and "unconfirmed" in e.store.kv_get("practice:o1")["observed"]["units.payments_refund"]


def test_practice_non_halden_world_skips_the_smoke_and_continues(tmp_path):
    fw = FakeWorld(); fw.only_tools = {"something_else"}      # no Halden tools at all
    e = Env(tmp_path, fw=fw); e.live()
    assert e.store.diags("practice.non_halden_world") and e.calls("teamchat_post") == [] and e.calls("practice_reset")


def test_practice_missing_some_halden_tools_fails_honestly(tmp_path):
    fw = FakeWorld(); fw.only_tools = {"helpdesk_get_ticket", "teamchat_request_approval"}
    e = Env(tmp_path, fw=fw)
    e.order("o1", "run1")
    st = e.wait("o1", "failed")
    assert "SCHEMA MISMATCH" in st["note"] and e.calls("mark_build_complete") == [] and e.calls("practice_reset")


def test_practice_approval_without_id_blocks_the_build(tmp_path):
    fw = FakeWorld(); fw.approval_has_id = False
    e = Env(tmp_path, fw=fw); e.order("o1", "run1")
    st = e.wait("o1", "failed")
    assert "no approval id" in st["note"] and e.calls("mark_build_complete") == [] and e.calls("practice_reset")


def test_practice_unparseable_sample_blocks_the_build(tmp_path):
    fw = FakeWorld(); fw.view_extra = {"sample": {"order_id": "A-9"}}
    fw.add_order("A-9", "e1@x.com", None, [line("L1", "Rain jacket", 18000)])      # no delivery date: adapter rejects it
    e = Env(tmp_path, fw=fw); e.order("o1", "run1")
    st = e.wait("o1", "failed")
    assert "payments_get_order sample did not parse" in st["note"] and e.calls("mark_build_complete") == []


# ---- 6. change-order handling -------------------------------------------------------------------
def test_unrecognised_change_is_not_failed_and_not_reported(env):
    env.live()
    env.order("c1", "run1", kind="change", product_id="P-run1", request_text="Please add a gift wrap option", virtual_now="2025-12-14T10:00:00Z")
    st = env.core.order_status("c1")
    assert st["state"] == "building" and st["stage"] == "change" and "not recognised" in st["note"] and "previous version still serving" in st["note"]
    assert env.store.diags("change.unrecognised")[-1]["text"] == "Please add a gift wrap option"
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


def test_practice_approval_decision_is_never_applied_to_a_live_ticket(env):
    env.live()
    pid = env.store.kv_get("practice_approvals:run1")
    assert pid, "the practice approval id is recorded"
    desk = env.core.desk("run1")
    assert desk.handle_approval({"approval_id": pid[0], "decision": "approved", "amount": 100}) == "practice"
    # the same id with a live-sized amount is NOT swallowed (ids may collide across copies)
    assert desk.handle_approval({"approval_id": pid[0], "decision": "approved", "amount": 41200}) != "practice"
