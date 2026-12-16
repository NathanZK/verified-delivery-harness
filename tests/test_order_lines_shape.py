"""payments_get_order as the world really answers it (Sim Hours practice run 01a27f23): `order.lines` is an OBJECT keyed by line, not a list.

The recorded structures (key names and value types, as harness.shape.structure() wrote them) are in tests/fixtures/recorded_get_order_01a27f23.json.
The world's VALUES were not recorded, so the samples below carry invented values; a test pins that each sample has exactly the recorded structure.
Before the fix, parsing the recorded shape raised AttributeError: 'str' object has no attribute 'values' (313 times in the run).
"""
import json
import pathlib
from decimal import Decimal as D

import pytest

from harness.halden import adapters as ad
from harness.shape import structure
from harness.world import peel_action

REC = json.loads((pathlib.Path(__file__).parent / "fixtures" / "recorded_get_order_01a27f23.json").read_text())["structures"]


def order(lines, **kw):
    return {"id": "HO-101", "customer": "cust-101", "email": "jordan@example.net", "delivered_on": "2025-12-01", "gift": False, "dispute_open": False,
            "lines": lines, **kw}


PLAIN = {"L-1": {"line_id": "L-1", "sku": "SKU1", "name": "Trail boots", "qty": 1, "paid": 12000, "list_price": 14000, "final_sale": False,
                 "parts": [], "refunded": 2000, "credited": 1000, "remaining": 9000}}
KIT = {"L-2": {"line_id": "L-2", "sku": "KIT1", "name": "Camp kit", "qty": 1, "paid": 9000, "list_price": 10000, "final_sale": True,
               "parts": [{"part_id": "P1", "name": "Stove", "list_price": 6000}, {"part_id": "P2", "name": "Lantern", "list_price": 4000}],
               "refunded": 0, "credited": 0, "remaining": 9000}}


def test_the_samples_have_exactly_the_recorded_structure():
    plain = order(PLAIN)
    kit = order(KIT, email="a.very.long.customer.address@example-mail-provider.net")        # 21-200 characters, as recorded
    assert structure({"order": plain}) == REC["plain_line_order"]["adapter_input"]
    assert structure({"order": kit}) == REC["kit_line_order"]["adapter_input"]


def test_the_recorded_wrapper_is_peeled_to_the_order_the_adapter_reads():
    wrapped = {"status": "ok", "replayed": False, "tool": "payments_get_order", "response": {"order": order(PLAIN)}}
    assert structure(wrapped)["response"] == REC["plain_line_order"]["unwrapped"]["response"]
    assert ad.order_from_response(peel_action(wrapped, "payments_get_order")).lines[0].line_id == "L-1"


def test_an_order_whose_lines_are_an_object_is_parsed_and_every_field_survives():
    o = ad.order_from_response({"order": order(PLAIN)})
    assert (o.order_id, o.customer, o.email, o.is_gift, o.open_dispute) == ("HO-101", "cust-101", "jordan@example.net", False, False)
    assert str(o.delivered) == "2025-12-01" and len(o.lines) == 1
    ln = o.lines[0]
    assert (ln.line_id, ln.sku, ln.name, ln.final_sale) == ("L-1", "SKU1", "Trail boots", False)
    assert (ln.price_paid, ln.already_refunded, ln.remaining) == (D("120"), D("20"), D("90")) and ln.kit_parts == ()


def test_the_line_id_is_the_lines_own_field_and_falls_back_to_its_key():
    keyed = {"A-1": {k: v for k, v in PLAIN["L-1"].items() if k != "line_id"}}
    assert ad.order_from_response({"order": order(keyed)}).lines[0].line_id == "A-1"
    assert ad.order_from_response({"order": order({"other-key": PLAIN["L-1"]})}).lines[0].line_id == "L-1"


def test_a_lines_own_id_field_is_never_overridden_by_its_key():
    own = {"K1": {"id": "X-9", "name": "n", "paid": 100}}
    assert ad.order_from_response({"order": order(own)}).lines[0].line_id == "X-9"          # the same id the list shape would have used


@pytest.mark.parametrize("lines", [[{"name": "a", "paid": 100}, {"name": "b", "paid": 200}], [PLAIN["L-1"], PLAIN["L-1"]]])
def test_a_list_with_missing_or_repeated_line_ids_is_refused_because_a_refund_could_hit_the_wrong_line(lines):
    with pytest.raises(ad.AdapterError, match="share one line id"):
        ad.order_from_response({"order": order(lines)})


def test_kit_parts_and_their_list_prices_are_read_from_the_parts_list():
    ln = ad.order_from_response({"order": order(KIT)}).lines[0]
    assert ln.kit_parts == (("Stove", D("60")), ("Lantern", D("40"))) and ln.final_sale is True
    picked = ad.pick_line(ad.order_from_response({"order": order(KIT)}), "the stove arrived broken")
    assert picked.line_id == "L-2" and picked.part_list_price == D("60") and picked.kit_list_total == D("100")


def test_the_remaining_refundable_balance_is_the_worlds_remaining_not_paid_minus_refunded():
    o = ad.order_from_response({"order": order(PLAIN)})           # paid 120.00, refunded 20.00, credited 10.00, remaining 90.00
    assert ad.pick_line(o, "boots").already_refunded == D("30")     # refunds AND credits already given


def test_a_list_of_lines_still_parses_to_the_same_order():
    as_list = ad.order_from_response({"order": order(list(PLAIN.values()))})
    assert as_list == ad.order_from_response({"order": order(PLAIN)})


def test_several_lines_in_an_object_all_arrive_in_order():
    two = {**PLAIN, **KIT}
    assert [l.line_id for l in ad.order_from_response({"order": order(two)}).lines] == ["L-1", "L-2"]


@pytest.mark.parametrize("lines", [
    {"L-1": "not an object"},                                      # the original crash: a string where a line was expected
    ["L-1"],
    {"L-1": None},
    {"L-1": {**PLAIN["L-1"]}, "L-2": {**PLAIN["L-1"]}},            # two entries claiming the same line id
    "L-1", 5, True,                                                 # neither a list nor an object
    {"L-1": {**PLAIN["L-1"], "parts": ["Stove"]}},                 # a part that is not an object
    {"L-1": {**PLAIN["L-1"], "paid": "n/a"}},                      # money that is not whole cents
])
def test_malformed_or_unsupported_lines_fail_with_an_adapter_error_never_a_crash_or_a_guess(lines):
    with pytest.raises(ad.AdapterError):
        ad.order_from_response({"order": order(lines)})


@pytest.mark.parametrize("lines", [{}, []])
def test_an_order_with_no_lines_is_still_refused(lines):
    with pytest.raises(ad.AdapterError, match="no lines"):
        ad.order_from_response({"order": order(lines)})
