"""Day counting uses the scenario's LOCAL (US Eastern) calendar date, not UTC.

`delivered_on` is "the local delivery date, day 0" and the shift runs 08:00-20:00 US Eastern, i.e. 13:00-01:00 UTC, so the evening
of local day N is already day N+1 in UTC. Counting in UTC makes the day-30/31 and day-60/61 boundaries one day early after 19:00 ET.
Assumed (not documented): the scenario's local zone is America/New_York (override: HALDEN_TZ).
"""
from datetime import date

import pytest

from harness.halden import adapters as ad
from harness.store import scope
from harness.vtime import delivered_date, local_date, parse_virtual
from tests.fakes import line, ticket
from tests.test_adversarial_probe import E  # noqa: F401  (fixture)

NIGHT_ET = "2025-12-15T00:30:00Z"       # 19:30 on Sunday 14 December in New York, still local day 14 (UTC says the 15th)
MORNING_ET = "2025-12-14T13:00:00Z"     # 08:00 on 14 December in New York (the shift start)


@pytest.mark.parametrize("virtual_now,expected", [
    ("2025-12-15T00:30:00Z", date(2025, 12, 14)),             # evening in New York
    ("2025-12-14T13:00:00Z", date(2025, 12, 14)),
    ("2025-12-14T05:00:00Z", date(2025, 12, 14)),             # 00:00 EST exactly
    ("2025-12-14T04:59:00Z", date(2025, 12, 13)),             # one minute earlier is still the 13th
    ("2025-12-14T19:30:00-05:00", date(2025, 12, 14)),        # an explicit New York offset
    ("2025-12-15T01:00:00+01:00", date(2025, 12, 14)),        # another offset: the instant is 19:00 ET on the 14th
    ("2025-12-14", date(2025, 12, 14)),                        # a bare date is already a local date
])
def test_local_date_of_a_virtual_instant(virtual_now, expected):
    assert local_date(virtual_now) == expected


def test_utc_would_have_been_a_day_ahead_in_the_evening():
    assert parse_virtual(NIGHT_ET).date() == date(2025, 12, 15) and local_date(NIGHT_ET) == date(2025, 12, 14)


def test_delivered_on_is_a_local_date_and_a_timestamp_is_converted():
    assert delivered_date("2025-11-14") == date(2025, 11, 14)
    assert delivered_date("2025-11-15T03:00:00Z") == date(2025, 11, 14)          # 22:00 ET on the 14th


def test_the_order_parser_keeps_delivered_on_as_given():
    o = ad.order_from_response({"order_id": "A", "delivered_on": "2025-11-14", "lines": [{"line_id": "L1", "name": "x", "paid": 100}]})
    assert o.delivered == date(2025, 11, 14)


def test_scenario_timezone_can_be_overridden(monkeypatch):
    monkeypatch.setenv("HALDEN_TZ", "UTC")
    assert local_date(NIGHT_ET) == date(2025, 12, 15)


def run(E_, delivered, virtual_now, tid="T1", order="A-D"):
    fw, st, d = E_
    fw.add_order(order, "d@x.com", delivered, [line("L1", "Rain jacket", 18000)])
    d.handle_ticket("r-" + tid, ticket(tid, "Rain jacket, tags on, too big. I want my money back.", order=order), virtual_now)
    return fw, st


@pytest.mark.parametrize("delivered,virtual_now,outcome", [
    ("2025-11-14", NIGHT_ET, "refund"),        # day 30 locally (UTC would say 31 and offer credit instead)
    ("2025-11-13", NIGHT_ET, "credit_offer"),  # day 31
    ("2025-11-14", "2025-12-15T05:30:00Z", "credit_offer"),    # 00:30 ET on the 15th: day 31
    ("2025-10-15", NIGHT_ET, "credit_offer"),  # day 60 locally: still inside the late window (UTC would say 61)
    ("2025-10-14", NIGHT_ET, "declined"),      # day 61
    ("2025-11-14", MORNING_ET, "refund"),      # day 30 at the start of the shift
])
def test_return_window_boundaries_follow_the_local_day(E, delivered, virtual_now, outcome):
    fw, st = run(E, delivered, virtual_now)
    refunds = [e[2]["amount"] for e in fw.effects_of("payments_refund")]
    state = st.get_ticket(scope("run1", "T1"))["state"]
    if outcome == "refund":
        assert refunds == [17200]
    elif outcome == "credit_offer":
        assert refunds == [] and state == "offered"
    else:
        assert refunds == [] and state == "decided" and "Declined" in st.get_ticket(scope("run1", "T1"))["data"]["summary"]


def test_the_ticket_text_sees_the_same_local_day(E):
    fw, st = run(E, "2025-11-14", NIGHT_ET)
    assert [e[2]["amount"] for e in fw.effects_of("payments_refund")] == [17200] and "R1" in fw.effects_of("payments_refund")[0][2]["reason"]
