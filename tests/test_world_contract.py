"""Our calls against the world's REAL callable interface.

Sources (docs/WORLD_CONTRACT.md): the captured live tools/list (tests/fixtures/halden_world_tools.json, 22 tools), Sim Hours' "Factory
contract v1 & schema guide" and the World Viewer component pages. Names and arguments of the first two agree exactly; the viewer's
operation names helpdesk_set_ticket_status / payments_refund_line / payments_credit_line are NOT callable.
Response SHAPES (get_order, find_orders, tickets) are documented only in prose, so the parsers are tested against each plausible
reading, not against a captured payload (none exists yet).
"""
import json
import pathlib
import re
from decimal import Decimal as D

import jsonschema
import pytest

from harness.halden import adapters as ad
from harness.halden.desk import APPROVAL_CHANNEL, Desk
from harness.store import Store, scope
from tests.fakes import REAL_TOOLS, FakeWorld, line, ticket
from tests.test_adversarial_probe import D14, E, money  # noqa: F401  (E is a fixture)

VIEWER_ONLY = {"helpdesk_set_ticket_status", "payments_refund_line", "payments_credit_line"}
ROOT = pathlib.Path(__file__).resolve().parent.parent


# ======================== names and argument sets ===========================================================
def test_the_real_tool_list_is_the_guides_exactly_and_viewer_names_are_not_callable():
    assert len(REAL_TOOLS) == 22 and not (VIEWER_ONLY & set(REAL_TOOLS))
    for name in ("helpdesk_set_status", "payments_refund", "payments_credit"):
        assert name in REAL_TOOLS


def test_no_viewer_only_operation_name_is_used_anywhere_in_the_harness():
    src = "\n".join(p.read_text() for p in (ROOT / "harness").rglob("*.py"))
    assert not [n for n in VIEWER_ONLY if n in src]


def test_the_13_reported_mismatches_are_gone():
    assert ad.schema_mismatches(REAL_TOOLS) == []


@pytest.mark.parametrize("tool", sorted(ad.EXPECTED_ARGS))
def test_expected_args_are_exactly_the_schemas_properties(tool):
    props = set(REAL_TOOLS[tool]["properties"])
    sent = set(ad.EXPECTED_ARGS[tool]) | ({"idempotency_key"} if tool in ad.WITH_KEY else set())
    assert sent == props and set(REAL_TOOLS[tool]["required"]) <= sent                    # nothing missing, nothing forbidden


def test_every_mutating_world_tool_takes_an_idempotency_key():
    mutating = {t for t, s in REAL_TOOLS.items() if "idempotency_key" in s["properties"]}
    assert mutating == ad.WITH_KEY | {"teamchat_post"}


@pytest.mark.parametrize("name,args", [
    ("helpdesk_reply", ad.reply_args("T1", "hello")), ("helpdesk_note", ad.note_args("T1", "note")),
    ("helpdesk_customer_returns", ad.returns_args("c1", 90)), ("payments_find_orders", ad.find_orders_args("a@b.c")),
    ("payments_refund", ad.refund_args("A-1", "L1", 17200, "R1")), ("payments_credit", ad.credit_args("A-1", "L1", 15200, "c1", "R5")),
    ("payments_exchange", ad.exchange_args("A-1", "L1", "SKU-1")),
    ("teamchat_request_approval", ad.approval_args("refund-approvals", 41200, "T2", "refund $412 on ticket T2")),
])
def test_every_builder_produces_arguments_the_real_schema_accepts(name, args):
    jsonschema.validate({**args, **({"idempotency_key": "k"} if name in ad.WITH_KEY else {})}, REAL_TOOLS[name])


def test_approval_channel_has_no_hash():
    assert APPROVAL_CHANNEL == "refund-approvals" and not APPROVAL_CHANNEL.startswith("#")


def test_arguments_the_real_schema_rejects_are_caught_by_the_fake_world(tmp_path):
    fw = FakeWorld(); w = fw.pair()
    with pytest.raises(AssertionError, match="real schema"):
        w.call("helpdesk_reply", {"ticket_id": "T1", "body": "old argument name"}, key="k")
    with pytest.raises(AssertionError, match="real schema"):
        w.call("payments_refund", {"order_id": "A", "line_id": "L1", "amount": 1}, key="k")        # no reason


# ======================== what the desk really sends ==========================================================
def sent(fw, tool):
    return [c[2] for c in fw.calls if c[1] == tool and c[0] == "A"]


def test_refund_reply_note_and_returns_calls_use_the_real_argument_names(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T1", "Order A-1001. Tags on, too big, want my money back.", order="A-1001"), D14)
    (rf,) = sent(fw, "payments_refund")
    assert set(rf) == {"order_id", "line_id", "amount", "reason", "idempotency_key"} and rf["amount"] == 17200 and "R1" in rf["reason"]
    assert all(set(r) == {"ticket_id", "text", "idempotency_key"} for r in sent(fw, "helpdesk_reply"))
    assert all(set(r) == {"ticket_id", "status", "idempotency_key"} for r in sent(fw, "helpdesk_set_status"))
    assert [set(r) for r in sent(fw, "helpdesk_customer_returns")] == [{"customer", "days"}]


def test_approval_request_uses_subject_and_reason_and_the_channel_without_hash(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    (ap,) = sent(fw, "teamchat_request_approval")
    assert set(ap) == {"channel", "subject", "amount", "reason", "idempotency_key"}
    assert (ap["channel"], ap["subject"], ap["amount"]) == ("refund-approvals", "T2", 41200) and "412" in ap["reason"]


# ======================== payments_find_orders answers with IDS ===========================================
@pytest.mark.parametrize("shape", ["order_ids", "orders_ids", "bare_list", "objects"])
def test_order_search_by_email_resolves_ids_to_the_order(E, shape):
    fw, st, d = E
    fw.find_shape = shape
    d.handle_ticket("r1", ticket("T1", "Rain jacket, tags on, too big. I want my money back.", email="e1@x.com"), D14)
    assert [c[2]["query"] for c in fw.calls if c[1] == "payments_find_orders"] == ["e1@x.com"]
    assert [e[2]["amount"] for e in fw.effects_of("payments_refund")] == [17200]
    if shape != "objects":                                     # ids need one payments_get_order to read the order
        assert any(c[1] == "payments_get_order" and c[2]["order_id"] == "A-1001" for c in fw.calls)


def test_order_search_with_two_orders_asks_instead_of_guessing(E):
    fw, st, d = E
    fw.add_order("A-1011", "e1@x.com", "2025-12-02", [line("L1", "Gloves", 2000)])
    d.handle_ticket("r1", ticket("T1", "I want my money back.", email="e1@x.com"), D14)
    assert fw.effects_of("payments_refund") == [] and fw.effects_of("helpdesk_reply")


# ======================== shipping is its own line (SHIP) ==================================================
RAW_LINE = {"line_id": "L1", "name": "Headlamp", "price_paid": 4500, "final_sale": False, "amount_refunded": 0}
SHIP_LINE = {"line_id": "SHIP", "name": "Shipping", "price_paid": 695, "amount_refunded": 0}
BASE = {"order_id": "A-1", "customer_email": "x@y.z", "delivered_at": "2025-12-05"}


@pytest.mark.parametrize("name,order,fee", [
    ("ship_line_among_lines", {**BASE, "lines": [RAW_LINE, SHIP_LINE]}, "6.95"),
    ("shipping_fee_field", {**BASE, "lines": [RAW_LINE], "shipping_fee": 695}, "6.95"),
    ("shipping_integer_field", {**BASE, "lines": [RAW_LINE], "shipping": 695}, "6.95"),
    ("shipping_object", {**BASE, "lines": [RAW_LINE], "shipping": {"price_paid": 695, "amount_refunded": 0}}, "6.95"),
    ("shipping_line_object", {**BASE, "lines": [RAW_LINE], "shipping_line": {"line_id": "SHIP", "price_paid": 695}}, "6.95"),
    ("no_shipping", {**BASE, "lines": [RAW_LINE]}, "0"),
])
def test_order_parser_reads_shipping_in_every_documented_form_and_never_as_a_product(name, order, fee):
    o = ad.order_from_response(order)
    assert o.shipping_fee == D(fee) and [l.line_id for l in o.lines] == ["L1"]


def test_shipping_refunded_so_far_is_read_from_the_ship_line():
    o = ad.order_from_response({**BASE, "lines": [RAW_LINE, {**SHIP_LINE, "amount_refunded": 300}]})
    assert o.shipping_refunded == D("3.00")


def test_a_ship_only_order_has_no_product_line():
    with pytest.raises(ad.AdapterError):
        ad.order_from_response({**BASE, "lines": [SHIP_LINE]})


def e4(env_):
    fw, st, d = env_
    d.handle_ticket("r1", ticket("T4", "The headlamp arrived defective.", order="A-1004"), D14)
    d.handle_ticket("r2", ticket("T4", "No thanks, I don't want a replacement, refund me instead", order="A-1004"), D14)
    return fw, st, d


def test_e4_refund_with_shipping_is_two_refunds_each_within_its_line(E):
    fw, st, d = e4(E)
    lines = [(e[2]["line_id"], e[2]["amount"]) for e in fw.effects_of("payments_refund")]
    assert lines == [("L1", 4500), ("SHIP", 695)] and sum(a for _, a in lines) == 5195
    keys = [e[1] for e in fw.effects_of("payments_refund")]
    assert len(set(keys)) == 2                                      # one idempotency key per line
    assert all("Returns policy" in e[2]["reason"] for e in fw.effects_of("payments_refund"))


def test_e4_split_refund_is_exactly_once_on_replay_and_resumes_after_a_crash_between_the_two(E):
    fw, st, d = E
    fw.fail["payments_refund"] = ["pass", "503", "503", "503", "503", "503"]            # first line goes through, shipping keeps failing
    fw.fail["payments_refund"][0] = None
    try:
        e4(E)
    except Exception:
        pass
    assert [e[2]["line_id"] for e in fw.effects_of("payments_refund")] == ["L1"]
    fw.fail["payments_refund"] = []
    d.retry_pending(); d.retry_pending()
    assert [(e[2]["line_id"], e[2]["amount"]) for e in fw.effects_of("payments_refund")] == [("L1", 4500), ("SHIP", 695)]
    d.handle_ticket("r3", {"ticket_id": "T4", "order_id": "A-1004"}, D14)
    assert len(fw.effects_of("payments_refund")) == 2


def test_refund_within_the_product_line_stays_a_single_call(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T1", "Order A-1001. Tags on, too big, want my money back.", order="A-1001"), D14)
    assert [(e[2]["line_id"], e[2]["amount"]) for e in fw.effects_of("payments_refund")] == [("L1", 17200)]


def test_a_refund_beyond_line_and_shipping_goes_to_a_person_not_to_the_world(E):
    fw, st, d = E
    fw.orders["A-1004"]["lines"][-1]["amount_refunded"] = 695                            # the shipping fee was already refunded in full
    d.handle_ticket("r1", ticket("T4", "The headlamp arrived defective.", order="A-1004"), D14)
    d.handle_ticket("r2", ticket("T4", "No thanks, I don't want a replacement, refund me instead", order="A-1004"), D14)
    assert fw.effects_of("payments_refund") == []
    assert st.get_ticket(scope("run1", "T4"))["state"] == "handed"


# ======================== credit customer, exchange sku ===================================================
def test_credit_goes_to_the_ticket_customer_for_a_gift_and_carries_a_reason(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T7", "A gift, not used, does not fit.", order="A-1007", email="friend@x.com"), D14)
    (cr,) = sent(fw, "payments_credit")
    assert cr["customer"] == "friend@x.com" and cr["amount"] == 8200 and cr["reason"] and cr["line_id"] == "L1"


def test_credit_goes_to_the_orders_customer_id_when_it_has_one(E):
    fw, st, d = E
    fw.orders["A-1003"]["customer_id"] = "cust-3"
    d.handle_ticket("r1", ticket("T3", "Order A-1003. Unused.", order="A-1003", email="e3@x.com"), D14)
    d.handle_ticket("r2", _reply(fw, "T3", "I'll take the store credit.", "A-1003"), D14)
    assert [c["customer"] for c in sent(fw, "payments_credit")] == ["cust-3"]


def _reply(fw, tid, text, order):
    fw.tickets[tid] = {"text": text, "order": order}
    return {"ticket_id": tid, "order_id": order}


def test_exchange_sends_the_order_lines_sku(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T3", "Order A-1003. Unused.", order="A-1003"), D14)
    d.handle_ticket("r2", _reply(fw, "T3", "I would like an exchange please.", "A-1003"), D14)
    (ex,) = sent(fw, "payments_exchange")
    assert set(ex) == {"order_id", "line_id", "sku", "idempotency_key"} and ex["sku"] == fw.orders["A-1003"]["lines"][0]["sku"]


def test_exchange_with_no_sku_on_the_line_goes_to_a_person(E):
    fw, st, d = E
    del fw.orders["A-1003"]["lines"][0]["sku"]
    d.handle_ticket("r1", ticket("T3", "Order A-1003. Unused.", order="A-1003"), D14)
    d.handle_ticket("r2", _reply(fw, "T3", "I would like an exchange please.", "A-1003"), D14)
    assert fw.effects_of("payments_exchange") == [] and st.get_ticket(scope("run1", "T3"))["state"] == "handed"


# ======================== asynchronous settlement =========================================================
def test_refund_settled_after_the_fact_is_recorded_and_a_failed_one_flags_the_split_refund_steps(E):
    """Refunds settle ~30 virtual minutes later (refund.settled). The refund step's recorded id is what a failure is matched on."""
    fw, st, d = e4(E)
    refund_ids = [json.loads(r["response"])["id"] for r in st.db.execute("SELECT response FROM steps WHERE action='refund' ORDER BY at")]
    assert len(refund_ids) == 2
    assert d.handle_refund_settled({"refund_id": refund_ids[0], "order_id": "A-1004", "amount": 4500, "status": "settled"}) == "recorded"
    assert d.handle_refund_settled({"refund_id": refund_ids[1], "order_id": "A-1004", "amount": 695, "status": "failed"}) == "flagged"
    states = {json.loads(r["response"])["id"]: r["state"] for r in st.db.execute("SELECT response, state FROM steps WHERE action='refund'")}
    assert states == {refund_ids[0]: "DONE", refund_ids[1]: "NEEDS_REVIEW"}
