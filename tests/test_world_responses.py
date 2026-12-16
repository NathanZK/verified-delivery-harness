"""How the code reads what the world ANSWERS (the arguments are covered by test_world_contract.py).

Evidence behind these tests:
* tests/fixtures/captured_world_responses.json: the live `view` and `ask_person` answers of Halden Trail run 01a27b95 (the
  mechanism catalogue and event log trimmed). Both are wrapped as {ok, data, error, grade}.
* The live tool descriptions: payments_get_order = customer, email, delivered_on, gift, dispute_open and lines (line_id, sku, name,
  paid, list_price, final_sale, kit parts, refunded, credited, remaining); helpdesk_get_ticket carries the customer id;
  payments_replacement is REFUSED when out of stock (out_of_stock); refunds above a line's remainder are refused (exceeds_remaining).
Service answers (orders, tickets, refunds) have still never been captured: tests/fakes.py follows the descriptions, which is an
assumption about the exact JSON.
"""
import json
import pathlib
from decimal import Decimal as D

import pytest

from harness.halden import adapters as ad
from harness.halden.policy import Outcome
from harness.store import scope
from harness.world import Refused, Unavailable, unwrap
from tests.fakes import FakeWorld, line, ticket
from tests.test_adversarial_probe import D14, E, kit, money  # noqa: F401  (E is a fixture)
from tests.test_pipeline_interim import Env

CAPTURED = json.loads((pathlib.Path(__file__).parent / "fixtures" / "captured_world_responses.json").read_text())


# ======================== the {ok, data, error, grade} wrapper =============================================
def test_captured_live_answers_are_wrapped_and_unwrap_to_their_data():
    v, a = CAPTURED["view"], CAPTURED["ask_person"]
    assert set(v) == {"ok", "data", "error", "grade"} and set(a) == {"ok", "data", "error", "grade"}
    assert [p["id"] for p in unwrap(v)["personas"]] == ["rosa", "tomas", "ivy", "sam"]       # not at the top level of the raw answer
    assert "personas" not in v and unwrap(a)["persona_id"] == CAPTURED["ask_person_persona"] and "R10" in unwrap(a)["reply"]


@pytest.mark.parametrize("raw,expected", [
    ({"ok": True, "data": {"a": 1}, "error": None, "grade": None}, {"a": 1}),
    ({"ok": True, "data": None, "error": None}, {}),
    ({"ok": True, "data": ["A-1"], "error": None}, {"result": ["A-1"]}),
    ({"ok": True}, {"ok": True}),                                               # not a wrapper: left alone
    ({"id": "X1", "amount": 5}, {"id": "X1", "amount": 5}),
    ([1, 2], [1, 2]),
])
def test_unwrap_returns_data_and_leaves_other_shapes_alone(raw, expected):
    assert unwrap(raw) == expected


def test_ok_false_is_a_refusal_with_its_code_and_a_5xx_is_unavailable():
    with pytest.raises(Refused, match="exceeds_remaining"):
        unwrap({"ok": False, "data": None, "error": {"code": "exceeds_remaining", "message": "line has 130.00 left"}, "grade": None})
    with pytest.raises(Refused, match="plain text error"):
        unwrap({"ok": False, "error": "plain text error"})
    with pytest.raises(Unavailable):
        unwrap({"ok": False, "error": {"code": "service_unavailable", "message": "503"}})


@pytest.mark.parametrize("style", ["error", "wrapper"])
def test_a_refused_refund_is_a_hand_off_not_a_success_in_both_refusal_styles(E, style):
    fw, st, d = E
    fw.refusal_style = style
    fw.fail["payments_refund"] = ["refuse"]
    d.handle_ticket("r1", ticket("T1", "Order A-1001. Tags on, too big, want my money back.", order="A-1001"), D14)
    assert st.get_ticket(scope("run1", "T1"))["state"] == "handed" and fw.effects_of("payments_refund") == []
    assert not [e for e in fw.effects_of("helpdesk_reply") if "refunded" in e[2]["text"]]       # never says "We have refunded"


# ======================== the ticket's customer id =========================================================
def test_ticket_customer_id_is_read():
    r = ad.ticket_from_get({"ticket_id": "T1", "customer": "C-77", "order_id": "A-1", "channel": "email", "text": "hi", "status": "open",
                            "replies": 0, "merged_into": None}, "T1")
    assert (r.customer, r.order_number, r.text) == ("C-77", "A-1", "hi")
    assert ad.ticket_from_get({"ticket": {"customer_id": "C-5"}, "text": "x"}, "T").customer == "C-5"
    assert ad.ticket_from_get({"customer": {"email": "a@b.c"}, "text": "x"}, "T").customer is None       # a dict is not an id


def test_gift_credit_goes_to_the_ticket_customer_not_the_buyer(E):
    fw, st, d = E
    fw.add_order("A-1007", "buyer@x.com", "2025-12-04", [line("L1", "Fleece", 9000)], gift=True, customer_id="C-BUYER")
    d.handle_ticket("r1", ticket("T7", "A gift, unused, doesn't fit.", order="A-1007", customer="C-RECIPIENT"), D14)
    (cr,) = [c[2] for c in fw.calls if c[1] == "payments_credit"]
    assert cr["customer"] == "C-RECIPIENT" and cr["amount"] == 8200


def test_returns_count_asks_about_the_ticket_customer(E):
    """helpdesk_customer_returns takes the customer id 'as on the ticket' (here a gift recipient, not the order's buyer)."""
    fw, st, d = E
    fw.add_order("A-1010x", "buyer@x.com", "2025-12-04", [line("L1", "Trail shoes", 9000)], customer_id="C-ORDER", gift=True)
    fw.returns["C-TICKET"] = 4                                                          # the recipient has returned four items in 90 days
    d.handle_ticket("r1", ticket("T9", "Too small.", order="A-1010x", customer="C-TICKET"), D14)
    assert [c[2]["customer"] for c in fw.calls if c[1] == "helpdesk_customer_returns"] == ["C-TICKET"]
    assert st.get_ticket(scope("run1", "T9"))["state"] == "handed" and fw.effects_of("payments_refund") == []             # R11: more than three


def test_a_ticket_with_no_order_number_finds_the_order_by_customer_id(E):
    fw, st, d = E
    fw.add_order("A-1020", "who@x.com", "2025-12-04", [line("L1", "Fleece", 9000)], customer_id="C-WHO")
    d.handle_ticket("r1", ticket("T20", "Fleece, tags on, too big. Please refund.", customer="C-WHO"), D14)
    assert [c[2]["query"] for c in fw.calls if c[1] == "payments_find_orders"] == ["C-WHO"]
    assert [e[2]["amount"] for e in fw.effects_of("payments_refund")] == [8200]


# ======================== out of stock is a REFUSAL ========================================================
@pytest.mark.parametrize("style", ["error", "wrapper"])
def test_a_refused_out_of_stock_replacement_leads_to_the_r3_refund(E, style):
    fw, st, d = E
    fw.add_order("A-1004", "e4@x.com", "2025-12-05", [line("L1", "Headlamp", 4500)], shipping=695) if "A-1004" not in fw.orders else None
    fw.stock_out, fw.refusal_style = True, style
    d.handle_ticket("r1", ticket("T4", "The headlamp arrived defective.", order="A-1004"), D14)
    assert [(e[2]["line_id"], e[2]["amount"]) for e in fw.effects_of("payments_refund")] == [("L1", 4500), ("SHIP", 695)]
    assert fw.effects_of("payments_label") == [] and st.get_ticket(scope("run1", "T4"))["state"] != "handed"
    n = len(fw.calls)
    d.handle_ticket("r2", {"ticket_id": "T4", "order_id": "A-1004"}, D14)
    d.retry_pending()
    assert len(fw.effects_of("payments_refund")) == 2 and len([c for c in fw.calls if c[1] == "payments_replacement"]) == 1


# ======================== kit parts, credited and remaining ================================================
def e9(E_, key):
    fw, st, d = E_
    l = kit("L1"); l[key] = l.pop("kit_parts")
    fw.add_order("A-1009x", "e9@x.com", "2025-12-02", [l])
    d.handle_ticket("r1", ticket("T9", "Order A-1009x. Returning the unused pan only."), D14)
    return fw


@pytest.mark.parametrize("key", ["kit_parts", "parts", "kit_items", "components", "pieces"])
def test_kit_parts_are_found_under_any_key_that_lists_priced_parts(E, key):
    fw = e9(E, key)
    assert [e[2]["amount"] for e in fw.effects_of("payments_refund")] == [4343]            # 120 x 60/140 = 51.43 less the 8 label


def test_a_kit_whose_parts_cannot_be_read_is_never_paid_as_a_plain_line():
    with pytest.raises(ad.AdapterError):
        ad.order_from_response({"order_id": "A", "delivered_on": "2025-12-02", "lines": [
            {"line_id": "L1", "name": "Cook kit", "paid": 12000, "pieces": [{"name": "pan", "list_price": 6000}],
             "extra_priced": [{"name": "pot", "list_price": 8000}]}]})
    with pytest.raises(ad.AdapterError):
        ad.order_from_response({"order_id": "A", "delivered_on": "2025-12-02", "lines": [
            {"line_id": "L1", "name": "Cook kit", "paid": 12000, "kit_parts": [{"name": "pan", "list_price": "six"}]}]})


def test_the_world_remaining_caps_the_refund_so_credits_count(E):
    fw, st, d = E
    fw.orders["A-1001"]["lines"][0]["credited"] = 5000                    # $50 of store credit already given on the line
    d.handle_ticket("r1", ticket("T1", "Order A-1001. Tags on, too big, want my money back.", order="A-1001"), D14)
    assert [e[2]["amount"] for e in fw.effects_of("payments_refund")] == [13000]          # R6: never more than what is left ($130)


def test_order_parser_reads_the_documented_fields():
    o = ad.order_from_response({"order_id": "A-9", "customer": "C-1", "email": "a@b.c", "delivered_on": "2025-12-05", "gift": True,
        "dispute_open": True, "lines": [{"line_id": "L1", "sku": "S1", "name": "Tent", "paid": 40000, "list_price": 42000, "final_sale": True,
        "refunded": 1000, "credited": 2000, "remaining": 37000}, {"line_id": "SHIP", "paid": 695, "refunded": 0, "credited": 0, "remaining": 695}]})
    l = o.lines[0]
    assert (o.customer, o.email, o.is_gift, o.open_dispute, str(o.delivered)) == ("C-1", "a@b.c", True, True, "2025-12-05")
    assert (l.line_id, l.sku, l.price_paid, l.final_sale, l.already_refunded, l.remaining) == ("L1", "S1", D("400"), True, D("10"), D("370"))
    assert o.shipping_fee == D("6.95")
    pl = ad.pick_line(o, "my tent")
    assert pl.price_paid - pl.already_refunded == D("370")                # the policy sees the world's remainder (refunds and credits)
