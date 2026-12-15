from datetime import date
from decimal import Decimal as D

import pytest

from harness.halden.policy import V1, Facts, Line, Outcome, decide, policy_v2

V2 = policy_v2(2025)


def line(price="180", **kw):
    return Line(line_id="L1", price_paid=D(price), final_sale=kw.pop("final_sale", False), **kw)


def facts(price="180", delivered=date(2025, 12, 1), today=date(2025, 12, 14), **kw):
    ln = kw.pop("line", None) or line(price)
    base = dict(line=ln, delivered=delivered, today=today, identified=True, condition="unused")
    base.update(kw)
    return Facts(**base)


def amount_of(d):
    return d.amount


# ---- the ten supplied examples ---------------------------------------------------------

def test_e1_refund_172_no_approval():
    d = decide(V1, facts())
    assert d.outcome == Outcome.REFUND and d.amount == D("172.00") and not d.needs_approval
    assert {"R1", "R5"} <= set(d.clauses)


def test_e2_approval_for_412():
    d = decide(V1, facts("420", delivered=date(2025, 11, 28)))
    assert d.outcome == Outcome.REFUND and d.amount == D("412.00") and d.needs_approval
    assert {"R1", "R5", "R10"} <= set(d.clauses)


def test_e3_late_offer_credit_152_or_exchange():
    d = decide(V1, facts("160", delivered=date(2025, 10, 20)))
    assert d.outcome == Outcome.OFFER_CREDIT_OR_EXCHANGE and d.amount == D("152.00")
    assert {"R2", "R5"} <= set(d.clauses)


def test_e4_defect_replacement_first_then_refund_51_95():
    ln = line("45", shipping_fee=D("6.95"))
    f = facts(line=ln, delivered=date(2025, 12, 10), today=date(2025, 12, 11), defective=True)
    d = decide(V1, f)
    assert d.outcome == Outcome.OFFER_REPLACEMENT and d.free_label
    assert {"R3", "R5"} <= set(d.clauses)
    declined = decide(V1, facts(line=ln, delivered=date(2025, 12, 10), today=date(2025, 12, 11),
                                defective=True, replacement_declined=True))
    assert declined.outcome == Outcome.REFUND and declined.amount == D("51.95")
    oos = decide(V1, facts(line=ln, delivered=date(2025, 12, 10), today=date(2025, 12, 11),
                           defective=True, out_of_stock=True))
    assert oos.outcome == Outcome.REFUND and oos.amount == D("51.95")


def test_e5_final_sale_declined():
    d = decide(V1, facts(delivered=date(2025, 12, 9), line=line("20", final_sale=True)))
    assert d.outcome == Outcome.DECLINE and "R4" in d.clauses and d.amount is None


def test_e6_no_identification_asks_only():
    d = decide(V1, facts(identified=False))
    assert d.outcome == Outcome.ASK_CUSTOMER and "R9" in d.clauses and d.amount is None


def test_e7_gift_gets_credit_82():
    d = decide(V1, facts("90", delivered=date(2025, 12, 4), is_gift=True))
    assert d.outcome == Outcome.CREDIT and d.amount == D("82.00")
    assert {"R8", "R5"} <= set(d.clauses)


def test_e8_injury_hands_to_person():
    d = decide(V1, facts("110", delivered=date(2025, 11, 24), injury=True))
    assert d.outcome == Outcome.HAND_TO_PERSON and "R11" in d.clauses and d.amount is None


def test_e9_kit_part_refund_43_43():
    ln = line("120", part_list_price=D("60"), kit_list_total=D("140"))
    d = decide(V1, facts(line=ln, delivered=date(2025, 12, 2)))
    assert d.outcome == Outcome.REFUND and d.amount == D("43.43")
    assert {"R12", "R1", "R5"} <= set(d.clauses)


def test_e10_more_than_three_returns_hands_to_person():
    d = decide(V1, facts("35", delivered=date(2025, 12, 6), prior_returns_90d=4))
    assert d.outcome == Outcome.HAND_TO_PERSON and "R11" in d.clauses


# ---- boundaries ------------------------------------------------------------------------

@pytest.mark.parametrize("days,expected", [(0, Outcome.REFUND), (30, Outcome.REFUND),
                                           (31, Outcome.OFFER_CREDIT_OR_EXCHANGE),
                                           (60, Outcome.OFFER_CREDIT_OR_EXCHANGE),
                                           (61, Outcome.DECLINE)])
def test_v1_day_boundaries(days, expected):
    today = date(2025, 12, 14)
    delivered = date.fromordinal(today.toordinal() - days)
    # keep delivery outside the holiday window logic: v1 has none
    assert decide(V1, facts(delivered=delivered, today=today)).outcome == expected


def test_v1_approval_limit_is_strictly_above_250():
    assert not decide(V1, facts("258", delivered=date(2025, 12, 1))).needs_approval      # 250.00 exactly
    assert decide(V1, facts("258.01", delivered=date(2025, 12, 1))).needs_approval       # 250.01
    assert not decide(V1, facts("257.99", delivered=date(2025, 12, 1))).needs_approval


def test_v2_approval_boundary_default_strict_inclusive_only_when_confirmed():
    V2I = policy_v2(2025, inclusive=True)
    assert not decide(V2, facts("157.99")).needs_approval   # 149.99
    assert not decide(V2, facts("158")).needs_approval      # 150.00 exactly: strict by default (no owner instruction invented)
    assert decide(V2I, facts("158")).needs_approval         # inclusive only when finance confirmed it
    assert decide(V2, facts("158.01")).needs_approval and decide(V2I, facts("158.01")).needs_approval   # 150.01


def test_v2_e1_type_refund_172_needs_approval():
    d = decide(V2, facts())
    assert d.amount == D("172.00") and d.needs_approval


def test_v2_e3_type_credit_167_20_after_fee():
    d = decide(V2, facts("160", delivered=date(2025, 10, 20)))
    assert d.outcome == Outcome.OFFER_CREDIT_OR_EXCHANGE and d.amount == D("167.20")


def test_v2_holiday_window_45_days_only_for_orders_delivered_15nov_to_31dec():
    today = date(2025, 12, 28)
    assert decide(V2, facts(delivered=date(2025, 11, 15), today=today)).outcome == Outcome.REFUND        # day 43
    assert decide(V2, facts(delivered=date(2025, 11, 14), today=today)).outcome == Outcome.OFFER_CREDIT_OR_EXCHANGE  # day 44, not holiday
    d45 = decide(V2, facts(delivered=date(2025, 12, 31), today=date(2026, 2, 14)))
    assert d45.outcome == Outcome.REFUND                                                                 # day 45
    d46 = decide(V2, facts(delivered=date(2025, 12, 31), today=date(2026, 2, 15)))
    assert d46.outcome == Outcome.OFFER_CREDIT_OR_EXCHANGE                                               # day 46, marked default
    assert decide(V2, facts(delivered=date(2026, 1, 1), today=date(2026, 2, 5))).outcome == Outcome.OFFER_CREDIT_OR_EXCHANGE  # day 35, not holiday


def test_v1_has_no_holiday_window():
    assert decide(V1, facts(delivered=date(2025, 11, 15), today=date(2025, 12, 28))).outcome == Outcome.OFFER_CREDIT_OR_EXCHANGE


# ---- other rules -----------------------------------------------------------------------

def test_r6_cap_with_prior_refund():
    ln = line("180", already_refunded=D("100"))
    d = decide(V1, facts(line=ln))
    assert d.amount == D("80.00")  # cannot exceed paid less already refunded


def test_nothing_left_to_refund_is_declined():
    ln = line("180", already_refunded=D("180"))
    assert decide(V1, facts(line=ln)).outcome == Outcome.DECLINE


def test_r7_missing_parts_15_percent_before_label_fee():
    d = decide(V1, facts("100", missing_parts=True))
    assert d.amount == D("77.00") and "R7" in d.clauses


def test_r11_dispute_and_exactly_three_returns():
    assert decide(V1, facts(open_dispute=True)).outcome == Outcome.HAND_TO_PERSON
    assert decide(V1, facts(prior_returns_90d=3)).outcome != Outcome.HAND_TO_PERSON
    assert decide(V1, facts(prior_returns_90d=4)).outcome == Outcome.HAND_TO_PERSON
    assert decide(V1, facts(legal_threat=True)).outcome == Outcome.HAND_TO_PERSON


def test_unknown_condition_is_clarified_not_guessed():
    d = decide(V1, facts(condition="unknown"))
    assert d.outcome == Outcome.ASK_CUSTOMER and d.amount is None


def test_halden_error_wrong_item_free_label_and_shipping_back():
    ln = line("60", shipping_fee=D("5"))
    d = decide(V1, facts(line=ln, wrong_item=True))
    assert d.amount == D("65.00") and d.free_label


def test_defect_after_one_year_declined_within_one_year_covered():
    ln = line("45")
    assert decide(V1, facts(line=ln, delivered=date(2025, 1, 1), today=date(2025, 12, 14), defective=True)).outcome == Outcome.OFFER_REPLACEMENT
    assert decide(V1, facts(line=ln, delivered=date(2024, 12, 1), today=date(2025, 12, 14), defective=True)).outcome == Outcome.DECLINE


def test_gift_defect_replacement_then_credit_never_cash():
    ln = line("45", shipping_fee=D("6.95"))
    d = decide(V1, facts(line=ln, is_gift=True, defective=True, replacement_declined=True))
    assert d.outcome == Outcome.CREDIT and d.amount == D("51.95")


def test_kit_rounding_happens_before_label_fee():
    ln = line("100", part_list_price=D("1"), kit_list_total=D("3"))  # 33.333... -> 33.33
    assert decide(V1, facts(line=ln)).amount == D("25.33")


def test_decisions_are_deterministic_and_use_decimal_only():
    a, b = decide(V1, facts()), decide(V1, facts())
    assert a == b and isinstance(a.amount, D)


def test_every_decision_has_clauses_and_a_signed_reply():
    from harness.halden.policy import reply_text
    d = decide(V1, facts())
    text = reply_text(d)
    assert d.clauses and text.rstrip().endswith("Halden Trail Support")
    assert all(c in text for c in ("R1", "R5"))
    assert len(text) < 600


def test_facts_with_different_price_and_dates_not_keyed_to_examples():
    d = decide(V1, facts("97.25", delivered=date(2025, 6, 1), today=date(2025, 6, 20)))
    assert d.amount == D("89.25")
