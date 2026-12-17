"""Inbound webhook items over the Relay: every supported payload shape, run attribution, malformed items, idempotency.

Items use the envelope captured from the live relay (diagnostic `relay.shape`): message_id, run_id, kind, sent_at, deadline,
deadline_ms, delivery, tool, args. NO webhook item has been captured yet, so where the relay puts the event is an assumption;
each plausible placement is tested through the full path (parse -> dispatch -> event loop -> desk handler).
"""
import json
import time

import pytest

from harness.relay import extract_webhook, parse_item
from tests.fakes import FakeWorld
from tests.test_relay_lifecycle import WORLD, Life, wait

TS = "2025-12-14T09:00:00Z"
SETTLED = lambda eid: {"id": eid, "status": "settled"}


def env(mid, run_id="run1", **fields):
    """The captured relay envelope for a webhook item, with the event placed by `fields`."""
    item = {"message_id": mid, "run_id": run_id, "kind": "webhook", "sent_at": "2025-12-14T09:00:01.000000+00:00",
            "deadline": "2025-12-14T09:00:11.000000+00:00", "deadline_ms": int(time.time() * 1000) + 10_000, "delivery": 1,
            "tool": None, "args": {}}
    item.update(fields)
    return item


def ev(etype, data):
    return {"type": etype, "timestamp": TS, "data": data}


# name -> (builder(event, mid, webhook_id) -> item fields, carries a webhook id of its own)
SHAPES = {
    "legacy_body_string_with_header": (lambda e, wid: {"body": json.dumps(e), "headers": {"webhook-id": wid}}, True),
    "legacy_payload_object": (lambda e, wid: {"payload": e, "headers": {"Webhook-Id": wid}}, True),
    "args_whole_event": (lambda e, wid: {"args": e}, False),
    "args_whole_event_with_webhook_id": (lambda e, wid: {"args": {**e, "webhook_id": wid}}, True),
    "args_body_string_with_args_headers": (lambda e, wid: {"args": {"body": json.dumps(e), "headers": {"webhook-id": wid}}}, True),
    "args_payload_object": (lambda e, wid: {"args": {"payload": e, "webhook_id": wid}}, True),
    "args_event_string": (lambda e, wid: {"args": {"event": json.dumps(e)}}, False),
    "top_level_type_timestamp_data": (lambda e, wid: {"type": e["type"], "timestamp": e["timestamp"], "data": e["data"], "webhook_id": wid}, True),
}


def make_life(tmp_path):
    fw = FakeWorld()
    L = Life(tmp_path, fw)
    L.call("submit_order", order_id="o1", run_id="run1", kind="new_product", product_id="p1", client_name="Client",
           request_text="charge desk", world=WORLD, virtual_now="2025-12-14T08:00:00Z")
    assert wait(lambda: L.core.order_status("o1")["state"] == "live")
    assert L.deliver("d1", {"account": "a1", "amount": 100}, "2025-12-14T08:05:00Z")["status"] == "handled"
    return L, fw, "E1"


def push(L, item):
    """Give an item to the runner and return the reply it produced."""
    L.runner.process_item(item)
    return [r for r in L.relay.replies if r["message_id"] == item["message_id"]][-1]


def handled(L):
    """How many times the desk handled a settlement event (it records one diagnostic per distinct event id)."""
    return len(L.store.diags("charge.settled"))


def stored_events(L):
    return L.store.db.execute("SELECT msg_id, body FROM webhook_events ORDER BY at").fetchall()


# ======================== every supported shape reaches the handler and pays at most once =================
@pytest.mark.parametrize("shape", list(SHAPES))
def test_each_shape_is_handled_once_through_the_full_path(tmp_path, shape):
    build, has_wid = SHAPES[shape]
    L, fw, eid = make_life(tmp_path)
    item = env("w1", **build(ev("charge.settled", SETTLED(eid)), "wh_1"))
    assert push(L, item) == {"message_id": "w1", "output": {"ok": True}}
    assert wait(lambda: handled(L) == 1)
    # the same message re-offered (same message id) and the same event again under a new message id
    push(L, item)
    push(L, env("w2", **build(ev("charge.settled", SETTLED(eid)), "wh_1")))
    time.sleep(0.4)
    assert handled(L) == 1                                                               # never handled twice
    assert len(stored_events(L)) == (1 if has_wid else 2)                                # a shared webhook id dedupes at acceptance
    assert all(json.loads(json.loads(e["body"])["raw"])["type"] == "charge.settled" for e in stored_events(L))
    assert stored_events(L)[0]["msg_id"] == ("wh_1" if has_wid else "w1")                # id order: header, envelope field, message id


def test_old_parser_rejected_the_args_wrapped_event_and_the_new_one_accepts_it():
    e = ev("charge.settled", SETTLED("E1"))
    it = parse_item(env("w1", args=e))

    def old_extract(item):          # the extraction as it was before this change (body/payload/event/data only)
        try:
            parsed = json.loads(item.body or "")
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) and parsed.get("type") else None

    assert old_extract(it) is None
    got = extract_webhook(it)
    assert got is not None and json.loads(got.body) == e and got.webhook_id == "w1"


def test_top_level_type_and_data_was_misread_by_the_old_parser(tmp_path):
    """Old behaviour: a top-level `data` was taken as the whole body, so `type` was lost."""
    data = SETTLED("E1")
    it = parse_item(env("w1", type="charge.settled", timestamp=TS, data=data))
    assert json.loads(it.body) == data and "type" not in json.loads(it.body)               # what the old _webhook would have parsed
    assert json.loads(extract_webhook(it).body) == ev("charge.settled", data)


# ======================== malformed items fail safely =======================================================
MALFORMED = {
    "args_event_without_data": {"args": {"type": "charge.settled", "timestamp": TS}},
    "args_event_data_not_an_object": {"args": {"type": "charge.settled", "timestamp": TS, "data": ["x"]}},
    "args_type_not_a_string": {"args": {"type": 7, "data": {}}},
    "args_empty_type": {"args": {"type": "", "data": {}}},
    "args_body_not_json": {"args": {"body": "not json"}},
    "args_body_without_type": {"args": {"body": json.dumps({"data": {}})}},
    "args_timestamp_not_a_string": {"args": {"type": "charge.settled", "timestamp": 5, "data": {}}},
    "top_level_data_only": {"data": SETTLED("E1")},
    "top_level_type_without_data": {"type": "charge.settled", "timestamp": TS},
    "nothing_at_all": {},
}


def test_top_level_type_equal_to_the_envelope_kind_is_not_an_event(tmp_path):
    """{kind: webhook, type: webhook, data: {...}} names no event: it is rejected (as before), not stored under type 'webhook'."""
    L, fw, eid = make_life(tmp_path)
    reply = push(L, env("k", type="webhook", data=SETTLED(eid)))
    assert reply["error"]["code"] == "bad_webhook_body" and "output" not in reply
    assert stored_events(L) == [] and L.store.diags("relay.webhook_bad_body") and not L.store.diags("webhook.unknown_type")
    assert extract_webhook(parse_item(env("k2", type="webhook", data=SETTLED(eid), timestamp=TS))) is None
    time.sleep(0.2)
    assert handled(L) == 0


@pytest.mark.parametrize("name", list(MALFORMED))
def test_malformed_webhook_items_fail_safely(tmp_path, name):
    L, fw, eid = make_life(tmp_path)
    n_effects = len(fw.effects)
    reply = push(L, env("bad", **MALFORMED[name]))
    assert reply["error"]["code"] == "bad_webhook_body" and "output" not in reply
    assert stored_events(L) == [] and L.store.diags("relay.webhook_bad_body")
    time.sleep(0.2)
    assert len(fw.effects) == n_effects and handled(L) == 0
    assert L.runner._row("bad")["state"] == "replied"                                      # answered, acked, never retried as new


def test_bad_body_diagnostic_lists_keys_but_no_values(tmp_path):
    L, fw, eid = make_life(tmp_path)
    push(L, env("bad", args={"note": "SHOULD-NOT-BE-LOGGED", "n": 1}))      # `note` is not a secret-looking key, so redact() would not mask it
    (d,) = L.store.diags("relay.webhook_bad_body")
    assert "note" in d["args_keys"] and "SHOULD-NOT-BE-LOGGED" not in json.dumps(d)


# ======================== run attribution is unchanged: the ACTIVE run, whatever run_id the item carries ===========
def test_item_run_id_is_ignored_and_the_active_run_gets_the_event(tmp_path):
    L, fw, eid = make_life(tmp_path)
    push(L, env("a", run_id="some-other-run", args=ev("charge.settled", SETTLED(eid))))
    assert wait(lambda: handled(L) == 1)
    assert json.loads(stored_events(L)[0]["body"])["run"] == "run1"
    push(L, env("b", run_id=None, args=ev("charge.settled", {"id": "x", "status": "settled"})))
    assert json.loads(L.store.db.execute("SELECT body FROM webhook_events WHERE msg_id='b'").fetchone()["body"])["run"] == "run1"


def test_event_naming_an_older_run_is_not_redirected_to_it(tmp_path):
    """run2 is active; an event carrying run1's id still goes to run2's desk."""
    L, fw, eid = make_life(tmp_path)
    L.call("submit_order", order_id="o2", run_id="run2", kind="new_product", product_id="p1", client_name="Client",
           request_text="charge desk", world=WORLD, virtual_now="2025-12-15T08:00:00Z")
    assert wait(lambda: L.core.order_status("o2")["state"] == "live")
    assert L.store.kv_get("active_run") == "run2"
    assert push(L, env("late", run_id="run1", args=ev("charge.settled", SETTLED(eid))))["output"] == {"ok": True}
    assert json.loads(stored_events(L)[0]["body"])["run"] == "run2"
    time.sleep(0.4)


def test_no_active_run_behaviour_is_unchanged_with_or_without_a_run_id(tmp_path):
    L = Life(tmp_path, FakeWorld())
    for mid, rid in (("u", "run1"), ("v", None)):
        reply = push(L, env(mid, run_id=rid, args=ev("charge.settled", SETTLED("E1"))))
        assert reply["error"]["code"] == "no_active_run" and stored_events(L) == []
    assert L.store.diags("relay.webhook_no_run")


def test_late_event_for_the_active_run_is_still_applied(tmp_path):
    L, fw, eid = make_life(tmp_path)
    time.sleep(0.5)                                                                         # long after the charge was made
    push(L, env("late", run_id="run1", args=ev("charge.settled", SETTLED(eid))))
    assert wait(lambda: handled(L) == 1)


# ======================== webhook id precedence ===========================================================
def test_webhook_id_precedence_and_validation():
    e = ev("x.y", {"k": 1})
    wid = lambda **f: extract_webhook(parse_item(env("m1", **f))).webhook_id
    assert wid(args={**e, "webhook_id": "env_id"}, headers={"webhook-id": "hdr_id"}) == "hdr_id"          # documented header first
    assert wid(args={**e, "webhook_id": "env_id", "headers": {"Webhook-Id": "args_hdr"}}) == "args_hdr"
    assert wid(args={**e, "headers": {"webhook-id": "args_hdr"}}, headers={"webhook-id": "top_hdr"}) == "top_hdr"
    assert wid(args={**e, "webhook_id": "env_id"}) == "env_id"                                            # then the envelope field
    assert wid(args=e, webhook_id="top_env") == "top_env"
    assert wid(args=e) == "m1"                                                                            # then the message id
    assert wid(args={**e, "webhook_id": "has spaces!"}) == "m1"                                           # an invalid id is not trusted
    assert wid(args={**e, "webhook_id": 5}) == "m1"


def test_earlier_shapes_keep_their_webhook_id_rules_exactly():
    """body/payload shapes: the top-level webhook-id header (any case) or the message id. Envelope fields are NOT consulted."""
    e = ev("x.y", {"k": 1})
    wid = lambda **f: extract_webhook(parse_item({"message_id": "m1", "kind": "webhook", **f})).webhook_id
    assert wid(body=json.dumps(e), headers={"Webhook-Id": "hdr"}) == "hdr"
    assert wid(body=json.dumps(e), webhook_id="env", args={"webhook_id": "env2", "headers": {"webhook-id": "ah"}}) == "m1"
    assert wid(payload=e) == "m1"


def test_existing_lenient_shape_is_unchanged():
    """The body/payload shapes that predate this change still accept an event with only a type."""
    got = extract_webhook(parse_item({"message_id": "w1", "kind": "webhook", "body": json.dumps({"type": "x"})}))
    assert got is not None and json.loads(got.body) == {"type": "x"} and got.webhook_id == "w1"
