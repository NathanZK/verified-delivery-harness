"""Structure-only diagnostics of world reads: the real shape of helpdesk_get_ticket is unknown, so we record its STRUCTURE (never a value)."""
import json
from types import SimpleNamespace as NS

import pytest

from harness.shape import describe_mcp_result, signature, structure, text_paths
from harness.world import OBSERVED, Refused, WorldPair, _from_mcp, unwrap
from tests.test_pipeline_interim import Env, REAL

# synthetic ticket: every value below is something that must never reach a diagnostic
SECRETS = ["jane.doe@example.com", "Dear shop, my parcel arrived cracked. Please refund order A-1001.", "4111 1111 1111 1111",
           "A-1001", "TK-777", "CUST-9812", "tok_live_abcdef0123456789", "555-0199"]
TICKET = {"ok": True, "grade": None, "error": None, "data": {
    "ticket_id": "TK-777", "text": SECRETS[1],
    "ticket": {"id": "TK-777", "customer_email": SECRETS[0], "order_number": "A-1001", "subject": "", "created_at": "2025-12-11T09:00:00Z",
               "messages": [{"from": "customer", "body": SECRETS[1], "card": SECRETS[2], "phone": SECRETS[7]}]},
    "replies": [], "merged_into": None, "CUST-9812": {"a": 1}, "jane.doe@example.com": "x", "amount_cents": 4500, "paid": True}}


def dumped(x):
    return json.dumps(x, default=str)


def assert_no_secret(x):
    s = dumped(x)
    for secret in SECRETS + ["4500", "2025-12-11"]:
        assert secret not in s, secret


# ---- structure(): types, keys, nesting; never a value -------------------------------------------------------------------
def test_structure_records_types_and_nesting_but_no_values():
    st = structure(TICKET)
    assert st["ok"] == "bool" and st["grade"] == "null" and st["data"]["ticket_id"] == "str:1-20"
    assert st["data"]["text"] == "str:21-200" and st["data"]["ticket"]["subject"] == "str:blank"
    assert st["data"]["ticket"]["messages"] == {"list": 1, "item": {"from": "str:1-20", "body": "str:21-200", "card": "str:1-20", "phone": "str:1-20"}}
    assert st["data"]["replies"] == {"list": 0, "item": None} and st["data"]["merged_into"] == "null" and st["data"]["amount_cents"] == "int"
    assert_no_secret(st)


def test_keys_that_are_not_plain_words_are_never_recorded():
    st = structure({"CUST-9812": 1, "jane.doe@example.com": 2, "ticket_id": 3, "order2": 4, "x" * 60: 5, "a_b": 6})
    assert set(st) == {"<key>", "<key>+", "<key>++", "<key>+++", "ticket_id", "a_b"}
    assert_no_secret(st)


def test_text_paths_say_where_the_text_is_and_how_long_but_not_what_it_says():
    paths = {p["path"]: p["len"] for p in text_paths(TICKET)}
    assert paths["data.text"] == "str:21-200" and paths["data.ticket.messages[].body"] == "str:21-200"
    assert "data.ticket.subject" not in paths and "data.merged_into" not in paths               # blank / null: not text-bearing
    assert_no_secret(text_paths(TICKET))


def test_depth_and_width_are_bounded():
    deep = cur = {}
    for _ in range(20):
        cur["a"] = {}; cur = cur["a"]
    assert "<deeper>" in dumped(structure(deep))
    wide = {f"k{chr(97 + i % 26)}{'x' * (i // 26)}": i for i in range(200)}
    assert len(structure(wide)) <= 41


# ---- the MCP result as the SDK returned it --------------------------------------------------------------------------------
def mcp(content=None, structured=None, is_error=False):
    return NS(content=[NS(type="text", text=t) for t in (content or [])], structuredContent=structured, isError=is_error)


def test_the_original_mcp_result_is_described_before_any_transformation():
    both = describe_mcp_result(mcp([json.dumps(TICKET)], structured=TICKET))
    assert both["result"] == "SimpleNamespace" and both["has_structured_content"] is True and both["content_parts"] == 1
    assert both["structured"]["data"]["ticket_id"] == "str:1-20" and both["content"][0]["json"]["data"]["ticket"]["messages"]["list"] == 1
    assert {"path": "data.text", "len": "str:21-200"} in both["structured_text_paths"]
    assert_no_secret(both)
    text_only = describe_mcp_result(mcp([json.dumps(TICKET)]))
    assert text_only["has_structured_content"] is False and text_only["structured"] is None and text_only["content"][0]["json"]
    plain = describe_mcp_result(mcp(["Dear shop, my parcel arrived cracked."]))
    assert plain["content"][0] == {"type": "text", "text": "str:21-200", "json": None}
    err = describe_mcp_result(mcp(["no such ticket TK-777"], is_error=True))
    assert err["is_error"] is True
    for d in (text_only, plain, err):
        assert_no_secret(d)
    assert describe_mcp_result({"ok": True})["result"].startswith("dict")


def test_a_tool_that_returns_a_json_text_and_different_structured_content_shows_both():
    d = describe_mcp_result(mcp([json.dumps({"text": "a message that is long enough"})], structured={"result": ["x"]}))
    assert d["structured"] == {"result": {"list": 1, "item": "str:1-20"}} and d["content"][0]["json"] == {"text": "str:21-200"}


# ---- _from_mcp: the transformation is unchanged, the tap only watches ----------------------------------------------------
@pytest.mark.parametrize("res,expected", [
    ({"ok": True, "data": {"a": 1}}, {"ok": True, "data": {"a": 1}}),                                    # already a dict
    (mcp(structured={"x": 1}), {"x": 1}),
    (mcp([json.dumps({"y": 2})]), {"y": 2}),
    (mcp(["plain words"]), {"text": "plain words"}),
    (mcp([json.dumps([1, 2])]), {"result": [1, 2]}),
    (mcp([]), {}),
])
def test_the_mcp_conversion_is_identical_with_and_without_a_tap(res, expected):
    seen = []
    assert _from_mcp(res, "helpdesk_get_ticket", "tok") == expected
    assert _from_mcp(res, "helpdesk_get_ticket", "tok", tap=lambda t, d: seen.append((t, d))) == expected
    assert len(seen) == 1 and seen[0][0] == "helpdesk_get_ticket"


def test_an_mcp_error_still_raises_and_a_broken_tap_changes_nothing():
    with pytest.raises(Refused):
        _from_mcp(mcp(["bad"], is_error=True), "helpdesk_get_ticket", "tok")
    seen = []
    with pytest.raises(Refused):
        _from_mcp(mcp(["bad TK-777"], is_error=True), "helpdesk_get_ticket", "tok", tap=lambda t, d: seen.append(d))
    assert seen and seen[0]["is_error"] is True and "TK-777" not in dumped(seen)
    boom = lambda t, d: (_ for _ in ()).throw(RuntimeError("tap failed"))
    assert _from_mcp(mcp(structured={"x": 1}), "helpdesk_get_ticket", "tok", tap=boom) == {"x": 1}


# ---- WorldPair: envelope before unwrap, data after ------------------------------------------------------------------------
def pair(response, observer=None, tool_calls=None):
    def transport(token, tool, args):
        (tool_calls if tool_calls is not None else []).append(tool)
        if isinstance(response, Exception):
            raise response
        return response
    return WorldPair("https://w", "F", "A", transport=transport, sleep=lambda s: None, observer=observer)


def test_the_envelope_and_the_unwrapped_data_are_both_recorded_and_the_result_is_unchanged():
    reps = []
    plain = pair(TICKET).call("helpdesk_get_ticket", {"ticket_id": "TK-777"})
    observed = pair(TICKET, observer=lambda t, r: reps.append((t, r))).call("helpdesk_get_ticket", {"ticket_id": "TK-777"})
    assert observed == plain == TICKET["data"]
    (tool, rep), = reps
    assert tool == "helpdesk_get_ticket" and rep["copy"] == "live"
    assert set(rep["envelope"]) == {"ok", "grade", "error", "data"} and rep["envelope"]["ok"] == "bool"
    assert rep["unwrapped"]["ticket_id"] == "str:1-20" and "ok" not in rep["unwrapped"]
    assert {"path": "text", "len": "str:21-200"} in rep["unwrapped_text_paths"] and {"path": "data.text", "len": "str:21-200"} in rep["envelope_text_paths"]
    assert_no_secret(rep)


def test_a_string_or_list_data_is_shown_as_wrapped_by_unwrap():
    for data, shape in (("a message long enough to count", "str:21-200"), (["x"], {"list": 1, "item": "str:1-20"})):
        reps = []
        out = pair({"ok": True, "data": data, "error": None, "grade": None}, observer=lambda t, r: reps.append(r)).call("helpdesk_get_ticket", {"ticket_id": "T"})
        assert out == {"result": data} and reps[0]["envelope"]["data"] == shape and reps[0]["unwrapped"] == {"result": shape}


def test_a_refusal_records_only_the_class_and_a_short_code():
    reps = []
    resp = {"ok": False, "data": None, "error": {"code": "not_found", "message": "no ticket TK-777 for jane.doe@example.com"}, "grade": None}
    with pytest.raises(Refused):
        pair(resp, observer=lambda t, r: reps.append(r)).call("helpdesk_get_ticket", {"ticket_id": "TK-777"})
    assert reps[0]["error"] == {"class": "Refused", "code": "not_found"} and "unwrapped" not in reps[0]
    assert_no_secret(reps)
    resp["error"]["code"] = "Bad Code For jane.doe@example.com"
    reps.clear()
    with pytest.raises(Refused):
        pair(resp, observer=lambda t, r: reps.append(r)).call("helpdesk_get_ticket", {"ticket_id": "T"})
    assert reps[0]["error"]["code"] == "<none>"


def test_only_the_observed_tools_are_observed_and_a_failing_observer_is_harmless():
    assert OBSERVED == {"helpdesk_get_ticket", "helpdesk_customer_returns", "payments_get_order", "payments_find_orders",
                        "teamchat_get_approval", "teamchat_request_approval"}
    reps = []
    p = pair({"ok": True, "data": {"x": 1}}, observer=lambda t, r: reps.append(t))
    p.call("payments_label", {"order_id": "A"}, key="k"); p.call("helpdesk_get_ticket", {"ticket_id": "T"}); p.call("payments_get_order", {"order_id": "A"})
    assert reps == ["helpdesk_get_ticket", "payments_get_order"]
    boom = pair({"ok": True, "data": {"x": 1}}, observer=lambda t, r: 1 / 0)
    assert boom.call("helpdesk_get_ticket", {"ticket_id": "T"}) == {"x": 1}


def test_retries_and_idempotency_behaviour_are_unchanged_by_the_observer():
    from harness.world import Unavailable
    n = {"c": 0}
    reps = []

    def transport(token, tool, args):
        n["c"] += 1
        if n["c"] < 3:
            raise Unavailable("503")
        return {"ok": True, "data": {"x": 1}}
    p = WorldPair("https://w", "F", "A", transport=transport, sleep=lambda s: None, observer=lambda t, r: reps.append(r))
    assert p.call("helpdesk_get_ticket", {"ticket_id": "T"}) == {"x": 1} and n["c"] == 3 and len(reps) == 1      # recorded once, for the final answer


# ---- Core: dedupe, cap, the output-schema capture -------------------------------------------------------------------------
def observing_env(tmp_path, list_tools_result=None, response=None):
    env = Env(tmp_path)
    calls = []

    def factory(w):
        p = WorldPair("https://w", "F", "A", sleep=lambda s: None, observer=env.core._observe_world,
                      transport=lambda token, tool, args: (calls.append(tool), list_tools_result if tool == "__list_tools__" else (response or TICKET))[1])
        return p
    env.core.world_factory = factory
    return env, calls


def wait_for(fn, timeout=5):
    import time
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.02)
    return fn()


def test_core_logs_each_distinct_structure_once_and_never_more_than_five_per_tool(tmp_path):
    env, _ = observing_env(tmp_path, list_tools_result={"tools": {}})
    env.order("o1", "run1")
    env.wait("o1", "live")
    w = env.core.world("run1")
    for _ in range(3):
        w.call("helpdesk_get_ticket", {"ticket_id": "TK-777"})
    assert len(env.store.diags("world.shape")) == 1
    for i in range(10):
        env.core.world_factory = lambda wd, i=i: WorldPair("https://w", "F", "A", sleep=lambda s: None, observer=env.core._observe_world,
                                                            transport=lambda t, tool, a, i=i: {"ok": True, "data": {f"field{'x' * i}"[:1] + "_" + "a" * (i + 1): 1}})
        env.core.world("run1").call("helpdesk_get_ticket", {"ticket_id": "T"})
    assert len(env.store.diags("world.shape")) == 5
    assert_no_secret(env.store.diags("world.shape"))


def test_the_output_schema_is_recorded_when_the_server_provides_it_and_not_assumed_when_it_does_not(tmp_path):
    schema = {"type": "object", "properties": {"text": {"type": "string"}, "ticket": {"type": "object"}}}
    env, calls = observing_env(tmp_path, list_tools_result={"tools": {"helpdesk_get_ticket": {}, "payments_get_order": {}, "payments_refund": {}},
                                                            "output_schemas": {"helpdesk_get_ticket": schema, "payments_get_order": {"type": "object"}, "payments_refund": {"type": "object"}}})
    env.order("o1", "run1"); env.wait("o1", "live")
    env.core.world("run1").call("helpdesk_get_ticket", {"ticket_id": "T"})
    d = wait_for(lambda: env.store.diags("world.output_schemas"))
    assert d and d[0]["provided_for"] == ["helpdesk_get_ticket", "payments_get_order", "payments_refund"] and d[0]["tools_listed"] == 3
    assert json.loads(d[0]["observed"]["helpdesk_get_ticket"]) == schema and "payments_get_order" in d[0]["observed"]
    assert "payments_refund" not in d[0]["observed"]                                  # only the observed tools' schemas are stored
    assert calls.count("__list_tools__") == 1                                                    # once per process, however many reads follow
    env.core.world("run1").call("helpdesk_get_ticket", {"ticket_id": "T"})
    assert calls.count("__list_tools__") == 1

    (tmp_path / "b").mkdir()
    env2, _ = observing_env(tmp_path / "b", list_tools_result={"tools": {"helpdesk_get_ticket": {}}})                 # a server without output schemas
    env2.order("o1", "run1"); env2.wait("o1", "live")
    env2.core.world("run1").call("helpdesk_get_ticket", {"ticket_id": "T"})
    d2 = wait_for(lambda: env2.store.diags("world.output_schemas"))
    assert d2[0]["provided_for"] == [] and d2[0]["observed"] == {}


def test_a_failing_tool_listing_is_recorded_as_an_error_class_only(tmp_path):
    env, _ = observing_env(tmp_path)
    env.core.world_factory = lambda w: WorldPair("https://w", "F", "A", sleep=lambda s: None, observer=env.core._observe_world,
                                                 transport=lambda t, tool, a: (_ for _ in ()).throw(Refused("secret jane.doe@example.com")) if tool == "__list_tools__"
                                                 else {"ok": True, "data": {"x": 1}})
    env.order("o1", "run1"); env.wait("o1", "live")
    env.core.world("run1").call("helpdesk_get_ticket", {"ticket_id": "T"})
    d = wait_for(lambda: env.store.diags("world.output_schemas"))
    assert d == [{"error": "Refused"}] and "jane" not in dumped(d)


def test_ticket_processing_is_identical_with_and_without_the_observer(tmp_path):
    """A delivery handled through an observing WorldPair gives the same result and the same world effects as through a plain one."""
    from tests.fakes import FakeWorld
    results = []
    for observed in (False, True):
        fw = FakeWorld()
        (tmp_path / str(observed)).mkdir()
        env = Env(tmp_path / str(observed), fw=fw)
        if observed:
            env.core.world_factory = lambda w, fw=fw: WorldPair("https://w", "F", "A", transport=fw.transport, sleep=lambda s: None,
                                                                observer=env.core._observe_world)
        env.live()
        r = env.core.deliver({"request_id": "T1", "kind": "ticket.created", "product_id": "P-run1", "virtual_now": "2025-12-14T10:00:00Z",
                              "payload": {"ticket_id": "T1", "order_id": "A-1001"}})
        results.append((r, [(c[1], json.dumps(c[2], sort_keys=True, default=str)) for c in fw.calls if c[1] != "__list_tools__"]))      # the one-off tool listing is the schema capture
    assert results[0] == results[1]
    assert env.store.diags("world.shape")                                                       # and the observed run did record the shape


def test_signature_ignores_length_buckets_but_not_structure():
    a, b = {"x": structure({"t": "hello"})}, {"x": structure({"t": "hello world, a longer sentence"})}
    assert signature(a) == signature(b) and signature(a) != signature({"x": structure({"t": 1})})


def test_fuzzed_nested_responses_never_leak_a_value_or_an_identifier_like_key():
    """Random nesting of dicts, lists and scalars where every string, number and non-word key carries a marker that must never be recorded."""
    import random
    rnd = random.Random(20261216)
    markers = []

    def scalar():
        k = rnd.randrange(6)
        m = f"ZZ{len(markers)}Q"
        if k == 0:
            markers.append(m); return m
        if k == 1:
            markers.append(m + "@x.org"); return m + "@x.org"
        if k == 2:
            n = 7_000_000 + len(markers); markers.append(str(n)); return n
        if k == 3:
            return rnd.choice([True, False, None])
        if k == 4:
            markers.append(m + " " * 3 + "multi word text"); return markers[-1]
        return ""

    def node(d):
        r = rnd.randrange(4) if d < 6 else 0
        if r == 0:
            return scalar()
        if r == 1:
            return [node(d + 1) for _ in range(rnd.randrange(4))]
        out = {}
        for _ in range(rnd.randrange(1, 5)):
            key = rnd.choice(["text", "body", "ticket_id", "messages"]) if rnd.random() < .4 else f"ID-{len(markers)}-{rnd.randrange(999)}"
            if key.startswith("ID-"):
                markers.append(key)
            out[key] = node(d + 1)
        return out
    for _ in range(300):
        markers.clear()
        resp = {"ok": True, "data": node(0), "error": None, "grade": None}
        out = dumped([structure(resp), text_paths(resp), describe_mcp_result(mcp([json.dumps(resp)], structured=resp))])
        for m in markers:
            assert m not in out, m
