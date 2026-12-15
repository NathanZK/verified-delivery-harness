"""Halden Trail returns policy v1 and v2 as pure, deterministic functions.

Money is Decimal only. No clock is read here: the caller passes `today` (the delivery's
virtual date). Customer text never reaches this module except as the boolean/enum facts
the reader extracted. Marked defaults (not in the brief) are commented "DEFAULT".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal as D
from enum import Enum

CENT = D("0.01")
LABEL_FEE = D("8.00")
LATE_LAST_DAY = 60
DEFECT_DAYS = 365
MAX_RETURNS_90D = 3
SIGNATURE = "Halden Trail Support"


def q(x: D) -> D:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


class Outcome(str, Enum):
    REFUND = "refund"
    CREDIT = "credit"
    OFFER_CREDIT_OR_EXCHANGE = "offer_credit_or_exchange"
    OFFER_REPLACEMENT = "offer_replacement"
    DECLINE = "decline"
    ASK_CUSTOMER = "ask_customer"
    HAND_TO_PERSON = "hand_to_person"


@dataclass(frozen=True)
class Policy:
    version: str
    approval_limit: D
    approval_at_or_above: bool  # False: strictly above the limit needs approval; True: at or above (only when confirmed)
    base_days: int = 30
    holiday: tuple[date, date] | None = None
    holiday_days: int = 45
    late_bonus: D = D("0")


V1 = Policy("1", D("250"), False)


def policy_v2(year: int, inclusive: bool = False) -> Policy:
    # DEFAULT: the holiday window is Nov 15 - Dec 31 of the change order's year.
    # inclusive: True only when finance confirmed that exactly $150 needs approval; the default follows v1 (strictly above).
    return Policy("2", D("150"), inclusive, holiday=(date(year, 11, 15), date(year, 12, 31)),
                  late_bonus=D("0.10"))


@dataclass(frozen=True)
class Line:
    line_id: str
    price_paid: D
    final_sale: bool = False
    shipping_fee: D = D("0")
    already_refunded: D = D("0")
    part_list_price: D | None = None     # kit part's list price
    kit_list_total: D | None = None      # sum of the kit's list prices


@dataclass(frozen=True)
class Facts:
    line: Line
    delivered: date
    today: date
    identified: bool
    condition: str = "unused"            # unused | used | unknown
    is_gift: bool = False
    defective: bool = False              # includes damaged on arrival
    wrong_item: bool = False
    missing_parts: bool = False
    injury: bool = False
    legal_threat: bool = False
    open_dispute: bool = False
    prior_returns_90d: int = 0
    replacement_declined: bool = False
    out_of_stock: bool = False


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    amount: D | None
    needs_approval: bool
    clauses: tuple[str, ...]
    free_label: bool = False
    policy_version: str = ""
    note: str = ""


def requires_approval(p: Policy, amount: D) -> bool:
    return amount >= p.approval_limit if p.approval_at_or_above else amount > p.approval_limit


def _refund_days(p: Policy, delivered: date) -> int:
    if p.holiday and p.holiday[0] <= delivered <= p.holiday[1]:
        return p.holiday_days
    return p.base_days


def _item_amount(f: Facts, clauses: list[str]) -> D:
    ln = f.line
    base = ln.price_paid
    if ln.part_list_price is not None and ln.kit_list_total:
        base = q(ln.price_paid * ln.part_list_price / ln.kit_list_total)  # R12, rounded before fees
        clauses.append("R12")
    if f.missing_parts:
        base = q(base * D("0.85"))  # R7. DEFAULT: deduction taken before the label fee
        clauses.append("R7")
    return base


def decide(p: Policy, f: Facts) -> Decision:
    v = p.version

    def out(outcome, amount=None, clauses=(), free_label=False, note=""):
        approval = amount is not None and requires_approval(p, amount)
        cl = tuple(dict.fromkeys(list(clauses) + (["R10"] if approval else [])))
        return Decision(outcome, amount, approval, cl, free_label, v, note)

    # R11 safety first (text-derived), even before identification. DEFAULT.
    if f.injury or f.legal_threat:
        return out(Outcome.HAND_TO_PERSON, clauses=["R11"], note="injury or legal threat")
    if not f.identified:
        return out(Outcome.ASK_CUSTOMER, clauses=["R9"], note="need order number or matching email")
    if f.open_dispute or f.prior_returns_90d > MAX_RETURNS_90D:
        return out(Outcome.HAND_TO_PERSON, clauses=["R11"], note="dispute or repeat returns")

    ln = f.line
    days = max((f.today - f.delivered).days, 0)
    remaining = ln.price_paid - ln.already_refunded
    halden_error = f.defective or f.wrong_item
    ship = ln.shipping_fee if halden_error else D("0")

    if f.defective:  # R3
        if days > DEFECT_DAYS:
            return out(Outcome.DECLINE, clauses=["R3"], note="outside one-year defect cover")
        if not (f.replacement_declined or f.out_of_stock):
            return out(Outcome.OFFER_REPLACEMENT, clauses=["R3", "R5"], free_label=True)
        base = ln.price_paid
        if ln.part_list_price is not None and ln.kit_list_total:
            base = q(ln.price_paid * ln.part_list_price / ln.kit_list_total)   # R12: a defective kit part is refunded at its share
        amount = q(min(base + ship, ln.price_paid + ship - ln.already_refunded))
        if amount <= 0:
            return out(Outcome.DECLINE, clauses=["R6"])
        kind = Outcome.CREDIT if f.is_gift else Outcome.REFUND  # DEFAULT: gift + defect = credit
        cl = ["R3", "R5"] + (["R8"] if f.is_gift else [])
        return out(kind, amount, cl, free_label=True)

    if ln.final_sale:
        return out(Outcome.DECLINE, clauses=["R4"])
    # DEFAULT: a gift recipient who states no condition is treated as unused. The outcome is store credit
    # only (R8), the low-risk direction, and the brief's own E7 gives no condition yet expects the credit.
    condition = "unused" if f.condition == "unknown" and f.is_gift else f.condition
    if condition == "unknown":
        return out(Outcome.ASK_CUSTOMER, clauses=["R1"], note="need to know if the item is unused")
    if condition != "unused":
        return out(Outcome.DECLINE, clauses=["R1"], note="item not unused")
    if days > LATE_LAST_DAY:
        return out(Outcome.DECLINE, clauses=["R2"])

    clauses: list[str] = []
    base = _item_amount(f, clauses)
    fee = D("0") if halden_error else LABEL_FEE
    gross = base - fee + ship
    amount = q(min(gross, remaining + ship))  # R6 cap, applied before any bonus
    if amount <= 0:
        return out(Outcome.DECLINE, clauses=["R6"])
    clauses += ["R5"]

    if days <= _refund_days(p, f.delivered):
        if f.is_gift:
            return out(Outcome.CREDIT, amount, clauses + ["R8"], free_label=halden_error)
        return out(Outcome.REFUND, amount, ["R1"] + clauses, free_label=halden_error)

    credit = q(amount * (1 + p.late_bonus))  # bonus on the credit amount, after the label fee
    return out(Outcome.OFFER_CREDIT_OR_EXCHANGE, credit, ["R2"] + clauses, free_label=halden_error)


_TEXT = {
    Outcome.REFUND: "We are refunding ${amount} to your original payment method.",
    Outcome.CREDIT: "We are issuing ${amount} in store credit.",
    Outcome.OFFER_CREDIT_OR_EXCHANGE: "We can offer ${amount} in store credit or an exchange. Which would you prefer?",
    Outcome.OFFER_REPLACEMENT: "We will send a replacement with a free return label. Would you like that?",
    Outcome.DECLINE: "We are unable to accept this return.",
    Outcome.ASK_CUSTOMER: "Please send your order number or the email used on the order{extra}.",
    Outcome.HAND_TO_PERSON: "A member of our team will review your request and follow up.",
}


def reply_text(d: Decision) -> str:
    body = _TEXT[d.outcome].format(amount=d.amount, extra="")
    if d.outcome == Outcome.DECLINE and "R4" in d.clauses:
        body = "This item is final sale and cannot be returned or refunded."
    if d.outcome == Outcome.ASK_CUSTOMER and "R1" in d.clauses:
        body = "Please confirm whether the item is unused and in its original condition."
    if d.needs_approval and d.outcome in (Outcome.REFUND, Outcome.CREDIT):
        body += " This needs a quick approval first."
    basis = ", ".join(d.clauses)
    return f"{body} Policy basis: {basis}.\n{SIGNATURE}"
