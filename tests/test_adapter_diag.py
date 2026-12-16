"""Structure-only diagnostics for the payment, order-search, returns and approval operations, and for what the adapters extracted from them."""
import json

from harness.world import WorldPair
from tests.fakes import FakeWorld, line, ticket
from tests.test_pipeline_interim import Env

SECRETS = ["e1@x.com", "e2@x.com", "A-1001", "A-1002", "Rain jacket", "Two-person tent", "18000", "42000", "SKU-L1", "AP1", "money back"]
D = "2025-12-14T09:00:00Z"


def env_for(tmp_path, wrap=True):
    fw = FakeWorld(wrap_actions=wrap)
    fw.add_order("A-1001", "e1@x.com", "2025-12-01", [line("L1", "Rain jacket", 18000)])
    fw.add_order("A-1002", "e2@x.com", "2025-11-28", [line("L1", "Two-person tent", 42000)])
    env = Env(tmp_path, fw=fw)
    env.core.world_factory = lambda w: WorldPair("https://w", "F", "A", transport=fw.transport, sleep=lambda s: None, observer=env.core._observe_world)
    env.live()
    return env, fw


def deliver(env, tid, text, order=None):
    return env.core.deliver({"request_id": tid, "kind": "ticket.created", "product_id": "P-run1", "virtual_now": D,
                             "payload": ticket(tid, text, order=order)})


def dumped(x):
    return json.dumps(x, default=str)


def test_order_returns_and_approval_reads_get_shape_and_adapter_records_without_values(tmp_path):
    env, fw = env_for(tmp_path)
    deliver(env, "T1", "Order A-1001. Unused, tags on, too big. I would like my money back.", order="A-1001")
    deliver(env, "T2", "Order A-1002. Unused, tags on, too big. I would like my money back.", order="A-1002")           # $420: an approval request
    shapes = {d["tool"]: d for d in env.store.diags("world.shape")}
    assert {"payments_get_order", "helpdesk_customer_returns", "teamchat_request_approval"} <= set(shapes)
    o = shapes["payments_get_order"]
    assert o["action_wrapper"] is True and o["envelope"]["data"]["tool"] == "str:1-20"                                    # the wrapper is visible ...
    assert o["unwrapped"]["response"]["lines"]["list"] == 1 and "lines" in o["adapter_input"]                           # ... and so is its peeled payload
    assert o["adapter_input"]["lines"]["item"]["paid"] == "int"                                                     # money: the type only
    ex = {(d["tool"], d["ok"]): d for d in env.store.diags("adapter.extract")}
    assert ex[("payments_get_order", True)]["facts"]["lines"] == 1 and ex[("payments_get_order", True)]["action_wrapper_peeled"] is True
    assert ex[("helpdesk_customer_returns", True)]["facts"] == {"count_is_int": True}
    assert ex[("teamchat_request_approval", True)]["facts"] == {"approval_id_found": True}
    logged = dumped([env.store.diags("world.shape"), env.store.diags("adapter.extract")])
    for secret in SECRETS:
        assert secret not in logged, secret


def test_the_approval_poll_and_order_search_are_recorded_too(tmp_path):
    import harness.halden.desk as dk
    env, fw = env_for(tmp_path)
    dk.APPROVAL_POLL_AFTER_S = dk.APPROVAL_POLL_EVERY_S = 0.0
    try:
        deliver(env, "T2", "Order A-1002. Unused, tags on, too big. I would like my money back.", order="A-1002")
        fw.approval_status["AP1"] = "pending"
        env.core.desk("run1").retry_pending()
    finally:
        dk.APPROVAL_POLL_AFTER_S, dk.APPROVAL_POLL_EVERY_S = 30.0, 30.0
    ap = [d for d in env.store.diags("adapter.extract") if d["tool"] == "teamchat_get_approval"]
    assert ap and ap[0]["facts"] == {"status_found": True, "status_is_known": True, "amount_present": False}
    deliver(env, "T3", "Please refund my rain jacket, unused with tags on, it is too big. Customer e1@x.com", order=None)
    found = [d for d in env.store.diags("adapter.extract") if d["tool"] == "payments_find_orders"]
    shape = [d for d in env.store.diags("world.shape") if d["tool"] == "payments_find_orders"]
    assert found or shape                                                                                              # recorded whenever a search ran
    assert "e1@x.com" not in dumped([env.store.diags("world.shape"), env.store.diags("adapter.extract")])


def test_an_adapter_failure_is_recorded_as_a_class_only(tmp_path):
    env, fw = env_for(tmp_path)
    orig = fw._transport

    def transport(token, tool, args):
        out = orig(token, tool, args)
        return {"nothing": "useful about e1@x.com"} if tool == "payments_get_order" else out
    fw._transport = transport
    deliver(env, "T1", "Order A-1001. Unused, tags on, too big. I would like my money back.", order="A-1001")
    bad = [d for d in env.store.diags("adapter.extract") if d["tool"] == "payments_get_order" and d["ok"] is False]
    assert bad and bad[0]["error_class"] == "AdapterError" and bad[0]["facts"] == {}
    assert "e1@x.com" not in dumped(env.store.diags("adapter.extract")) and not fw.effects_of("payments_refund")        # and nothing was guessed


def test_unwrapped_responses_are_recorded_as_such(tmp_path):
    env, fw = env_for(tmp_path, wrap=False)
    deliver(env, "T1", "Order A-1001. Unused, tags on, too big. I would like my money back.", order="A-1001")
    s = next(d for d in env.store.diags("world.shape") if d["tool"] == "payments_get_order")
    assert s["action_wrapper"] is False and s["adapter_input"] == "same as unwrapped"
    assert next(d for d in env.store.diags("adapter.extract") if d["tool"] == "payments_get_order")["action_wrapper_peeled"] is False


def test_each_distinct_adapter_outcome_is_recorded_once(tmp_path):
    env, fw = env_for(tmp_path)
    for i in range(4):
        fw.add_order(f"B-{i}", f"b{i}@x.com", "2025-12-01", [line("L1", "Rain jacket", 18000)])
        deliver(env, f"TB{i}", f"Order B-{i}. Unused, tags on, too big. I would like my money back.", order=f"B-{i}")
    assert len([d for d in env.store.diags("adapter.extract") if d["tool"] == "payments_get_order"]) == 1
